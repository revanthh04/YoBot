"""Durable, bounded relay outbox. Uncertain sends require manual review."""
import asyncio
import hashlib
import assistant_state as store
import config

def enqueue(sender, recipient, body, request_id):
    key = hashlib.sha256(f'{sender}:{request_id}'.encode()).hexdigest()
    def change(state):
        rows = state.setdefault('outbox', {})
        if key not in rows:
            # Never discard undelivered records to make room.
            for old in list(rows):
                if len(rows) < 200:
                    break
                if rows[old]['status'] == 'sent':
                    del rows[old]
            if len(rows) >= 200:
                raise ValueError('Outbox full; review waiting messages')
            rows[key] = {'sender': sender, 'recipient': recipient, 'body': body,
                         'status': 'waiting'}
        return key, rows[key]['status']
    return store.mutate(config.ADMIN_USER_ID, change)

async def send(bot, key, deliver):
    def claim(state):
        row = state.get('outbox', {}).get(key)
        if row and row['status'] == 'waiting':
            row['status'] = 'sending'
            return dict(row)
        return None
    row = await asyncio.to_thread(store.mutate, config.ADMIN_USER_ID, claim)
    if row is None:
        return 'This message is already sent or its delivery needs review. It was not sent again.'
    try:
        message = await deliver(bot, row['sender'], row['recipient'], row['body'])
    except Exception:
        status, message_id = 'delivery_uncertain', None
    else:
        status, message_id = 'sent', getattr(message, 'message_id', None)
    def finish(state):
        state['outbox'][key].update(status=status, message_id=message_id)
    await asyncio.to_thread(store.mutate, config.ADMIN_USER_ID, finish)
    return ('Sent on Telegram.' if status == 'sent' else
            'Delivery could not be confirmed. The message is retained for review and will not be resent automatically.')
