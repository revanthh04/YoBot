import sqlite3
from contextlib import closing
import os
import re
from datetime import datetime, timedelta
import pytz
import config
from reminder_status import PENDING, CLOSED, UNCERTAIN, REJECTED, RETRY_DUE, delivery_description
import contextvars
import time
import threading
import unicodedata

_unfinished = {}
_unfinished_lock = threading.RLock()

def is_unscheduled_request(text):
    # A standalone reminder subject can be collected offline. Leave scheduling
    # expressions and compound instructions to the normal interpreter.
    subject = re.fullmatch(r"(?:please\s+)?remind me to ([\w '’-]+)[.!]?", text.strip(), re.I)
    if not subject:
        return False
    return not re.search(
        r"\d|\b(?:at|in|after|within|before|every|daily|weekly|tomorrow|today|tonight|"
        r"morning|afternoon|evening|noon|midnight|next|on|later|if|unless|when|and|then)\b",
        subject[1], re.I)


_SMALL_NUMBERS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_NUMBER = {word: index for index, word in enumerate(_SMALL_NUMBERS)}
_NUMBER.update({ten: index * 10 for index, ten in enumerate(_TENS, 2)})
_NUMBER.update({f"{ten} {unit}": index * 10 + digit
                for index, ten in enumerate(_TENS, 2)
                for digit, unit in enumerate(_SMALL_NUMBERS[1:10], 1)})
_NUMBER.update({"a": 1, "an": 1})
_RELATIVE = r"(?:in|after)\s+(\d{1,5}|[a-z]+(?:[ -][a-z]+)?)\s*(minutes?|mins?|hours?|hrs?)"


def relative_minutes(text):
    match = re.fullmatch(_RELATIVE, text.strip(), re.I)
    if not match:
        return None
    number, unit = match.groups()
    count = int(number) if number.isdecimal() else _NUMBER.get(number.lower().replace("-", " "))
    if count is None:
        return None
    return count * (60 if unit.lower().startswith("h") else 1)


def explicit_relative_request(text):
    match = re.fullmatch(
        r"(?:please\s+)?(?:remind\s+me\s+(?:to|for)\s+|"
        r"(?:(?:set|create|add|schedule)\s+(?:(?:me\s+)?a\s+)?|a\s+)?"
        r"reminder\s+(?:to|for)\s+)"
        r"(.{1,180}?)\s+(" + _RELATIVE + r")(?:\s+please)?[.!]?",
        text.strip(), re.I)
    if not match:
        return None
    subject = match[1].strip()
    # Keep mixed, conditional and recurring requests out of the offline write path.
    allowed = all(c.isalnum() or c in " _-'’" or unicodedata.category(c).startswith("M")
                  for c in subject)
    if not allowed or not any(c.isalpha() for c in subject) or re.search(
            r"\b(?:every|daily|weekly|monthly|yearly|if|unless|when|then|and|or|in|after|at|before|tomorrow|today|tonight)\b",
            subject, re.I):
        return None
    minutes = relative_minutes(match[2])
    return (subject, minutes) if minutes is not None else None


def explicit_clock_request(text):
    match = re.fullmatch(
        r"(?:please\s+)?remind me (?:(tomorrow) )?to (.{1,180}?)(?: at (\d{1,2}(?:\s*:\s*\d{2})?\s*(?:am|pm)|\d{1,2}\s*:\s*\d{2}))?[.!]?",
        text.strip(), re.I)
    if not match:
        return None
    day, subject, clock_text = match.groups()
    if not (day or clock_text) or not is_unscheduled_request("remind me to " + subject):
        return None
    return subject, bool(day), re.sub(r"\s*:\s*", ":", clock_text).strip() if clock_text else None


def dated_clock(date, value):
    for fmt in ("%I:%M %p", "%I %p", "%H:%M"):
        try:
            clock = datetime.strptime(re.sub(r"\s*(am|pm)$", r" \1", value, flags=re.I), fmt)
            return f"{date} {clock:%H:%M}"
        except ValueError:
            continue
    return None


