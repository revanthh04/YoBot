"""Opt-in daily check-ins with durable delivery states and reply collection."""
import asyncio
from datetime import datetime, timedelta
import json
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

def is_explicit_schedule(text):
    """Recognize a complete setup instruction before the conversational model."""
    clock = r"\d{1,2}:\d{2}\s*[ap]m"
    wording = " ".join(text.casefold().replace("’", "'").split())
    return bool(re.fullmatch(
        r"(?:please )?(?:set up|configure|schedule) daily check-ins? for (?:aishwarya|ishwarya)"
        r"(?:\s*:\s*ask for her day's plan at " + clock +
        r" and collect her completed work, day summary,? and tomorrow's plan at " + clock +
        r"| at " + clock + r" and " + clock + r")"
        r"(?:,? every day)?(?: in [a-z_]+/[a-z_]+)?[.!]?", wording))

def propose(text, recipient):
    if not is_workflow_request(text):
        return None
    lower = text.lower()
    # Explicit AM/PM schedules do not need a model call. Require a setup
    # instruction so a question about an existing schedule cannot create one.
    if not re.match(r"(?:please\s+)?(?:set up|setup|create|configure|schedule)\b", lower):
        return None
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

def review_day(plan, report):
    """Compare user-provided text without exposing any action tools."""
    from ai_agent import MODELS_POOL, genai_client, get_current_model_name
    from google.genai import types
    instructions = (
        "Compare the morning plan and evening report as data. Return JSON with two string "
        "fields remaining and unknown. Name only work explicitly unfinished or a numerical "
        "shortfall for exactly the same task in remaining. Subtract matched quantities. "
        "Put planned tasks with no clear outcome in unknown. Exclude completed tasks. "
        "Keep each field under 400 characters. Use empty strings for empty lists. "
        "Do not invent assignments or treat new plans for tomorrow as unfinished work."
    )
    for model in dict.fromkeys([get_current_model_name(), *MODELS_POOL]):
        try:
            result = genai_client.models.generate_content(model=model,
                contents=json.dumps({"plan": plan, "report": report}),
                config=types.GenerateContentConfig(system_instruction=instructions,
                    response_mime_type="application/json", temperature=0))
            data = json.loads(result.text)
            return {key: data[key].strip()[:450] for key in ('remaining', 'unknown')}
        except Exception:
            continue
    raise ValueError("Daily comparison unavailable")

