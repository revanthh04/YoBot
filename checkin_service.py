"""Opt-in daily check-ins with durable delivery states and reply collection."""
import asyncio
from datetime import datetime
import re
import uuid
import config
import assistant_state as store

PREFIX = 'YoBot daily check-in'

def owner():
    return config.ADMIN_USER_ID

def is_workflow_request(text):
    """Keep recurring instructions out of the immediate-message relay."""
    return bool(re.search(r"\b(aishwarya|ishwarya)\b", text, re.I) and
                re.search(r"\b(daily|every morning|every day|every night|recurring|check.in)\b", text, re.I))

def propose(text, recipient):
    if not is_workflow_request(text):
        return None
    lower = text.lower()
    # Explicit AM/PM schedules do not need a model call. Require a setup
    # instruction so a question about an existing schedule cannot create one.
    if re.match(r"(?:please\s+)?(?:set up|setup|create|configure|schedule)\b", lower):
        matches = re.findall(r"(?<![\d:])(\d{1,2}):(\d{2})\s*([ap])\.?m\.?\b", lower)
        if len(matches) == 2:
            zones = re.findall(r"\b[A-Za-z_]+/[A-Za-z_]+\b", text)
            if zones and any(zone != config.USER_TIMEZONE for zone in zones):
                return f'Check-ins currently use {config.USER_TIMEZONE}. Nothing was changed.'
            values = []
            for hour, minute, period in matches:
                hour, minute = int(hour), int(minute)
                if not 1 <= hour <= 12 or not 0 <= minute <= 59:
                    return 'Please provide valid AM/PM times. Nothing was changed.'
                values.append(f'{hour % 12 + (12 if period == "p" else 0):02d}:{minute:02d}')
            return configure_daily_checkin(*values)
    # Fast path for the user's original example; other schedules reach the AI tool.
    times = re.findall(r"(?<!\d)(\d{1,2}:\d{2})(?!\d)", lower)
    if (times == ['8:30', '10:30'] and 'morning' in lower and
            re.search(r"\b(night|evening)\b", lower) and
            not re.search(r"8:30\s*p\.?m|10:30\s*a\.?m", lower)):
        return configure_daily_checkin()
    return None

async def handle(update, context, transcript=None):
    text = (transcript or update.message.text or '').strip()
    uid = update.effective_user.id
    import telegram_relay
    if uid not in (owner(), telegram_relay.AISHWARYA) or update.effective_chat.type != 'private':
        return False
    choice = text.lower().rstrip('.!')
    if uid == owner():
        result = await asyncio.to_thread(propose, text, telegram_relay.AISHWARYA)
        if result:
            await update.message.reply_text(result)
            return True
    if choice in ('accept daily check-in', 'stop daily check-in', 'daily check-in status'):
        def change(state):
            workflow = state.get('checkin')
            if not workflow:
                return 'No daily check-in has been proposed.'
            if choice == 'accept daily check-in':
                if uid != workflow['recipient']:
                    return 'Aishwarya must accept in her own chat.'
                if workflow['status'] != 'awaiting_consent':
                    return 'This check-in is ' + workflow['status'] + '.'
                if not telegram_relay.connection(uid):
                    return 'Connect to Revanth first by sending “Connect me to Revanth”, then accept the daily check-in.'
                workflow['status'] = 'active'
                workflow['accepted'] = datetime.now(config.get_tz()).isoformat()
                return 'Accepted. Your replies to check-in prompts will be shared with Revanth. Send “stop daily check-in” anytime.'
            if choice == 'stop daily check-in':
                workflow['status'] = 'stopped'
                return 'Daily check-in stopped.'
            responses = workflow.get('responses', {})
            recent = '\n'.join(f'{key}: {value}' for key, value in list(responses.items())[-4:])
            return 'Daily check-in: ' + workflow['status'] + ('\nRecent replies:\n' + recent if recent else '\nNo replies recorded yet.')
        result = await asyncio.to_thread(store.mutate, owner(), change)
        await update.message.reply_text(result)
        return True
    original = update.message.reply_to_message
    if (uid == telegram_relay.AISHWARYA and original and original.from_user and
            original.from_user.id == context.bot.id and (original.text or '').startswith(PREFIX)):
        def collect(state):
            workflow = state.get('checkin')
            if not workflow or workflow['status'] != 'active':
                return 'This check-in is no longer active. Your reply was not stored.'
            key = next((key for key, value in workflow['deliveries'].items()
                        if value.get('message_id') == original.message_id), None)
            if key is None:
                return 'I could not match that prompt to the active check-in. Your reply was not stored.'
            workflow['responses'][key] = text[:3000]
            return 'Saved your update for Revanth.'
        await update.message.reply_text(await asyncio.to_thread(store.mutate, owner(), collect))
        return True
    return False

def enable_linked_schedule(workflow):
    """Reuse the recipient's existing connection for new and previously saved schedules."""
    import telegram_relay
    if workflow and workflow['status'] in ('awaiting_consent', 'awaiting_connection'):
        if telegram_relay.connection(workflow['recipient']):
            workflow.update(status='active', accepted=datetime.now(config.get_tz()).isoformat())
            return True
    return False