def reply_time(text):
    text = text.strip().casefold()
    minutes = relative_minutes(text.rstrip(".!"))
    if minutes is not None:
        return f"in {minutes} minutes"
    clock = r"(\d{1,2}(?::\d{2})?)"
    period = r"(morning|afternoon|evening)"
    match = re.fullmatch(period + r"\s+(?:at\s+)?" + clock, text)
    if match:
        part, value = match.groups()
    else:
        match = re.fullmatch(r"(?:at\s+)?" + clock + r"\s+in the\s+" + period, text)
        if not match:
            plain = re.fullmatch(r"(?:at\s+)?(\d{1,2}(?::\d{2})?\s*(?:am|pm)?|in\s+\d+\s*(?:mins?|minutes?|hours?))", text)
            return plain[1] if plain else None
        value, part = match.groups()
    return value + (" am" if part == "morning" else " pm")


def is_draft_cancel(text):
    return text.strip().casefold() in ("cancel", "cancel reminder", "no cancel", "no cancle", "cancle")


def has_pending_reminder():
    import assistant_state
    uid = config.get_current_user_id()
    with _unfinished_lock:
        pending = _unfinished.get(uid) or assistant_state.get(uid, "pending_reminder")
        return bool(pending and pending[0] > time.time())


def conversational_reminder(text, new_request):
    """Hold an unscheduled request until the same user supplies a time."""
    appointment = explicit_clock_request(text) if new_request else None
    date = None
    if appointment:
        subject, tomorrow, value = appointment
        if tomorrow:
            date = (datetime.now(config.get_tz()).date() + timedelta(days=1)).isoformat()
        if value:
            when = dated_clock(date, value) if date else value
            if not when:
                return "Please give me a valid clock time. No reminder was created."
            return create_reminder(message=subject, time_str=when)["status"]
    explicit = explicit_relative_request(text) if new_request else None
    if explicit is not None:
        subject, minutes = explicit
        if not 0 < minutes <= 525600:
            return "Please provide a positive reminder delay of no more than one year. No reminder was created."
        return create_reminder(message=subject, delay_minutes=minutes)["status"]
    time_str = None if new_request else reply_time(text)
    if not new_request and not time_str and not is_draft_cancel(text):
        return None
    uid = config.get_current_user_id()
    with _unfinished_lock:
        import assistant_state
        pending = _unfinished.get(uid) or assistant_state.get(uid, "pending_reminder")
        if pending and pending[0] <= time.time():
            _unfinished.pop(uid, None)
            assistant_state.set_value(uid, "pending_reminder", None)
            pending = None
        if new_request:
            _unfinished.pop(uid, None)
            assistant_state.set_value(uid, "pending_reminder", None)
            result = {} if appointment else create_reminder(message=text)
            if "id" in result:
                return result["status"]
            pending = (time.time() + 600, subject, date) if appointment else (time.time() + 600, _clean_reminder_message(text))
            assistant_state.set_value(uid, "pending_reminder", pending)
            _unfinished[uid] = pending
            return "What time should I remind you? Reply with a time like 5 pm, or cancel."
        if not pending:
            return None
        minutes = relative_minutes(text.strip().rstrip(".!"))
        if minutes is not None and not 0 < minutes <= 525600:
            return "Please provide a positive reminder delay of no more than one year. Your reminder draft is still open."
        # Consume the durable draft before inserting a reminder. A failed or
        # uncertain write must not leave both a new reminder and a reusable draft.
        _unfinished.pop(uid, None)
        assistant_state.set_value(uid, "pending_reminder", None)
        if is_draft_cancel(text):
            return "Reminder cancelled."
        if len(pending) > 2 and pending[2]:
            time_str = dated_clock(pending[2], time_str)
            if not time_str:
                assistant_state.set_value(uid, "pending_reminder", pending)
                _unfinished[uid] = pending
                return "What time on that date should I remind you? Reply with a time like 10 am."
        result = create_reminder(message=pending[1], time_str=time_str)
        if "id" not in result:
            # A rejected time wrote no reminder. Keep the original subject.
            assistant_state.set_value(uid, "pending_reminder", pending)
            _unfinished[uid] = pending
        return result["status"]