def prompt_body(workflow, now, label):
    day = now.date()
    if label == 'evening':
        plan = workflow['responses'].get(f'{day} morning')
        return ((f'Your morning plan: {plan[:900]}\n' if plan else '') +
                'What did you finish, what is still pending, and what will you do tomorrow? Include your day summary.')
    yesterday = day - timedelta(days=1)
    review = workflow.get('reviews', {}).get(str(yesterday), {})
    parts = []
    if review.get('remaining'):
        parts.append('Please finish these today: ' + review['remaining'])
    if review.get('unknown'):
        parts.append('Can you confirm how these went? ' + review['unknown'])
    if not review:
        plan = workflow['responses'].get(f'{yesterday} morning')
        report = workflow['responses'].get(f'{yesterday} evening')
        if plan or report:
            parts.append('Before planning today, confirm anything still open from yesterday.')
            if plan:
                parts.append('Previous plan: ' + plan[:400])
            if report:
                parts.append('Previous update: ' + report[:400])
    parts.append('What will you work on today, and what will you complete?')
    return '\n'.join(parts)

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
    if choice in ('daily check-in status', 'weekly check-in summary'):
        workflow = await asyncio.to_thread(store.get, owner(), 'checkin')
        if not workflow:
            result = 'No daily check-in has been proposed.'
        elif uid != owner() and uid != workflow['recipient']:
            return False
        elif choice == 'weekly check-in summary':
            result = weekly_summary(workflow, datetime.now(config.get_tz()).date())
        else:
            result = format_status(workflow)
        await update.message.reply_text(result)
        return True
    if choice in ('accept daily check-in', 'stop daily check-in'):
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
        result = await asyncio.to_thread(store.mutate, owner(), change)
        await update.message.reply_text(result)
        return True
    original = update.message.reply_to_message
    if (uid == telegram_relay.AISHWARYA and original and original.from_user and
            original.from_user.id == context.bot.id and (original.text or '').startswith(PREFIX)):
        if not await asyncio.to_thread(telegram_relay.connection, uid):
            await update.message.reply_text('This check-in connection is closed.')
            return True
        def collect(state):
            workflow = state.get('checkin')
            if not workflow or workflow['status'] != 'active':
                return 'This check-in is no longer active. Your reply was not stored.'
            key = next((key for key, value in workflow['deliveries'].items()
                        if value.get('message_id') == original.message_id and not value.get('closed')), None)
            if key is None:
                return 'I could not match that prompt to the active check-in. Your reply was not stored.'
            # Claim each Telegram reply before sharing it. Edits sent as new replies
            # replace the stored update and produce a fresh owner notification.
            delivery = workflow['deliveries'][key]
            message_id = getattr(update.message, 'message_id', None)
            if message_id is not None and message_id <= delivery.get('last_reply_id', 0):
                return 'This reply was already received.'
            if message_id is not None:
                delivery['last_reply_id'] = message_id
            workflow['responses'][key] = text[:3000]
            day, label = key.split()
            workflow.setdefault('reviews', {}).pop(day, None)
            return workflow['id'], day, label, workflow['responses'].get(day + ' morning', '')
        record = await asyncio.to_thread(store.mutate, owner(), collect)
        if isinstance(record, str):
            await update.message.reply_text(record)
            return True
        workflow_id, day, label, plan = record
        feedback = ''
        if label == 'evening':
            try:
                review = await asyncio.to_thread(review_day, plan, text[:3000])
                def save_review(state):
                    current = state.get('checkin', {})
                    if (current.get('id') == workflow_id and current.get('status') == 'active'
                            and current['responses'].get(day + ' evening') == text[:3000]
                            and current['responses'].get(day + ' morning', '') == plan):
                        current.setdefault('reviews', {})[day] = review
                        return True
                if await asyncio.to_thread(store.mutate, owner(), save_review):
                    if review['remaining']:
                        feedback += '\nPlease aim to finish by tomorrow: ' + review['remaining']
                    if review['unknown']:
                        feedback += '\nCould you clarify the outcome for: ' + review['unknown']
            except Exception:
                feedback = '\nI saved your report but could not compare it with your plan. Please include any remaining work in your next plan.'
        try:
            await context.bot.send_message(chat_id=owner(),
                text=f'Aishwarya’s {label} check-in · {day}\n{text[:3000]}'[:4000])
            receipt = 'Saved and sent your update to Revanth.'
        except Exception:
            receipt = 'Saved your update. I could not confirm the notification to Revanth.'
        await update.message.reply_text(receipt + feedback)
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
    due = any(0 <= (now - now.replace(hour=h, minute=m, second=0, microsecond=0)).total_seconds() < 1800
              and now.date().isoformat() + ' ' + label not in workflow['deliveries']
              for label, h, m in slots)
    if not due or not await asyncio.to_thread(telegram_relay.connection, workflow['recipient']):
        return
    expected_id = workflow['id']
    def claim(state):
        workflow = state.get('checkin')
        if not workflow or workflow['id'] != expected_id or workflow['status'] != 'active' or not config.is_authorized(workflow['recipient']):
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
                workflow.get('reviews', {}).pop(old.split()[0], None)
            return workflow['id'], workflow['recipient'], key, prompt_body(workflow, now, label)
        return None
    claimed = await asyncio.to_thread(store.mutate, owner(), claim)
    if not claimed:
        return
    workflow_id, recipient, key, body = claimed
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
            if (previous.get('morning_time', '08:30') == morning_time and
                    previous.get('evening_time', '22:30') == evening_time):
                status = {'active': 'Active.', 'awaiting_consent': 'Awaiting consent.',
                          'awaiting_connection': 'Waiting for Aishwarya to connect to Revanth in YoBot.'}
                return (f'Check-in already saved for {morning_time} and {evening_time} '
                        f'({config.USER_TIMEZONE}). ' + status[previous['status']])
            return 'A daily check-in already exists. Stop it before proposing a different schedule.'
        state['checkin'] = {'id': uuid.uuid4().hex, 'recipient': telegram_relay.AISHWARYA,
            'status': 'awaiting_connection', 'created': datetime.now(config.get_tz()).isoformat(),
            'morning_time': morning_time, 'evening_time': evening_time,
            'deliveries': {}, 'responses': {}}
        current = state['checkin']
        if previous and previous.get('recipient') == current['recipient']:
            # Retain the paired history and the claim for any slot already sent
            # today. Replies to prompts from the previous schedule stay closed.
            current['deliveries'] = {key: dict(delivery, closed=True)
                                     for key, delivery in previous['deliveries'].items()}
            current['responses'] = previous['responses']
            current['reviews'] = previous.get('reviews', {})
        active = enable_linked_schedule(current)
        status = 'Active.' if active else 'Waiting for Aishwarya to connect to Revanth in YoBot.'
        return f'Check-in saved for {morning_time} and {evening_time} ({config.USER_TIMEZONE}). {status}'
    return store.mutate(owner(), change)

def excerpt(text, limit):
    return text if len(text) <= limit else text[:limit - 1] + '…'


def format_status(workflow):
    lines = ['Daily check-in: ' + workflow['status']]
    # ISO dates sort naturally. Within a day, morning precedes evening.
    def slot_order(key):
        day, label = key.split()
        return day, label == 'evening'
    for key in sorted(workflow['deliveries'], key=slot_order)[-4:]:
        lines.append(key + ': ' + workflow['deliveries'][key]['status'])
        if key in workflow['responses']:
            lines.append('Reply: ' + excerpt(workflow['responses'][key], 400))
    return '\n'.join(lines)


def weekly_summary(workflow, today):
    first = today - timedelta(days=6)
    responses = workflow['responses']
    days = [str(first + timedelta(days=i)) for i in range(7)]
    plans = sum(day + ' morning' in responses for day in days)
    evenings = [day for day in days if day + ' evening' in responses]
    plan_label = 'morning plan' if plans == 1 else 'morning plans'
    update_label = 'evening update' if len(evenings) == 1 else 'evening updates'
    lines = [f'Check-ins from {first} to {today}',
             f'{plans} {plan_label} and {len(evenings)} {update_label} recorded.']
    for day in evenings:
        lines.append(day + ': ' + excerpt(responses[day + ' evening'], 220))
    if not evenings:
        lines.append('No evening reports to summarize yet.')
    return '\n'.join(lines)


@config.require_admin
def daily_checkin_status() -> str:
    """Read the daily check-in status, recent delivery outcomes and recorded replies."""
    workflow = store.get(owner(), 'checkin')
    return format_status(workflow) if workflow else 'No daily check-in exists.'

@config.require_admin
def stop_daily_checkin() -> str:
    """Stop the daily check-in; retain past delivery statuses and replies."""
    def change(state):
        if 'checkin' not in state:
            return 'No daily check-in exists.'
        state['checkin']['status'] = 'stopped'
        return 'Daily check-in stopped.'
    return store.mutate(owner(), change)
