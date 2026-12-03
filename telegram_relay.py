"""Private Telegram relay for the owner's first linked contact."""
import asyncio
from contextlib import closing
from datetime import datetime
import re
import sqlite3
from pathlib import Path

from telegram import ForceReply
from telegram.error import TelegramError

import config

AISHWARYA = 8222441411
LINK = "Connect me to Revanth"
DB = Path(config.DATA_DIR) / "telegram_connections.db"
NAMES = {config.ADMIN_USER_ID: "Revanth", AISHWARYA: "Aishwarya"}


def connection(user_id, enable=None):
    if config.SHEETS_DURABLE_STORAGE:
        return cloud_state("linked" if enable is None else ("connect" if enable else "disconnect"))
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS linked (user_id INTEGER PRIMARY KEY)")
        if enable is True:
            db.execute("INSERT OR IGNORE INTO linked VALUES (?)", (user_id,))
        elif enable is False:
            db.execute("DELETE FROM linked WHERE user_id=?", (user_id,))
        return bool(db.execute("SELECT 1 FROM linked WHERE user_id=?", (user_id,)).fetchone())


def pending(action, body=None):
    if config.SHEETS_DURABLE_STORAGE:
        return cloud_state(action, body)
    # One outstanding message for the owner-to-Aishwarya link.
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS pending (id INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT body FROM pending WHERE id=1").fetchone()
        if action == "save" and not row:
            db.execute("INSERT INTO pending VALUES (1,?)", (body,))
        if action == "take" and row:
            db.execute("DELETE FROM pending WHERE id=1")
        return row[0] if row else None


def cloud_state(action, body=None):
    import sheets_store
    service, sid = sheets_store.connect()
    api = service.spreadsheets()
    values = api.values()
    target = "'_telegram_relay'!A1:B1"
    from googleapiclient.errors import HttpError
    try:
        rows = values.get(spreadsheetId=sid, range=target).execute().get("values", [])
    except HttpError as exc:
        if exc.resp.status != 400:
            raise
        # Sheets also returns 400 for unrelated invalid requests. Verify that
        # the worksheet itself is missing before treating this as a new relay.
        meta = api.get(spreadsheetId=sid, fields="sheets(properties(sheetId,title))").execute()
        sheets = [sheet["properties"] for sheet in meta["sheets"]]
        if any(sheet["title"] == "_telegram_relay" for sheet in sheets):
            raise
        if action == "linked":
            return False
        if action in ("peek", "take", "disconnect"):
            return None
        if action not in ("connect", "save"):
            raise ValueError("Unknown relay action")
        sheet_id = max((sheet["sheetId"] for sheet in sheets), default=0) + 1
        first_row = ["connected", ""] if action == "connect" else ["", body]
        # One operation: a conflict cannot leave an empty connection or
        # overwrite a worksheet that another writer just created.
        api.batchUpdate(spreadsheetId=sid, body={"requests": [
            {"addSheet": {"properties": {"sheetId": sheet_id, "title": "_telegram_relay", "hidden": True}}},
            {"updateCells": {"range": {"sheetId": sheet_id}, "fields": "userEnteredValue",
                             "rows": [{"values": [{"userEnteredValue": {"stringValue": text}}
                                                  for text in first_row]}]}},
        ]}).execute()
        return None
    linked, queued = ((rows[0] if rows else []) + ["", ""])[:2]
    if action == "linked":
        return linked == "connected"
    if action == "peek":
        return queued
    if action == "save" and queued:
        return queued
    if action == "connect":
        linked = "connected"
    elif action == "disconnect":
        linked, queued = "", ""
    elif action == "save":
        queued = body
    elif action == "take":
        queued = ""
    values.update(spreadsheetId=sid, range=target, valueInputOption="RAW",
                  body={"values": [[linked, queued]]}).execute()
    return rows[0][1] if action == "take" and rows and len(rows[0]) > 1 else None


def parse_message(text, peer):
    name = r"(?:Aishwarya(?: Patil)?|Ishwarya|Ayshorya|Aishwarya|my girlfriend|my girl friend)" if peer == AISHWARYA else r"Revanth(?: Sir)?"
    start = r"(?:please\s+)?"
    for pattern in (
        start + r"(?:tell|ask|message|text|send (?:a |the )?(?:telegram )?message to)\s+" + name + r"(?:\s*[:,]\s*|\s+)(.+)",
        start + r"send\s+(.+?)\s+to\s+" + name + r"[.!]?",
    ):
        m = re.fullmatch(pattern, text, re.I | re.S)
        if m:
            return m[1].strip().strip('“”"')
    if re.search(r"\bto\s+" + name + r"\b", text, re.I):
        resend = re.search(r'\bplease (?:re)?send(?: (?:it|us|her|him|again|immediately))*[, :]+"([^"]+)"[.!]?$', text, re.I)
        if resend:
            return resend[1]
    return None


def recorded_reply_status():
    """Summarize only check-in and Telegram messages explicitly shared with the owner."""
    import assistant_state
    owner = config.ADMIN_USER_ID
    today = datetime.now(config.get_tz()).date().isoformat()
    workflow = assistant_state.get(owner, "checkin") or {}
    lines = []
    if workflow.get("recipient") == AISHWARYA:
        for slot in ("morning", "evening"):
            answer = workflow.get("responses", {}).get(f"{today} {slot}")
            if answer:
                lines.append(f"Aishwarya’s {slot} check-in today: {answer[:450]}")
    if not lines:
        lines.append("YoBot has no check-in reply from Aishwarya today.")
        if workflow.get("recipient") == AISHWARYA and workflow.get("status") == "active":
            deliveries = workflow.get("deliveries", {})
            for slot in ("evening", "morning"):
                delivery = deliveries.get(f"{today} {slot}")
                if delivery:
                    outcome = "was sent" if delivery.get("status") == "sent" else "has unconfirmed delivery"
                    lines.append(f"Today’s {slot} prompt {outcome}.")
                    break
            else:
                lines.append("YoBot has no prompt on record for today.")
    rows = assistant_state.get(owner, "outbox", {})
    latest = next((r for r in reversed(rows.values())
                   if r.get("sender") == AISHWARYA and r.get("recipient") == owner), None)
    if latest:
        lines.append("Latest incoming Telegram message from Aishwarya on record: " + latest["body"][:450])
    else:
        lines.append("YoBot has no incoming Telegram message from her on record.")
    return "\n".join(lines)


def is_reply_question(text):
    return bool(re.fullmatch(r"(?:so[, ]+)?(?:did|has)\s+(?:she|aishwarya)\s+"
                    r"(?:reply|replyed|replied|respond|responded)(?:\s+back)?"
                    r"(?:\s+(?:to (?:the |her )?check-in|yet))?[?!.\s]*", text.strip(), re.I))


async def owner_followup(update, context, text):
    if update.effective_user.id != config.ADMIN_USER_ID or update.effective_chat.type != "private":
        return None
    text = text.strip()
    if is_reply_question(text):
        try:
            return await asyncio.to_thread(recorded_reply_status)
        except Exception:
            return "I couldn’t read the saved replies just now. Please try daily check-in status."

    request = re.fullmatch(r"(?:please\s+)?ask\s+(aishwarya|ishwarya|her)\b\s*(:?)\s*(.+)", text, re.I)
    if not request:
        return None
    who, colon, body = request.groups()
    body = body.strip()
    # Qualifiers may apply to the send itself. Keep these out of both the
    # immediate relay and the model-driven action path.
    if re.search(r"\b(?:do not|don['’]t|never)\s+(?:send|forward|ask|message|contact)\b|"
                 r"\b(?:only if|unless|wait until|before sending|(?:when|after|if) I confirm|"
                 r"send (?:it |this )?(?:later|tomorrow))\b", body, re.I):
        return "I haven’t sent anything. When you’re ready, use “Ask Aishwarya: <your question>”."
    # Translate only complete indirect day-report questions. Preserve the exact
    # wording of a direct question addressed to the recipient.
    day_report = re.fullmatch(
        r"(?:that\s+)?(?:what|waht)(?:\s+(?:and\s+)?all)?\s+"
        r"(?:she\s+did|did\s+she\s+do|did\s+you\s+do)\s+"
        r"(?:from\s+)?(?:the\s+)?(?:morning|mroning)\s+(?:to|till|until)\s+"
        r"(?:the\s+)?(?:evening|evning)\s*[?.!]*", body, re.I)
    if day_report and not colon:
        body = "What did you do from morning to evening?"
    elif not colon:
        if who.casefold() == "her":
            return "Who should I ask? To message Aishwarya, use “Ask Aishwarya: <your question>”."
        return None
    elif not body.endswith("?") and not re.match(
            r"(?:what|when|where|which|who|why|how|is|are|can|could|did|do|"
            r"does|have|has|would|will|was|were|should)\b", body, re.I):
        return "What question should I send to Aishwarya?"
    if who.casefold() == "her":
        return "Do you mean Aishwarya? To send the question, say:\nAsk Aishwarya: " + body
    return await send_to_peer(update, context, AISHWARYA, body)


async def deliver(bot, uid, peer, body):
    return await bot.send_message(chat_id=peer, text=f"Telegram message from {NAMES[uid]}:\n{body}",
                           reply_markup=ForceReply(input_field_placeholder="Type your reply"))


async def handle(update, context, transcript=None):
    msg = update.message
    uid = update.effective_user.id
    if uid not in NAMES or update.effective_chat.type != "private":
        return False
    text = (transcript or msg.text or "").strip()
    if text.lower() == "telegram outbox" and uid == config.ADMIN_USER_ID:
        import assistant_state
        rows = assistant_state.get(config.ADMIN_USER_ID, "outbox", {})
        lines = [f"{key[:12]}: {row['status']} — {row['body'][:150]}"
                 for key, row in list(rows.items())[-10:]]
        await msg.reply_text("Recent Telegram deliveries:\n" + ("\n".join(lines) or "No queued messages.") +
                             "\nFor uncertain deliveries, check the recipient chat before sending a new message.")
        return True
    connect = re.fullmatch(r"connect me(?: to|,)?\s+revanth[.!]?", text, re.I)
    if uid == AISHWARYA and (connect or text.casefold() == "disconnect from revanth"):
        enabled = bool(connect)
        connection(uid, enabled)
        await msg.reply_text("Connected. You can now say ‘Send hello to Revanth’." if enabled else "Disconnected.")
        if enabled and config.is_authorized(config.ADMIN_USER_ID):
            import relay_outbox
            import assistant_state
            # Migrate the old single pending message without losing it before persistence.
            queued = pending("peek")
            if queued:
                import hashlib
                relay_outbox.enqueue(config.ADMIN_USER_ID, uid, queued,
                                     "legacy:" + hashlib.sha256(queued.encode()).hexdigest())
                pending("take")
            rows = assistant_state.get(config.ADMIN_USER_ID, "outbox", {})
            for key, row in rows.items():
                if row["status"] == "waiting" and row["recipient"] == uid:
                    status = await relay_outbox.send(context.bot, key, deliver)
                    await context.bot.send_message(chat_id=config.ADMIN_USER_ID, text=status)
        return True

    peer = AISHWARYA if uid == config.ADMIN_USER_ID else config.ADMIN_USER_ID
    original = msg.reply_to_message
    prefix = f"Telegram message from {NAMES[peer]}:\n"
    if (original and original.from_user and original.from_user.id == context.bot.id
            and (original.text or "").startswith(prefix)):
        body = text
    else:
        if re.search(r"\b(?:email|gmail|e-mail)\b", text, re.I):
            return False
        body = parse_message(text, peer)
        if not body:
            if re.search(r"\b(?:send|sent|resend|repeat|message)\b", text, re.I) and (
                re.search(r"\b(?:aishwarya|ishwarya|ayshorya|revanth|same message)\b", text, re.I)
            ):
                import assistant_state
                rows = assistant_state.get(config.ADMIN_USER_ID, "outbox", {})
                waiting = any(row["status"] == "waiting" and row["sender"] == uid for row in rows.values())
                if not waiting and uid == config.ADMIN_USER_ID:
                    waiting = pending("peek")
                status = "Your message is waiting for Aishwarya to connect." if waiting else "No message is queued."
                await msg.reply_text(f"{status} To send on Telegram, say: Tell {NAMES[peer]} followed by your message.")
                return True
            if re.match(r"(?:please )?send (?:a |the )?(?:telegram )?message to ", text, re.I):
                await msg.reply_text(f"Which Telegram contact did you mean? Try: Tell {NAMES[peer]} followed by your message.")
                return True
            return False
    await msg.reply_text(await send_to_peer(update, context, peer, body))
    return True


async def send_to_peer(update, context, peer, body):
    """Check access and use the same durable outbox for every relay entry point."""
    uid = update.effective_user.id
    msg = update.message
    if not config.is_authorized(peer):
        return "This Telegram contact is unavailable."
    outgoing = f"Telegram message from {NAMES[uid]}:\n{body}"
    if len(outgoing.encode("utf-16-le")) // 2 > 4096:
        return "Please shorten the message so it fits in one Telegram message."
    linked = await asyncio.to_thread(connection, AISHWARYA)
    if not linked and uid != config.ADMIN_USER_ID:
        return "To enable messaging, say: Connect me to Revanth"
    import relay_outbox
    request_id = getattr(update, "update_id", None)
    if request_id is None:
        request_id = f"{update.effective_chat.id}:{msg.message_id}"
    key, status = await asyncio.to_thread(relay_outbox.enqueue, uid, peer, body, request_id)
    if status == "sent":
        return "This message was already sent on Telegram."
    if status != "waiting":
        return "This message was already processed. Check telegram outbox before sending it again."
    if not linked:
        return "Your message is saved and waiting for Aishwarya to connect."
    return await relay_outbox.send(context.bot, key, deliver)