_creation_receipt = contextvars.ContextVar("reminder_creation_receipt", default=None)

def reset_creation_receipt():
    _creation_receipt.set(None)

def creation_receipt():
    return _creation_receipt.get()

def persistence_notice():
    protected_by_sheets = config.SHEETS_DURABLE_STORAGE and config.is_admin(config.get_current_user_id())
    if not protected_by_sheets and not os.getenv("YOBOT_PERSISTENT_DISK", os.getenv("JARVIS_PERSISTENT_DISK", "")).lower() == "true":
        return "Reminder saved on this server. A restart or deployment can erase it until permanent storage is connected; delivery is not guaranteed."
    return ""

DB_FILE = os.path.join(config.DATA_DIR, "reminders.db")

def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            message TEXT NOT NULL,
            remind_at TEXT NOT NULL,
            triggered BOOLEAN DEFAULT 0,
            repeat_interval_minutes INTEGER DEFAULT 0,
            is_recurring BOOLEAN DEFAULT 0,
            last_triggered_at TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # Check for missing columns in case of existing table
    c.execute("PRAGMA table_info(reminders)")
    cols = [col[1] for col in c.fetchall()]
    if "repeat_interval_minutes" not in cols:
        c.execute("ALTER TABLE reminders ADD COLUMN repeat_interval_minutes INTEGER DEFAULT 0")
    if "is_recurring" not in cols:
        c.execute("ALTER TABLE reminders ADD COLUMN is_recurring BOOLEAN DEFAULT 0")
    if "last_triggered_at" not in cols:
        c.execute("ALTER TABLE reminders ADD COLUMN last_triggered_at TEXT")
    conn.commit()
    conn.close()

init_db()

def _clean_reminder_message(raw_msg: str) -> str:
    # Normalize separators (e.g. 1;20 or 1.20 -> 1:20)
    msg = re.sub(r'(\d{1,2})[;.](\d{2})', r'\1:\2', raw_msg.strip())
    # Strip common leading conversational phrases
    patterns_strip = [
        r'^(?:so\s+)?(?:from\s+here\s+on\s+(?:words|out)\s+)?remind\s+(?:me\s+)?(?:to\s+|for\s+)?',
        r'^remind\s+(?:me\s+)?(?:to\s+|for\s+)?',
        r'^please\s+remind\s+(?:me\s+)?(?:to\s+|for\s+)?',
        r'^(?:and\s+)?(?:please\s+)?(?:can\s+you\s+|could\s+you\s+)?remind\s+me\s+(?:to\s+|for\s+)?',
    ]
    for p in patterns_strip:
        msg = re.sub(p, '', msg, flags=re.IGNORECASE).strip()

    # Strip trailing recurring interval mentions like 'for every 20 mins', 'every 20 minutes', 'every hour'
    msg = re.sub(r'(?:\s+for)?\s+every\s+\d+\s*(?:minutes?|mins?|m|hours?|hrs?|h|days?)', '', msg, flags=re.IGNORECASE).strip()
    msg = re.sub(r'(?:\s+for)?\s+every\s+(?:hour|half(?:\s+an)?\s+hour|day)', '', msg, flags=re.IGNORECASE).strip()
    msg = re.sub(r'\s+daily\b', '', msg, flags=re.IGNORECASE).strip()

    # Strip explicit time markers like 'at 7:45', 'at 7:45 pm', 'in 15 mins'
    msg = re.sub(r'\bat\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?', '', msg, flags=re.IGNORECASE).strip()
    msg = re.sub(r'\b(?:with\s+in|within|after|in)\s+\d+\s*(?:minutes?|mins?|m|hours?|hrs?|h)', '', msg, flags=re.IGNORECASE).strip()

    # Strip conversational fillers
    msg = re.sub(r'\b(?:okayy?|ok|please|thanks?)\b', '', msg, flags=re.IGNORECASE).strip()

    # Strip leading 'to ' or 'for ' if left behind
    msg = re.sub(r'^(?:to|for)\s+', '', msg, flags=re.IGNORECASE).strip()

    if not msg:
        msg = "General Reminder"
    # Capitalize first letter
    return msg[0].upper() + msg[1:] if len(msg) > 1 else msg.upper()