async def tick(context):
    now = datetime.now(config.get_tz())
    workflow = await asyncio.to_thread(store.get, owner(), 'checkin')
    if workflow and workflow['status'] in ('awaiting_consent', 'awaiting_connection'):
        import telegram_relay
        if not await asyncio.to_thread(telegram_relay.connection, workflow['recipient']):
            return
        def activate(state):
            current = state.get('checkin')
            enable_linked_schedule(current)
            return current
        workflow = await asyncio.to_thread(store.mutate, owner(), activate)
    if not workflow or workflow['status'] != 'active':
        return
    slots = [(label, *map(int, workflow.get(label + '_time', default).split(':')))
             for label, default in [('morning', '08:30'), ('evening', '22:30')]]
    import telegram_relay
    if not await asyncio.to_thread(telegram_relay.connection, workflow['recipient']):
        return
    due = any(0 <= (now - now.replace(hour=h, minute=m, second=0, microsecond=0)).total_seconds() < 1800
              and now.date().isoformat() + ' ' + label not in workflow['deliveries']
              for label, h, m in slots)
    if not due:
        return
    def claim(state):
        workflow = state.get('checkin')
        if not workflow or workflow['status'] != 'active' or not config.is_authorized(workflow['recipient']):
            return None
        # A short catch-up window avoids sending stale prompts after long downtime.
        for label, hour, minute in slots:
            scheduled = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            key = now.date().isoformat() + ' ' + label
            if not 0 <= (now - scheduled).total_seconds() < 1800 or key in workflow['deliveries']:
                continue
            if scheduled < datetime.fromisoformat(workflow['accepted']):
                continue
            workflow['deliveries'][key] = {'status': 'sending'}
            # Bound private history to 30 days (two prompts per day).
            for old in sorted(workflow['deliveries'])[:-60]:
                workflow['deliveries'].pop(old)
                workflow['responses'].pop(old, None)
            return workflow['id'], workflow['recipient'], key, label
        return None
    claimed = await asyncio.to_thread(store.mutate, owner(), claim)
    if not claimed:
        return
    workflow_id, recipient, key, label = claimed
    body = ('What will you work on today, and what will you complete?' if label == 'morning' else
            'What did you complete today? Share a short morning-to-evening summary and your plan for tomorrow.')
    from telegram import ForceReply
    try:
        sent = await context.bot.send_message(chat_id=recipient, text=f'{PREFIX} — {key}\nRevanth requested this update. Your reply is shared with him.\n{body}\nSend “stop daily check-in” anytime.',
            reply_markup=ForceReply(input_field_placeholder='Your daily update'))
    except Exception:
        status, message_id = 'delivery_uncertain', None
    else:
        status, message_id = 'sent', sent.message_id
    def finish(state):
        workflow = state.get('checkin')
        if workflow and workflow['id'] == workflow_id:
            workflow['deliveries'][key] = {'status': status, 'message_id': message_id}
    await asyncio.to_thread(store.mutate, owner(), finish)

@config.require_admin
def configure_daily_checkin(morning_time: str = '08:30', evening_time: str = '22:30') -> str:
    """Propose Aishwarya's daily plan/results check-in. Times are local HH:MM.

    Runs when the recipient has connected to the owner. Responses are shared with the owner.
    """
    for value in (morning_time, evening_time):
        if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value):
            return 'Please provide each time in HH:MM format. Nothing was changed.'
    if morning_time >= evening_time:
        return 'The morning time must be earlier than the evening time. Nothing was changed.'
    import telegram_relay
    def change(state):
        previous = state.get('checkin')
        if previous and previous['status'] in ('active', 'awaiting_consent', 'awaiting_connection'):
            return 'A daily check-in already exists. Stop it before proposing a different schedule.'
        state['checkin'] = {'id': uuid.uuid4().hex, 'recipient': telegram_relay.AISHWARYA,
            'status': 'awaiting_connection', 'created': datetime.now(config.get_tz()).isoformat(),
            'morning_time': morning_time, 'evening_time': evening_time,
            'deliveries': {}, 'responses': {}}
        active = enable_linked_schedule(state['checkin'])
        status = 'Active.' if active else 'Waiting for Aishwarya to connect to Revanth in YoBot.'
        return f'Check-in saved for {morning_time} and {evening_time} ({config.USER_TIMEZONE}). {status}'
    return store.mutate(owner(), change)

@config.require_admin
def daily_checkin_status() -> str:
    """Read the daily check-in status, recent delivery outcomes and recorded replies."""
    workflow = store.get(owner(), 'checkin')
    if not workflow:
        return 'No daily check-in exists.'
    lines = ['Daily check-in: ' + workflow['status']]
    for key in sorted(workflow['deliveries'])[-4:]:
        lines.append(key + ': ' + workflow['deliveries'][key]['status'])
        if key in workflow['responses']:
            lines.append('Reply: ' + workflow['responses'][key])
    return '\n'.join(lines)

@config.require_admin
def stop_daily_checkin() -> str:
    """Stop the daily check-in; retain past delivery statuses and replies."""
    def change(state):
        if 'checkin' not in state:
            return 'No daily check-in exists.'
        state['checkin']['status'] = 'stopped'
        return 'Daily check-in stopped.'
    return store.mutate(owner(), change)
