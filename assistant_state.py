"""Small durable state store. Cloud owner state uses an atomic Sheets fence.

Guest conversations remain local; they are never exported to the owner's Sheet.
Run one bot instance. Conflicting cloud writers fail closed instead of overwriting.
"""
import json
import sqlite3
import threading
import uuid
from contextlib import closing
from pathlib import Path
import config

_lock = threading.RLock()
TAB = '_assistant_state'

def mutate(owner, change):
    with _lock:
        if config.SHEETS_DURABLE_STORAGE and owner == config.ADMIN_USER_ID:
            return _cloud(change)
        path = Path(config.DATA_DIR) / 'assistant_state.db'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS state (owner INTEGER PRIMARY KEY, body TEXT NOT NULL)')
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT body FROM state WHERE owner=?', (owner,)).fetchone()
            state = json.loads(row[0]) if row else {}
            result = change(state)
            db.execute('INSERT OR REPLACE INTO state VALUES (?,?)', (owner, json.dumps(state)))
            return result

def _cloud(change):
    import sheets_store
    service, sid = sheets_store.connect()
    api = service.spreadsheets()
    meta = sheets_store.metadata(service, sid)
    props = {s['properties']['title']: s['properties'] for s in meta['sheets']}
    previous = None
    state = {}
    requests = []
    if TAB in props:
        sheet_id = props[TAB]['sheetId']
        rows = api.values().get(spreadsheetId=sid, range=f"'{TAB}'!A:A").execute().get('values', [])
        if not rows:
            raise ValueError('Assistant state is empty; refusing to replace it')
        envelope = json.loads(''.join(row[0] for row in rows))
        previous, state = envelope['revision'], envelope['state']
        if envelope['owner'] != config.ADMIN_USER_ID:
            raise ValueError('Assistant state owner mismatch')
        requests.append({'addNamedRange': {'namedRange': {
            'namedRangeId': 'assistant_consumed_' + previous,
            'name': 'ASSISTANT_CONSUMED_' + previous,
            'range': {'sheetId': sheet_id, 'startRowIndex': 0, 'endRowIndex': 1}}}})
    else:
        sheet_id = max([p['sheetId'] for p in props.values()] + [0]) + 1
        requests.append({'addSheet': {'properties': {'sheetId': sheet_id, 'title': TAB,
            'hidden': True, 'gridProperties': {'rowCount': 1000, 'columnCount': 1}}}})
    result = change(state)
    payload = json.dumps({'owner': config.ADMIN_USER_ID, 'revision': uuid.uuid4().hex,
                          'state': state}, ensure_ascii=True)
    chunks = [payload[i:i+30000] for i in range(0, len(payload), 30000)]
    if len(chunks) > 1000:
        raise ValueError('Assistant state capacity reached')
    requests.append({'updateCells': {'range': {'sheetId': sheet_id},
        'rows': [{'values': [{'userEnteredValue': {'stringValue': part}}]} for part in chunks],
        'fields': 'userEnteredValue'}})
    api.batchUpdate(spreadsheetId=sid, body={'requests': requests}).execute()
    return result

def get(owner, key, default=None):
    # Reads do not consume a cloud revision or create a worksheet.
    with _lock:
        if config.SHEETS_DURABLE_STORAGE and owner == config.ADMIN_USER_ID:
            import sheets_store
            service, sid = sheets_store.connect()
            meta = sheets_store.metadata(service, sid)
            if not any(s['properties']['title'] == TAB for s in meta['sheets']):
                return default
            rows = service.spreadsheets().values().get(spreadsheetId=sid, range=f"'{TAB}'!A:A").execute().get('values', [])
            envelope = json.loads(''.join(row[0] for row in rows))
            if envelope['owner'] != owner:
                raise ValueError('Assistant state owner mismatch')
            return envelope['state'].get(key, default)
        path = Path(config.DATA_DIR) / 'assistant_state.db'
        if not path.exists():
            return default
        with closing(sqlite3.connect(path)) as db:
            row = db.execute('SELECT body FROM state WHERE owner=?', (owner,)).fetchone()
            return json.loads(row[0]).get(key, default) if row else default

def set_value(owner, key, value):
    return mutate(owner, lambda state: state.__setitem__(key, value))

def append_turn(state, user_text, reply):
    turns = state.setdefault('conversation', [])
    turns.extend([{'role': 'user', 'text': user_text[:6000]}, {'role': 'model', 'text': reply[:6000]}])
    state['conversation'] = turns[-20:]


def remember(owner, user_text, reply):
    mutate(owner, lambda state: append_turn(state, user_text, reply))