def create_reminder(
    message: str,
    delay_minutes: int = 0,
    time_str: str = "",
    repeat_interval_minutes: int = 0,
    is_recurring: bool = False,
    user_id: int = None
) -> dict:
    """
    Creates a one-time or recurring reminder.

    Parameters:
    - message: Content to remind about (e.g., 'Drink water', 'Team sync').
    - delay_minutes: Delay until first reminder in minutes.
    - time_str: Natural language time string (e.g. 'in 20 mins', 'every 20 mins', '19:45', '7:45 PM', 'every hour').
    - repeat_interval_minutes: If > 0, reminder will automatically reschedule and repeat indefinitely every N minutes until stopped.
    - is_recurring: Explicit flag for recurring reminders.
    """
    tz = config.get_tz()
    now = datetime.now(tz)
    combined_search_text = f"{message} {time_str}".lower()
    def invalid_time():
        return {"success": False, "status": "Please provide a valid future time or a positive reminder interval. No reminder was created."}
    if delay_minutes < 0 or repeat_interval_minutes < 0:
        return invalid_time()

    # Detect interval pattern in message or time_str
    detected_interval = 0
    match_rec_min = re.search(r'every\s+(\d+)\s*(?:minutes?|mins?|m)', combined_search_text)
    match_rec_hr = re.search(r'every\s+(\d+)\s*(?:hours?|hrs?|h)', combined_search_text)
    match_rec_every_hr = re.search(r'every\s+hour', combined_search_text)
    match_rec_half_hr = re.search(r'every\s+half(?:\s+an)?\s+hour', combined_search_text)
    match_rec_daily = re.search(r'daily|every\s+day', combined_search_text)

    if match_rec_min:
        detected_interval = int(match_rec_min.group(1))
    elif match_rec_hr:
        detected_interval = int(match_rec_hr.group(1)) * 60
    elif match_rec_half_hr:
        detected_interval = 30
    elif match_rec_every_hr:
        detected_interval = 60
    elif match_rec_daily:
        detected_interval = 1440

    if detected_interval > 0:
        is_recurring = True
        repeat_interval_minutes = detected_interval

    if repeat_interval_minutes > 0:
        is_recurring = True
    if (is_recurring or re.search(r'\bevery\b', combined_search_text)) and repeat_interval_minutes <= 0:
        return invalid_time()

    # Normalize time separators (e.g. 1;20 or 1.20 -> 1:20)
    norm_msg = re.sub(r'(\d{1,2})[;.](\d{2})', r'\1:\2', message)
    if time_str:
        time_str = re.sub(r'(\d{1,2})[;.](\d{2})', r'\1:\2', time_str)

    # If time_str was not passed, extract from message
    if not time_str and not delay_minutes:
        match_at = re.search(r'\bat\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)', norm_msg, flags=re.IGNORECASE)
        match_in_m = re.search(r'\b(?:with\s+in|within|after|in)\s+(\d+)\s*(?:minutes?|mins?|m)', norm_msg, flags=re.IGNORECASE)
        match_in_h = re.search(r'\b(?:with\s+in|within|after|in)\s+(\d+)\s*(?:hours?|hrs?|h)', norm_msg, flags=re.IGNORECASE)
        if match_at:
            time_str = match_at.group(1)
        elif match_in_h:
            delay_minutes = int(match_in_h.group(1)) * 60
        elif match_in_m:
            delay_minutes = int(match_in_m.group(1))

    remind_dt = None

    if delay_minutes and delay_minutes > 0:
        remind_dt = now + timedelta(minutes=delay_minutes)
    elif time_str:
        time_clean = time_str.strip().lower()
        has_am = time_clean.endswith("am")
        has_pm = time_clean.endswith("pm")

        match_min = re.search(r'(\d+)\s*(?:m|min|minute|minutes)', time_clean)
        match_hr = re.search(r'(\d+)\s*(?:h|hr|hour|hours)', time_clean)

        if match_hr and not match_rec_hr:
            hrs = int(match_hr.group(1))
            remind_dt = now + timedelta(hours=hrs)
        elif match_min and not match_rec_min:
            mins = int(match_min.group(1))
            remind_dt = now + timedelta(minutes=mins)
        else:
            time_upper = time_clean.upper()
            for fmt in ["%H:%M", "%I:%M %p", "%I:%M%p", "%I %p", "%I%p", "%H"]:
                try:
                    parsed = datetime.strptime(time_upper, fmt)
                    h = parsed.hour
                    m = parsed.minute

                    # Smart 12-hour resolution if AM/PM was omitted
                    if not has_am and not has_pm and 0 < h < 12:
                        dt_am = now.replace(hour=h, minute=m, second=0, microsecond=0)
                        dt_pm = now.replace(hour=h + 12, minute=m, second=0, microsecond=0)
                        # If current time is late morning, afternoon, or evening (>= 11:00 AM)
                        if now.hour >= 11:
                            if dt_pm >= now:
                                remind_dt = dt_pm  # Target is today's afternoon/evening!
                            elif dt_am > now:
                                remind_dt = dt_am
                            else:
                                remind_dt = dt_pm + timedelta(days=1)  # Target is tomorrow afternoon/evening
                        else:
                            # It's early morning (< 11:00 AM)
                            if dt_am >= now:
                                remind_dt = dt_am  # Target is this morning
                            else:
                                remind_dt = dt_pm  # Target is this afternoon
                    else:
                        remind_dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
                        if remind_dt < now:
                            remind_dt = remind_dt + timedelta(days=1)
                    break
                except ValueError:
                    continue

            if not remind_dt:
                for fmt in ["%Y-%m-%d %H:%M", "%Y-%m-%d %I:%M %p"]:
                    try:
                        parsed = datetime.strptime(time_upper, fmt)
                        remind_dt = tz.localize(parsed)
                        break
                    except ValueError:
                        continue

    # If recurring and no specific first time specified, first trigger fires in repeat_interval_minutes
    if not remind_dt:
        if is_recurring and repeat_interval_minutes > 0 and (not time_str or re.fullmatch(r'every\s+.+|daily', time_str.strip(), re.IGNORECASE)):
            remind_dt = now + timedelta(minutes=repeat_interval_minutes)
        else:
            return invalid_time()

    if re.search(r'\btomorrow\b', combined_search_text):
        tomorrow = now.date() + timedelta(days=1)
        remind_dt = tz.localize(datetime.combine(tomorrow, remind_dt.time().replace(tzinfo=None)))
    if remind_dt <= now:
        return invalid_time()

    clean_msg = _clean_reminder_message(message)
    user_id = config.resolve_user_id(user_id)
    remind_iso = remind_dt.isoformat()

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""
        INSERT INTO reminders (user_id, message, remind_at, triggered, repeat_interval_minutes, is_recurring)
        VALUES (?, ?, ?, 0, ?, ?)
    """, (user_id, clean_msg, remind_iso, repeat_interval_minutes, 1 if is_recurring else 0))
    rem_id = c.lastrowid
    conn.commit()
    conn.close()

    try:
        import backup_service
        backup_service.backup_all_databases()
    except Exception:
        pass

    diff_seconds = int((remind_dt - now).total_seconds())
    if diff_seconds > 0:
        hrs = diff_seconds // 3600
        mins = (diff_seconds % 3600) // 60
        if hrs > 0 and mins > 0:
            rel_str = f"in {hrs}h {mins}m"
        elif hrs > 0:
            rel_str = f"in {hrs}h"
        else:
            rel_str = f"in {max(mins, 1)}m"
    else:
        rel_str = "now"

    day_str = "Today" if remind_dt.date() == now.date() else remind_dt.strftime("%a, %b %d")
    formatted_time = f"{day_str} at {remind_dt.strftime('%I:%M %p')} ({rel_str})"

    if is_recurring:
        status_text = (
            f"Recurring reminder active for '{clean_msg}'. "
            f"Next reminder at {formatted_time}, repeating every {repeat_interval_minutes} minutes."
        )
    else:
        status_text = f"Reminder set for '{clean_msg}' at {formatted_time}."

    result = {
        "id": rem_id,
        "message": clean_msg,
        "remind_at": formatted_time,
        "is_recurring": is_recurring,
        "repeat_interval_minutes": repeat_interval_minutes,
        "status": status_text
    }
    notice = persistence_notice()
    if notice:
        result["status"] += "\n\n⚠️ " + notice
    _creation_receipt.set(result)
    return result

def reconcile_overdue_at_startup() -> dict:
    """Do not replay historical alerts from a redeployed database snapshot."""
    now = datetime.now(config.get_tz())
    # A verified durable restore contains genuine pending work, not the old
    # checked-in snapshot. Let the delivery job catch it up instead of deleting it.
    if os.getenv("YOBOT_PERSISTENT_DISK", os.getenv("JARVIS_PERSISTENT_DISK", "")).lower() == "true":
        return {"expired": 0, "rescheduled": 0}
    expired = rescheduled = 0
    conn = sqlite3.connect(DB_FILE)
    try:
        with conn:
            rows = conn.execute("SELECT id, remind_at, is_recurring, repeat_interval_minutes, user_id FROM reminders WHERE triggered IN (?, ?)", (PENDING, RETRY_DUE)).fetchall()
            for reminder_id, raw_time, recurring, interval, uid in rows:
                if config.SHEETS_DURABLE_STORAGE and config.is_admin(uid):
                    continue
                try:
                    due = datetime.fromisoformat(raw_time)
                    if due.tzinfo is None:
                        due = config.get_tz().localize(due)
                except (TypeError, ValueError):
                    conn.execute("UPDATE reminders SET triggered = 1 WHERE id = ?", (reminder_id,))
                    expired += 1
                    continue
                if due > now:
                    continue
                if recurring and interval and interval > 0:
                    next_due = now + timedelta(minutes=interval)
                    conn.execute("UPDATE reminders SET remind_at = ? WHERE id = ?", (next_due.isoformat(), reminder_id))
                    rescheduled += 1
                else:
                    conn.execute("UPDATE reminders SET triggered = 1 WHERE id = ?", (reminder_id,))
                    expired += 1
    finally:
        conn.close()
    if expired or rescheduled:
        import backup_service
        backup_service.backup_all_databases()
    return {"expired": expired, "rescheduled": rescheduled}

def get_due_reminders() -> list:
    """
    Returns all reminders that are due to trigger right now.
    """
    tz = config.get_tz()
    now_iso = datetime.now(tz).isoformat()

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""
        SELECT id, user_id, message, remind_at, repeat_interval_minutes, is_recurring, last_triggered_at, triggered
        FROM reminders
        WHERE triggered IN (?, ?) AND remind_at <= ?
    """, (PENDING, RETRY_DUE, now_iso))
    rows = c.fetchall()
    conn.close()

    return [
        {
            "id": r[0],
            "user_id": r[1],
            "message": r[2],
            "remind_at": r[3],
            "repeat_interval_minutes": r[4] or 0,
            "is_recurring": bool(r[5]),
            "last_triggered_at": r[6],
            "delivery_state": r[7]
        }
        for r in rows
    ]

def _transition(rem, expected, new_state, *, next_due=None, delivered_at=None):
    """Change only this due occurrence. A cancellation or newer slot wins."""
    with closing(sqlite3.connect(DB_FILE)) as db, db:
        result = db.execute("""
            UPDATE reminders SET triggered=?, remind_at=COALESCE(?,remind_at),
                                 last_triggered_at=COALESCE(?,last_triggered_at)
            WHERE id=? AND user_id=? AND remind_at=? AND triggered=?
        """, (new_state, next_due, delivered_at, rem["id"], rem["user_id"], rem["remind_at"], expected))
        return result.rowcount == 1


def claim_delivery(rem):
    """Persist the hold before Telegram can receive the message."""
    import backup_service
    previous = rem["delivery_state"]
    if previous not in (PENDING, RETRY_DUE) or not _transition(rem, previous, UNCERTAIN):
        return False
    # In Sheets mode guests recover only from their own local SQLite database.
    # Their records must not be included in the owner's workbook.
    if not config.SHEETS_DURABLE_STORAGE or config.is_admin(rem["user_id"]):
        try:
            saved = backup_service.backup_all_databases()
            if saved["status"] != "success":
                raise RuntimeError("Reminder claim backup pending")
        except Exception:
            # No send has started. If a cloud response was lost, a subsequent
            # claim must verify the remote hold again before sending.
            _transition(rem, UNCERTAIN, previous)
            raise
    with closing(sqlite3.connect(DB_FILE)) as db:
        return db.execute("SELECT 1 FROM reminders WHERE id=? AND user_id=? AND remind_at=? AND triggered=?",
                          (rem["id"], rem["user_id"], rem["remind_at"], UNCERTAIN)).fetchone() is not None


def finish_delivery(rem, *, delivered=False, retry_after=None):
    """Settle an acknowledged send or explicit rejection. Unknown outcomes stay held."""
    import backup_service
    now = datetime.now(config.get_tz())
    next_due = None
    if delivered:
        state = CLOSED
        if rem["is_recurring"] and rem["repeat_interval_minutes"] > 0:
            state = PENDING
            next_due = now + timedelta(minutes=rem["repeat_interval_minutes"])
    elif retry_after is not None and rem["delivery_state"] == PENDING:
        state = RETRY_DUE
        delay = retry_after if isinstance(retry_after, timedelta) else timedelta(seconds=retry_after)
        next_due = now + max(delay, timedelta(seconds=15))
    else:
        state = REJECTED
    if _transition(rem, UNCERTAIN, state, next_due=next_due.isoformat() if next_due else None,
                   delivered_at=now.isoformat() if delivered else None):
        backup_service.backup_all_databases()


def reschedule_recurring_reminder(reminder_id: int, interval_minutes: int) -> str:
    """
    Advances a recurring reminder to trigger again after interval_minutes.
    Keeps triggered=0 so it repeats indefinitely.
    """
    tz = config.get_tz()
    now = datetime.now(tz)
    next_remind_dt = now + timedelta(minutes=interval_minutes)
    next_remind_iso = next_remind_dt.isoformat()
    now_iso = now.isoformat()

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""
        UPDATE reminders
        SET remind_at = ?, last_triggered_at = ?, triggered = 0
        WHERE id = ?
    """, (next_remind_iso, now_iso, reminder_id))
    conn.commit()
    conn.close()

    try:
        import backup_service
        backup_service.backup_all_databases()
    except Exception:
        pass

    return next_remind_dt.strftime("%I:%M %p")

def mark_reminder_triggered(reminder_id: int):
    """
    Marks a one-time reminder as triggered so it will not fire again.
    """
    tz = config.get_tz()
    now_iso = datetime.now(tz).isoformat()

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("UPDATE reminders SET triggered = 1, last_triggered_at = ? WHERE id = ?", (now_iso, reminder_id))
    conn.commit()
    conn.close()

    try:
        import backup_service
        backup_service.backup_all_databases()
    except Exception:
        pass

def stop_recurring_reminders(keyword: str = "", user_id: int = None) -> dict:
    """
    Stops/disables recurring reminders.
    If keyword is provided (e.g. 'water'), stops recurring reminders matching that keyword.
    If keyword is empty or 'all', stops all recurring reminders for the active user.
    """
    user_id = config.resolve_user_id(user_id)

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    if keyword and keyword.strip().lower() != "all":
        search_kw = f"%{keyword.strip().lower()}%"
        c.execute("""
            UPDATE reminders
            SET triggered = 1
            WHERE user_id = ? AND triggered IN (?, ?, ?, ?) AND is_recurring = 1 AND LOWER(message) LIKE ?
        """, (user_id, PENDING, RETRY_DUE, UNCERTAIN, REJECTED, search_kw))
    else:
        c.execute("""
            UPDATE reminders
            SET triggered = 1
            WHERE user_id = ? AND triggered IN (?, ?, ?, ?) AND is_recurring = 1
        """, (user_id, PENDING, RETRY_DUE, UNCERTAIN, REJECTED))

    rows_affected = c.rowcount
    conn.commit()
    conn.close()

    try:
        import backup_service
        backup_service.backup_all_databases()
    except Exception:
        pass

    target_str = f"'{keyword}'" if keyword and keyword != "all" else "all"
    if rows_affected > 0:
        return {
            "success": True,
            "count": rows_affected,
            "status_message": f"Successfully stopped {rows_affected} recurring reminder(s) for {target_str}."
        }
    else:
        return {
            "success": False,
            "count": 0,
            "status_message": f"No active recurring reminders found matching {target_str}."
        }

def delete_reminder(reminder_id: int, user_id: int = None) -> dict:
    """
    Deletes a reminder by ID.
    """
    user_id = config.resolve_user_id(user_id)

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("DELETE FROM reminders WHERE id = ? AND user_id = ?", (reminder_id, user_id))
    rows_affected = c.rowcount
    conn.commit()
    conn.close()

    try:
        import backup_service
        backup_service.backup_all_databases()
    except Exception:
        pass

    if rows_affected > 0:
        return {"success": True, "status_message": f"Reminder #{reminder_id} deleted."}
    return {"success": False, "status_message": f"Reminder #{reminder_id} not found."}

def list_active_reminders(user_id: int = None) -> list:
    """
    Lists all currently active (untriggered) reminders for the user.
    """
    user_id = config.resolve_user_id(user_id)

    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""
        SELECT id, message, remind_at, repeat_interval_minutes, is_recurring
        FROM reminders
        WHERE user_id = ? AND triggered IN (?, ?)
        ORDER BY remind_at ASC
    """, (user_id, PENDING, RETRY_DUE))
    rows = c.fetchall()
    conn.close()

    result = []
    tz = config.get_tz()
    for r in rows:
        rem_id, msg, r_at, interval, is_rec = r
        try:
            dt = datetime.fromisoformat(r_at)
            formatted = dt.strftime("%I:%M %p on %b %d")
        except Exception:
            formatted = r_at

        recurrence_desc = f"Repeats every {interval} mins" if is_rec and interval > 0 else "One-time"
        result.append({
            "id": rem_id,
            "message": msg,
            "remind_at": formatted,
            "raw_remind_at": r_at,
            "is_recurring": bool(is_rec),
            "repeat_interval_minutes": interval or 0,
            "recurrence": recurrence_desc
        })
    return result

def get_reminder_history(limit: int = 20) -> list:
    """Return the authenticated user's recent records, including delivery state."""
    uid = config.resolve_user_id()
    conn = sqlite3.connect(DB_FILE)
    try:
        rows = conn.execute("SELECT id,message,remind_at,triggered,last_triggered_at,is_recurring FROM reminders WHERE user_id=? ORDER BY id DESC LIMIT ?", (uid, max(1, min(int(limit), 100)))).fetchall()
        return [{"id": r[0], "message": r[1], "remind_at": r[2],
                 "state": delivery_description(r[3], r[4], r[5]),
                 "last_delivered_at": r[4], "needs_review": r[3] in (UNCERTAIN, REJECTED)} for r in rows]
    finally:
        conn.close()

def describe_reminder_history() -> str:
    rows = get_reminder_history()
    if not rows:
        return ("No reminder records are present in your current database. That does not prove one was never scheduled: "
                "the server may have restarted and lost its local records. Permanent storage is needed to verify history across restarts.")
    lines = ["Your recent reminder records:"]
    for row in rows:
        due = datetime.fromisoformat(row["remind_at"])
        if due.tzinfo is None:
            due = config.get_tz().localize(due)
        lines.append(f"• #{row['id']} {row['message']} — {due.astimezone(config.get_tz()).strftime('%d %b %Y, %I:%M %p')}: {row['state']}")
    if any(row["needs_review"] for row in rows):
        lines.append("Check your Telegram chat before setting a replacement reminder. A paused recurring reminder will not send its next occurrence.")
    return "\n".join(lines)
