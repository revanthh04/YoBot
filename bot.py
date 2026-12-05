import os
import io
import re
import logging
import asyncio
import json
from datetime import time, timedelta
import time as clock
import tempfile
from http.server import HTTPServer, BaseHTTPRequestHandler
import threading
from html import escape

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, RetryAfter
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters
)

import config
import ai_agent
import provider_router
import assistant_state
import checkin_service
import device_service
import notes_service
import habits_service
import tasks_service
import expenses_service
import weather_service
import cricket_service
import calc_service
import voice_service
import speech_input
import request_progress
from localized_commands import parse_localized_command
import calendar_service
import gmail_service
import reminders_service
import books_service
import backup_service
import sheets_service
import sheets_store
import google_accounts
import personal_sheets
from urllib.parse import urlsplit, parse_qs
import linkedin_service

# Logging setup
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
# HTTP client request logs include Telegram bot credentials in URL paths.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)
logger = logging.getLogger("YoBot")

# Markdown to Telegram HTML Converter for Beautiful Rich Text
def markdown_to_telegram_html(text: str) -> str:
    if not text:
        return ""

    def escape_tg(s: str) -> str:
        return s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')

    code_blocks = []
    def save_code_block(match):
        code_blocks.append(escape_tg(match.group(1)))
        return f"ZZCODEBLOCK{len(code_blocks)-1}ZZ"

    inline_codes = []
    def save_inline_code(match):
        inline_codes.append(escape_tg(match.group(1)))
        return f"ZZINLINECODE{len(inline_codes)-1}ZZ"

    # Save code blocks
    text = re.sub(r'```(?:[a-zA-Z0-9_-]+)?\n?(.*?)```', save_code_block, text, flags=re.DOTALL)
    text = re.sub(r'`([^`\n]+)`', save_inline_code, text)

    # Escape HTML special characters on the main text
    text = escape_tg(text)

    # Replace bold italics ***text*** -> <b><i>text</i></b>
    text = re.sub(r'\*\*\*(.+?)\*\*\*', r'<b><i>\1</i></b>', text)

    # Replace bold **text** -> <b>\1</b>
    text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', text)

    # Replace italic *text* or _text_ -> <i>\1</i>
    text = re.sub(r'(?<!\w)\*(.+?)\*(?!\w)', r'<i>\1</i>', text)
    text = re.sub(r'(?<!\w)_(.+?)_(?!\w)', r'<i>\1</i>', text)

    # Replace headers # Title -> <b>Title</b>
    text = re.sub(r'^[#]{1,6}\s*(.*)$', r'<b>\1</b>', text, flags=re.MULTILINE)

    # Clean bullet points '* ' to '• '
    text = re.sub(r'^\s*[\*\-]\s+', '• ', text, flags=re.MULTILINE)

    # Remove any stray asterisks that were not closed
    text = text.replace('*', '')

    # Restore code blocks and inline codes
    for i, cb in enumerate(code_blocks):
        text = text.replace(f"ZZCODEBLOCK{i}ZZ", f"<pre><code>{cb}</code></pre>")
    for i, ic in enumerate(inline_codes):
        text = text.replace(f"ZZINLINECODE{i}ZZ", f"<code>{ic}</code>")

    return text.strip()

async def send_rich_reply(update: Update, text: str):
    warning = sheets_store.warning_text()
    if warning and warning not in text:
        text = f"{text}\n\n{warning}"
    html_text = markdown_to_telegram_html(text)
    try:
        await update.message.reply_text(html_text, parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.warning(f"Telegram HTML parse error: {e}, sending plain clean text")
        clean = re.sub(r'<[^>]+>', '', html_text)
        await update.message.reply_text(clean)

last_checkin_tick = 0


async def run_checkin_tick(context):
    global last_checkin_tick
    started = int(clock.time())
    await checkin_service.tick(context)
    last_checkin_tick = started


# Public health, OAuth callback and Telegram webhook server
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        import telegram_webhook
        self.send_response(telegram_webhook.receive(self))
        self.end_headers()

    def _send_liveness(self, *, body):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            self.wfile.write(b'{"status":"alive"}')

    def do_GET(self):
        if urlsplit(self.path).path == "/livez":
            return self._send_liveness(body=True)
        from public_pages import html_page
        page = html_page(urlsplit(self.path).path)
        if page is not None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(page)
            return
        if urlsplit(self.path).path == "/google/callback":
            try:
                if not google_accounts.setup_ready():
                    raise ValueError("Personal sign-in not configured")
                message = google_accounts.oauth_callback(parse_qs(urlsplit(self.path).query))
                status = 200
            except Exception:
                message = "Google sign-in could not be completed. Return to Telegram and use /connectgoogle to try again."
                status = 400
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(message.encode("utf-8"))
            return
        storage = sheets_store.health_status()
        ready = not storage.get("enabled") or storage.get("ready", False)
        self.send_response(200 if ready else 503)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"status": "ok" if ready else "unavailable",
                                    "revision": os.getenv("RENDER_GIT_COMMIT", "local"),
                                    "service": "YoBot AI Assistant", "storage": storage,
                                    "last_checkin_tick": last_checkin_tick}).encode("utf-8"))

    def do_HEAD(self):
        if urlsplit(self.path).path == "/livez":
            return self._send_liveness(body=False)
        storage = sheets_store.health_status()
        ready = not storage.get("enabled") or storage.get("ready", False)
        self.send_response(200 if ready else 503)
        self.send_header("Content-Type", "application/json")
        self.end_headers()

    def log_message(self, format, *args):
        pass  # Suppress health check access logs

def start_health_server(port=8080):
    try:
        server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        logger.info(f"Health check HTTP server running on port {port}")
    except Exception as e:
        if os.getenv("RENDER_EXTERNAL_URL"):
            raise RuntimeError(f"Could not start Telegram webhook server on port {port}") from e
        logger.warning(f"Could not start health check server on port {port}: {e}")

# Security check decorator
def restricted(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        user = update.effective_user
        if not user:
            return
        user_id = user.id
        if not config.is_authorized(user_id):
            logger.warning(f"Unauthorized access attempt by user {user_id}")
            if update.message:
                await update.message.reply_text("⛔ Access Denied.")
            return
        chat = update.effective_chat
        if not chat or chat.type != "private":
            if update.message:
                await update.message.reply_text("Please use your private YoBot chat for this request.")
            return
        # Set context-isolated active user for this async request
        name = user.first_name or "Friend"
        if config.is_admin(user_id):
            name = "Revanth Sir"
        with config.user_context(user_id, name):
            return await func(update, context, *args, **kwargs)
    return wrapper

def admin_only(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        user_id = update.effective_user.id
        if not config.is_admin(user_id):
            logger.warning(f"Non-admin user {user_id} attempted admin command {func.__name__}")
            if update.message:
                await update.message.reply_text("⛔ This integration is private and restricted to Revanth Sir.")
            return
        return await func(update, context, *args, **kwargs)
    return wrapper

# Command Handlers
async def cmd_myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user and update.effective_chat.type == "private":
        await update.message.reply_text(f"Your Telegram user ID: {update.effective_user.id}. Share this ID with the bot owner to request access.")


@restricted
@admin_only
async def cmd_models(update, context):
    args = [arg.casefold() for arg in context.args]
    if args == ["test"]:
        def gemini(model):
            return ai_agent.genai_client.models.generate_content(model=model, contents="Reply OK.").text
        status = await asyncio.to_thread(provider_router.probe, gemini)
    elif not args:
        status = provider_router.status_text()
    else:
        await update.message.reply_text("Use /models for status or /models test to check each configured provider.")
        return
    await update.message.reply_text(status)


async def notify_model_issues(context):
    # Use an owner-scoped receipt so sleeping free instances don't announce the same
    # missing key on every cold start. Preserve pending notices across send failures.
    notice = provider_router.take_alert() or context.bot_data.get("pending_provider_notice")
    if not notice:
        return
    context.bot_data["pending_provider_notice"] = notice
    try:
        prior = await asyncio.to_thread(assistant_state.get, config.ADMIN_USER_ID, "provider_notice", "")
        if notice != prior:
            await context.bot.send_message(chat_id=config.ADMIN_USER_ID,
                text="YoBot AI provider update\n" + notice + "\nUse /models for all providers.")
            await asyncio.to_thread(assistant_state.set_value, config.ADMIN_USER_ID, "provider_notice", notice)
        context.bot_data.pop("pending_provider_notice", None)
    except Exception as exc:
        logger.warning("Owner provider notice pending (%s)", type(exc).__name__)


@restricted
@admin_only
async def cmd_manager(update, context):
    await update.message.reply_text(await asyncio.to_thread(manager_status))


def manager_status():
    storage = sheets_store.health_status()
    if storage.get("enabled"):
        storage_line = ("Owner records synced to Google Sheets." if storage.get("ready") and not storage.get("pending")
                        else "Owner storage recovery or synchronization is pending.")
    else:
        storage_line = "Owner storage uses the configured local data directory."
    if last_checkin_tick:
        age = max(0, int(clock.time()) - last_checkin_tick)
        scheduler = f"The last completed check-in scheduler pass was {age} seconds ago."
    else:
        scheduler = "Awaiting the first completed check-in scheduler pass."
    return "\n".join(["YoBot operations", storage_line, scheduler, "Use /remind history for delivery records.",
                      "Use /models to see provider availability."])


@restricted
async def cmd_google(update: Update, context: ContextTypes.DEFAULT_TYPE):
    command = update.message.text.split()[0].split("@")[0].lower()
    try:
        if command == "/connectgoogle":
            result = await asyncio.to_thread(google_accounts.begin_connection)
        elif command == "/confirmgoogle":
            result = await asyncio.to_thread(google_accounts.confirm_connection, context.args[0]) if len(context.args) == 1 else "Use /confirmgoogle followed by the code shown after Google sign-in."
        elif command == "/disconnectgoogle":
            result = await asyncio.to_thread(google_accounts.disconnect)
        else:
            result = "Your personal Google account is connected." if await asyncio.to_thread(google_accounts.connected) else "No personal Google account is connected. Use /connectgoogle."
        ai_agent.chat_sessions.pop(update.effective_user.id, None)
    except Exception:
        result = "Google connection settings are temporarily unavailable. Nothing was shared with another user. Please try again later."
    await update.message.reply_text(result, disable_web_page_preview=True)


@restricted
async def cmd_forgetchat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.args != ["confirm"]:
        await update.message.reply_text(
            "Send /forgetchat confirm to clear your recent AI conversation and cached answers "
            "from YoBot. Your notes, tasks, drafts, shared check-ins and Telegram chat are kept.")
        return
    try:
        await asyncio.to_thread(ai_agent.forget_conversation)
    except Exception:
        await update.message.reply_text("I couldn't verify the deletion. Please try /forgetchat confirm again.")
        return
    await update.message.reply_text("Cleared your recent AI conversation and cached answers from YoBot.")


@restricted
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user_name = update.effective_user.first_name or "Friend"

    if config.is_admin(user_id):
        welcome_text = (
            "🤖 **YoBot Executive AI Assistant Online**\n\n"
            "Welcome back, Revanth Sir.\n\n"
            "**Master Workstation Commands:**\n"
            "• `/device` or `/pc` — Workstation telemetry (CPU, RAM, Battery)\n"
            "• `/screenshot` — Capture live desktop screen\n"
            "• `/lock` — Lock computer workstation\n"
            "• `/volume [action]` — PC Volume control (mute, up, down)\n"
            "• `/clipboard [text]` — View or set PC clipboard\n"
            "• `/models` — AI provider status and key guidance\n"
            "• `/manager` — Storage and scheduling diagnostics\n"
            "• `/vault` — Data Guardian database backup & integrity status\n\n"
            "**Personal Assistant Commands:**\n"
            "• `/forgetchat` — Clear recent AI conversation memory\n"
            "• `/tasks` — Manage your to-do list\n"
            "• `/notes [query]` — Second Brain notes search\n"
            "• `/books` — Track reading list and book page progress\n"
            "• `/expenses` — View monthly expense ledger\n"
            "• `/sheets` — Live Google Sheets spreadsheet dashboard link & status\n"
            "• `/syncsheets` — Force sync all databases to Google Sheets\n"
            "• `/habits` — Habit streaks and daily check-ins\n"
            "• `/weather [city]` — Live weather forecast\n"
            "• `/cricket` — Live cricket scores\n"
            "• `/convert [amt] [from] [to]` — Currency conversion\n"
            "• `/agenda` — Google Calendar upcoming meetings\n"
            "• `/emails` — Check recent unread Gmail messages\n"
            "• `/linkedin [text]` — Post an update to LinkedIn or check status\n"
            "• `/briefing` — Trigger morning briefing\n"
            "• `/speak [text]` — Synthesize neural voice note\n\n"
            "💡 *You can also simply type or send voice memos in natural language!*"
        )
    else:
        welcome_text = (
            f"🤖 **Hello {user_name}! Welcome to your Personal AI Assistant**\n\n"
            "I am ready to assist you with your daily tasks, spendings, notes, and English coaching!\n\n"
            "**Your Personal Commands:**\n"
            "• `/expenses` — Track your personal spendings\n"
            "• `/forgetchat` — Clear recent AI conversation memory\n"
            "• `/tasks` — Manage your personal to-do list\n"
            "• `/notes [query]` — Save and search personal notes\n"
            "• `/books` — Track your reading list and page progress\n"
            "• `/habits` — Track your daily habit streaks\n"
            "• `/remind [mins] [message]` — Set personal reminders\n"
            "• `/weather [city]` — Live weather forecast\n"
            "• `/cricket` — Live cricket scores\n"
            "• `/convert [amt] [from] [to]` — Currency exchange\n"
            "• `/speak [text]` — Spoken voice reply\n\n"
            "💡 *Feel free to type any question in natural language, practice English, or send voice notes!*"
        )
    await send_rich_reply(update, welcome_text)

@restricted
@admin_only
async def cmd_device(update: Update, context: ContextTypes.DEFAULT_TYPE):
    stats = device_service.get_system_stats()
    text = (
        "🖥️ **Workstation Telemetry:**\n"
        f"• **OS:** `{stats['os']}`\n"
        f"• **CPU Load:** `{stats['cpu_percent']}`\n"
        f"• **RAM:** `{stats['ram_used']}`\n"
        f"• **Storage:** `{stats['disk_free']}`\n"
        f"• **Battery:** `{stats['battery']}`"
    )
    await send_rich_reply(update, text)

@restricted
@admin_only
async def cmd_screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("📸 Capturing desktop screenshot...")
    try:
        shot_bytes = device_service.take_screenshot()
        await update.message.reply_photo(photo=shot_bytes, caption="🖥️ Current Desktop Screen")
    except Exception as e:
        await update.message.reply_text(f"❌ Failed to capture screenshot: {e}")

@restricted
@admin_only
async def cmd_lock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    locked = device_service.lock_workstation()
    if locked:
        await update.message.reply_text("🔒 Workstation locked successfully.")
    else:
        await update.message.reply_text("⚠️ Could not lock workstation (Non-Windows platform or permission denied).")

@restricted
@admin_only
async def cmd_volume(update: Update, context: ContextTypes.DEFAULT_TYPE):
    action = context.args[0] if context.args else "mute"
    res = device_service.set_volume(action)
    await update.message.reply_text(f"🔊 {res}")

@restricted
@admin_only
async def cmd_clipboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.args:
        text = " ".join(context.args)
        res = device_service.set_clipboard(text)
        await update.message.reply_text(f"📋 {res}")
    else:
        content = device_service.get_clipboard()
        await send_rich_reply(update, f"📋 **Current Clipboard:**\n```\n{content}\n```")

@restricted
async def cmd_tasks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.args:
        task_text = " ".join(context.args)
        await asyncio.to_thread(tasks_service.add_task, task_text)
        await send_rich_reply(update, f"✅ Added task: **{task_text}**")
    else:
        active = tasks_service.list_tasks(completed=False)
        if not active:
            await update.message.reply_text("📝 No pending tasks on your list. Add one with `/tasks Buy groceries`.")
            return
        lines = ["📝 **Pending Tasks:**"]
        for t in active:
            lines.append(f"• `[ID {t['id']}]` {t['title']}")
        lines.append("\nTip: Tell YoBot *'Mark task 2 as completed'* to complete it.")
        await send_rich_reply(update, "\n".join(lines))

@restricted
async def cmd_notes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.args:
        query = " ".join(context.args)
        results = notes_service.search_notes(query)
        if not results:
            await update.message.reply_text(f"🔍 No notes found matching '{query}'.")
            return
        lines = [f"🔍 **Notes matching '{query}':**"]
        for n in results:
            lines.append(f"• **{n['title']}**\n  {n['content']}\n")
        await send_rich_reply(update, "\n".join(lines))
    else:
        recent = notes_service.list_notes(limit=5)
        if not recent:
            await update.message.reply_text("🧠 Second Brain is empty. Ask YoBot: *'Remember my reading list for this month'*" )
            return
        lines = ["🧠 **Recent Notes:**"]
        for n in recent:
            lines.append(f"• **{n['title']}**\n  {n['content']}\n")
        await send_rich_reply(update, "\n".join(lines))

@restricted
async def cmd_expenses(update: Update, context: ContextTypes.DEFAULT_TYPE):
    summary = expenses_service.get_monthly_summary()
    recent = expenses_service.get_recent_expenses(limit=5)
    
    if summary["total_expenditure"] == 0 and not recent:
        await send_rich_reply(update, "💰 **Expense Ledger**\n\nNo expenses recorded yet.\n\n• **Current Total:** ₹0.00\n• **Recent Logs:** None\n\nTo log an expense, you can tell YoBot:\n• *Log expense ₹250 for lunch*\n• *Record an expense of ₹500 for groceries*")
        return

    lines = [
        f"💰 **Expense Ledger ({summary['month']})**",
        f"**Total Spent:** ₹{summary['total_expenditure']:,.2f}\n",
        "**By Category:**"
    ]
    for cat in summary["by_category"]:
        lines.append(f"• {cat['category']}: ₹{cat['total']:,.2f} ({cat['count']} entries)")

    if recent:
        lines.append("\n**Recent Transactions:**")
        for r in recent:
            lines.append(f"• ₹{r['amount']} — {r['category']} ({r['description']}) on {r['date']}")

    lines.append("\n📸 *Tip: Send a photo of any receipt to log it automatically!*")
    await send_rich_reply(update, "\n".join(lines))

@restricted
async def cmd_habits(update: Update, context: ContextTypes.DEFAULT_TYPE):
    habits = habits_service.list_habits()
    if not habits:
        await update.message.reply_text("🌱 No habits configured yet. Tell YoBot: *'Track habit: 30 mins reading'*.")
        return
    lines = ["🌱 **Daily Habit Tracker:**"]
    for h in habits:
        status_icon = "✅" if h["completed_today"] else "⏳"
        lines.append(f"• {status_icon} **{h['name']}** — Streak: 🔥 {h['streak']} days")
    await send_rich_reply(update, "\n".join(lines))

@restricted
async def cmd_weather(update: Update, context: ContextTypes.DEFAULT_TYPE):
    city = " ".join(context.args) if context.args else "Hyderabad"
    data = weather_service.get_weather(city)
    if "error" in data:
        await update.message.reply_text(f"❌ {data['error']}")
        return
    lines = [
        f"🌤️ **Weather in {data['city'].title()}**",
        f"• **Condition:** {data['condition']}",
        f"• **Temperature:** {data['temp_c']} (Feels like: {data['feels_like']})",
        f"• **Humidity:** {data['humidity']} | **Wind:** {data['wind']}\n",
        "**3-Day Forecast:**"
    ]
    for d in data.get("forecast", []):
        lines.append(f"• {d['date']}: {d['min_temp']}°C - {d['max_temp']}°C | Rain chance: {d['chance_of_rain']}")
    await send_rich_reply(update, "\n".join(lines))

@restricted
async def cmd_cricket(update: Update, context: ContextTypes.DEFAULT_TYPE):
    scores = cricket_service.get_live_cricket_scores()
    lines = ["🏏 **Live Cricket Scores:**"]
    for s in scores:
        if "match" in s:
            lines.append(f"• **{s['match']}**\n  Status: {s['status']}")
        else:
            lines.append(f"• {s.get('status')}")
    await send_rich_reply(update, "\n".join(lines))

@restricted
async def cmd_convert(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    if len(args) >= 3:
        try:
            amt = float(args[0])
            from_c = args[1]
            to_c = args[2]
            res = calc_service.convert_currency(amt, from_c, to_c)
            await send_rich_reply(update, f"💱 {res.get('formatted', res.get('error'))}")
            return
        except ValueError:
            pass
    await send_rich_reply(update, "Usage: `/convert 100 USD INR`")

@restricted
async def cmd_agenda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not config.is_admin(config.get_current_user_id()) and not await asyncio.to_thread(google_accounts.connected):
        await update.message.reply_text("Connect your own Google account with /connectgoogle first.")
        return
    events = calendar_service.get_calendar_events()
    await send_rich_reply(update, f"📅 {events}")

@restricted
async def cmd_emails(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not config.is_admin(config.get_current_user_id()) and not await asyncio.to_thread(google_accounts.connected):
        await update.message.reply_text("Connect your own Google account with /connectgoogle first.")
        return
    emails = gmail_service.list_emails(query="is:unread", max_results=5)
    if not emails:
        await send_rich_reply(update, "📧 No unread emails found.")
        return
    if isinstance(emails, list) and len(emails) > 0 and "status" in emails[0]:
        await send_rich_reply(update, f"📧 {emails[0]['status']}")
        return
    if isinstance(emails, list) and len(emails) > 0 and "error" in emails[0]:
        await send_rich_reply(update, f"⚠️ {emails[0]['error']}")
        return

    lines = [f"📧 **Recent Unread Emails ({len(emails)}):**\n"]
    for idx, e in enumerate(emails, 1):
        lines.append(f"**{idx}. {e.get('subject', 'No Subject')}**\nFrom: `{e.get('from', 'Unknown')}`\nID: `{e.get('id', '')}`\n")
    lines.append("_Tip: Say 'Read email [ID]' to view contents or 'Reply to email [ID]' to reply._")
    await send_rich_reply(update, "\n".join(lines))

@restricted
@admin_only
async def cmd_linkedin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    if not args:
        profile = await asyncio.to_thread(linkedin_service.get_linkedin_profile)
        await send_rich_reply(update, f"💼 **LinkedIn Status:**\n\n{profile}\n\n_To post an update: `/linkedin Excited to announce...`_")
        return
    text_to_post = " ".join(args)
    if text_to_post.lower() in ("publish", "cancel"):
        res = await asyncio.to_thread(linkedin_service.handle_post_reply, text_to_post.lower() + " linkedin")
    else:
        res = await asyncio.to_thread(linkedin_service.post_to_linkedin, text_to_post)
    await send_rich_reply(update, res)

def _active_reminders_text():
    active = reminders_service.list_active_reminders()
    if not active:
        return "⏰ No active reminders. Use /remind history to check past or paused deliveries.\n\nSet one by saying: *'Remind me every 20 mins to drink water'* or use:\n• `/remind 15 Call client` (one-time)\n• `/remind every 20 Drink water` (recurring)\n• `/remind stop water` (to stop)"
    else:
        lines = ["⏰ **Active Scheduled Reminders:**"]
        for r in active:
            rec_badge = f" *(Repeats every {r['repeat_interval_minutes']} mins)*" if r.get('is_recurring') else ""
            lines.append(f"• **[#{r['id']}] {r['message']}**\n  Next: {r['remind_at']}{rec_badge}")
        lines.append("\nUse /remind history to check past or paused deliveries.\n_Tip: Tell YoBot 'stop <reminder>' or use `/remind stop <name>` to cancel._")
        return "\n".join(lines)


@restricted
async def cmd_remind(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    if not args:
        content = await asyncio.to_thread(_active_reminders_text)
        await send_rich_reply(update, content)
        return

    sub = args[0].lower()
    if sub == "history":
        history = await asyncio.to_thread(reminders_service.describe_reminder_history)
        for start in range(0, len(history), 2000):
            await update.message.reply_text(history[start:start + 2000])
    elif sub in ["stop", "cancel"]:
        keyword = " ".join(args[1:]) if len(args) > 1 else ""
        res = await asyncio.to_thread(reminders_service.stop_recurring_reminders, keyword=keyword)
        await send_rich_reply(update, f"⏰ {res['status_message']}")
    elif sub in ["delete", "del", "remove"] and len(args) >= 2 and args[1].isdigit():
        rem_id = int(args[1])
        res = await asyncio.to_thread(reminders_service.delete_reminder, reminder_id=rem_id)
        await send_rich_reply(update, f"⏰ {res['status_message']}")
    elif sub == "every" and len(args) >= 3 and args[1].isdigit():
        mins = int(args[1])
        msg = " ".join(args[2:])
        res = await asyncio.to_thread(reminders_service.create_reminder, message=msg,
                                     repeat_interval_minutes=mins, is_recurring=True)
        await send_rich_reply(update, f"⏰ {res['status']}")
    elif len(args) >= 2 and args[0].isdigit():
        mins = int(args[0])
        msg = " ".join(args[1:])
        res = await asyncio.to_thread(reminders_service.create_reminder, message=msg, delay_minutes=mins)
        await send_rich_reply(update, f"⏰ {res['status']}")
    else:
        # Pass the full text to create_reminder natural language parser
        raw_text = " ".join(args)
        res = await asyncio.to_thread(reminders_service.create_reminder, message=raw_text)
        await send_rich_reply(update, f"⏰ {res['status']}")

@restricted
async def cmd_books(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    if not args:
        books = books_service.list_books()
        if not books:
            await send_rich_reply(update, "📚 No books currently tracked.\n\nAdd one using: `/books add <Title> by <Author>`\nOr simply tell YoBot: *'I started reading Atomic Habits'*.")
            return
        lines = ["📚 **Your Books & Reading Library:**"]
        for b in books:
            prog = f" (Page {b['current_page']}/{b['total_pages']})" if b['total_pages'] > 0 else (f" (Page {b['current_page']})" if b['current_page'] > 0 else "")
            lines.append(f"• **{b['title']}** by {b['author'] or 'Unknown'}\n  Status: {b['status']}{prog}")
        await send_rich_reply(update, "\n".join(lines))
        return

    sub = args[0].lower()
    if sub == "add":
        rest = " ".join(args[1:])
        if not rest:
            await send_rich_reply(update, "Usage: `/books add <Title> by <Author>`")
            return
        parts = rest.split(" by ")
        title = parts[0].strip()
        author = parts[1].strip() if len(parts) > 1 else ""
        res = await asyncio.to_thread(books_service.add_book, title=title, author=author)
        await send_rich_reply(update, f"📚 {res.get('status_message', 'Book added.')}")
    elif sub in ["progress", "page", "update"]:
        if len(args) < 3:
            await send_rich_reply(update, "Usage: `/books progress <Title> <page_number>`")
            return
        page_str = args[-1]
        title_str = " ".join(args[1:-1])
        try:
            page_num = int(page_str)
            res = await asyncio.to_thread(books_service.update_book_progress,
                                         title=title_str, current_page=page_num)
            await send_rich_reply(update, f"📚 {res.get('status_message', res.get('error', 'Progress updated.'))}")
        except ValueError:
            await send_rich_reply(update, "Invalid page number. Usage: `/books progress <Title> <page_number>`")
    elif sub == "completed":
        books = books_service.list_books(status="Completed")
        if not books:
            await send_rich_reply(update, "📚 No completed books yet.")
            return
        lines = ["🏆 **Completed Books:**"]
        for b in books:
            lines.append(f"• **{b['title']}** by {b['author'] or 'Unknown'}")
        await send_rich_reply(update, "\n".join(lines))
    else:
        query = " ".join(args)
        results = books_service.search_books(query)
        if not results:
            await send_rich_reply(update, f"📚 No books found matching '{query}'.")
            return
        lines = [f"📚 **Search results for '{query}':**"]
        for b in results:
            lines.append(f"• **{b['title']}** by {b['author'] or 'Unknown'} ({b['status']})")
        await send_rich_reply(update, "\n".join(lines))

@restricted
@admin_only
async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    result = await asyncio.to_thread(backup_service.backup_all_databases)
    if result.get("status") != "success":
        await send_rich_reply(update, "⚠️ The backup did not complete. Check `/sheets` for cloud storage status.")
        return
    status = await asyncio.to_thread(backup_service.get_vault_status)
    act = status.get("active_sqlite_records", {})
    storage = sheets_store.health_status()
    if storage.get("enabled"):
        storage_note = (
            "Your records are saved in Google Sheets for recovery after a restart."
            if storage.get("ready") and not storage.get("pending")
            else "Google Sheets has not confirmed the latest save. The local snapshot alone cannot survive every cloud restart."
        )
    else:
        storage_note = "This local snapshot requires persistent disk storage or an off-server backup for cloud recovery."
    text = (
        "🛡️ **Data Guardian Vault Status**\n\n"
        "A local snapshot was written successfully:\n"
        f"• **Food & Expenses:** {act.get('expenses', 0)} records\n"
        f"• **Books Library:** {act.get('books', 0)} books\n"
        f"• **Notes:** {act.get('notes', 0)} notes\n"
        f"• **Tasks:** {act.get('tasks', 0)} tasks\n"
        f"• **Reminders:** {act.get('reminders', 0)} records\n"
        f"• **Total Vault Records:** {status.get('vault_records', 0)}\n"
        f"• **Last Snapshot:** `{status.get('last_backup', 'Just now')[:19]}`\n\n"
        f"{storage_note}"
    )
    await send_rich_reply(update, text)

@restricted
async def cmd_sheets(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not config.is_admin(config.get_current_user_id()):
        if not await asyncio.to_thread(google_accounts.connected):
            await update.message.reply_text("Connect your own Google account with /connectgoogle first.")
            return
        await send_rich_reply(update, await asyncio.to_thread(personal_sheets.get_personal_sheets_link))
        return
    status = await asyncio.to_thread(sheets_service.get_sync_status)
    url = status.get("url")
    if not status.get("linked"):
        if status.get("status_code") == "insufficient_scope":
            msg = (
                "📊 **Google Sheets Live Sync Pending Authorization**\n\n"
                "Your Google OAuth token currently only has Calendar access and needs Sheets permission.\n\n"
                "👉 **To connect Google Sheets:**\n"
                "1. Run `python setup_google.py` in your terminal.\n"
                "2. Sign in and grant access in the browser.\n\n"
                "Once approved, all expenses, tasks, habits, books, and notes will sync live to your Google Sheet automatically!"
            )
        else:
            msg = (
                "📊 **Google Sheets Not Linked Yet**\n\n"
                "Run `python setup_google.py` to link your Google account."
            )
        await send_rich_reply(update, msg)
        return

    counts = status.get("counts", {})
    durable = status.get("durable", {})
    if durable.get("enabled"):
        if durable.get("pending"):
            storage_line = "⚠️ **Cloud storage:** A save is pending; the latest changes are not yet confirmed in Sheets."
        elif durable.get("ready"):
            storage_line = "✅ **Cloud storage:** Connected. Saved records are recovered from Sheets on restart."
        else:
            storage_line = "⚠️ **Cloud storage:** Recovery is not ready."
        storage_line += "\n\n"
    else:
        storage_line = "**Cloud storage:** Export only; startup recovery is not enabled.\n\n"
    last_sync = status.get("last_sync", "Never")
    if last_sync and len(last_sync) > 19:
        last_sync = last_sync[:19].replace("T", " ")

    text = (
        "📊 **Google Sheets Live Second Brain**\n\n"
        f"🔗 **Spreadsheet Link:** [Open in Google Sheets]({url})\n\n"
        f"{storage_line}"
        f"• **Expenses:** {counts.get('Expenses', counts.get('expenses', 0))} synced\n"
        f"• **Tasks:** {counts.get('Tasks', counts.get('tasks', 0))} synced\n"
        f"• **Habits:** {counts.get('Habits', counts.get('habits', 0))} synced\n"
        f"• **Books:** {counts.get('Books', counts.get('books', 0))} synced\n"
        f"• **Notes:** {counts.get('Notes', counts.get('notes', 0))} synced\n"
        f"• **Habit history:** {counts.get('habit_logs', counts.get('Habit History', 0))} synced\n"
        f"• **Reminders:** {counts.get('Reminders', counts.get('reminders', 0))} synced\n"
        f"• **Last Sync:** `{last_sync}`\n\n"
        "💡 *Tip: Use `/syncsheets` to force an immediate refresh.*"
    )
    await send_rich_reply(update, text)

@restricted
async def cmd_syncsheets(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not config.is_admin(config.get_current_user_id()):
        if not await asyncio.to_thread(google_accounts.connected):
            await update.message.reply_text("Connect your own Google account with /connectgoogle first.")
            return
        await send_rich_reply(update, await asyncio.to_thread(personal_sheets.sync_personal_sheets))
        return
    await send_rich_reply(update, "⏳ Saving your records to Google Sheets...")
    res = await asyncio.to_thread(sheets_service.sync_all_to_sheets)
    if res.get("status") == "success":
        counts = res.get("counts", {})
        url = res.get("url")
        text = (
            "✅ **Google Sheets Sync Complete!**\n\n"
            f"🔗 **Spreadsheet Link:** [Open in Google Sheets]({url})\n\n"
            f"• **Expenses:** {counts.get('Expenses', counts.get('expenses', 0))}\n"
            f"• **Tasks:** {counts.get('Tasks', counts.get('tasks', 0))}\n"
            f"• **Habits:** {counts.get('Habits', counts.get('habits', 0))}\n"
            f"• **Books:** {counts.get('Books', counts.get('books', 0))}\n"
            f"• **Notes:** {counts.get('Notes', counts.get('notes', 0))}\n"
            f"• **Habit history:** {counts.get('habit_logs', counts.get('Habit History', 0))}\n"
            f"• **Reminders:** {counts.get('Reminders', counts.get('reminders', 0))}"
        )
    else:
        text = f"⚠️ **Sync notice:** {res.get('message', 'Failed to sync')}"
    await send_rich_reply(update, text)

@restricted
@admin_only
async def cmd_repair(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not sheets_store.enabled():
        await update.message.reply_text("Durable Sheets storage is disabled in Render.")
        return
    result = await asyncio.to_thread(sheets_store.sync_now)
    await update.message.reply_text("Google Sheets matches the local owner records." if result.get("status") == "success" else sheets_store.recovery_advice())

async def recover_pending_save(context: ContextTypes.DEFAULT_TYPE):
    if not sheets_store.enabled():
        return
    state = context.job.data
    if not sheets_store.health_status()["pending"]:
        state.clear()
        return
    import time as clock
    now = clock.monotonic()
    if now < state.get("next", 0):
        return
    with config.user_context(config.ADMIN_USER_ID):
        result = await asyncio.to_thread(sheets_store.sync_now)
    if result.get("status") == "success":
        state.clear()
        await context.bot.send_message(chat_id=config.ADMIN_USER_ID, text="Google Sheets recovered. I verified the saved owner records.")
        return
    delay = min(900, 2 * state.get("delay", 15))
    advice = sheets_store.recovery_advice()
    state.update(delay=delay, next=now + delay)
    if state.get("notice") != advice:
        await context.bot.send_message(chat_id=config.ADMIN_USER_ID, text="Google Sheets still has a pending save. " + advice)
        state["notice"] = advice

async def scheduled_sheets_sync_job(context: ContextTypes.DEFAULT_TYPE):
    try:
        with config.user_context(config.ADMIN_USER_ID, "Revanth Sir"):
            await asyncio.to_thread(sheets_service.sync_all_to_sheets)
    except Exception as e:
        logger.debug(f"Periodic Google Sheets background sync notice: {e}")

@restricted
async def cmd_speak(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = " ".join(context.args) if context.args else "Hello, YoBot is at your service."
    audio_path = None
    try:
        audio_path = await voice_service.text_to_speech(text)
        with open(audio_path, "rb") as voice_file:
            await update.message.reply_voice(voice=voice_file)
    except Exception:
        await update.message.reply_text("Voice is unavailable right now. Here is the text:")
        for start in range(0, len(text), 4000):
            await update.message.reply_text(text[start:start + 4000])
    finally:
        if audio_path and os.path.exists(audio_path):
            os.remove(audio_path)

@restricted
async def cmd_briefing(update: Update, context: ContextTypes.DEFAULT_TYPE):
    city = " ".join(getattr(context, "args", []) or []).strip()
    await send_briefing_to_user(context, update.effective_user.id, city or None)

async def send_briefing_to_user(context: ContextTypes.DEFAULT_TYPE, user_id: int, city: str | None = None):
    with config.user_context(user_id, "Revanth Sir" if config.is_admin(user_id) else "User"):
        await _send_briefing(context, user_id, city)

async def _send_briefing(context, user_id, city=None):
    city = city or config.BRIEFING_CITY
    try:
        weather = await asyncio.to_thread(weather_service.get_weather, city)
    except Exception:
        logger.warning("Briefing weather lookup unavailable")
        weather = None
    valid = isinstance(weather, dict) and not weather.get("error")
    condition = weather.get("condition") if valid else None
    temp = weather.get("temp_c") if valid else None

    tasks = tasks_service.list_tasks(completed=False)
    task_str = f"You have {len(tasks)} pending tasks." if tasks else "No pending tasks."

    if (isinstance(condition, str) and condition.strip() and isinstance(temp, str)
            and re.fullmatch(r"-?\d{1,3}(?:\.\d+)?°C", temp.strip())):
        w_line = f"🌤️ {condition.strip()} at {temp.strip()} in {city}."
        briefing_prompt = f"Give a brief morning briefing to {config.get_current_user_name()}. Weather today: {w_line}. Tasks: {task_str}."
        response = await asyncio.to_thread(ai_agent.query_agent, briefing_prompt)
    else:
        # Report the missing data directly rather than ask the model to fill it in.
        response = f"Weather unavailable for {city}.\n\n{task_str}"

    try:
        html_msg = markdown_to_telegram_html(f"🌅 **Executive Morning Briefing**\n\n{response}")
        await context.bot.send_message(chat_id=user_id, text=html_msg, parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.error(f"Failed to send briefing: {e}")

async def check_reminders_job(context: ContextTypes.DEFAULT_TYPE):
    job = getattr(context, "job", None)
    if job and job.data.get("retry_at", 0) > clock.monotonic():
        return
    due = await asyncio.to_thread(reminders_service.get_due_reminders)
    for rem in due:
        rem_id = rem["id"]
        is_rec = rem.get("is_recurring", False)
        interval = rem.get("repeat_interval_minutes", 0)
        user_id = rem["user_id"]
        if not config.is_authorized(user_id):
            continue
        recipient_title = "REVANTH SIR" if config.is_admin(user_id) else "YOU"

        # Reserve room for the heading, timing and controls after Telegram parses HTML.
        encoded = rem["message"].encode("utf-16-le")
        body = rem["message"] if len(encoded) <= 7400 else encoded[:7400].decode("utf-16-le", errors="ignore") + "… (Full text: /remind history)"
        reminder_text = escape(body)
        try:
            from datetime import datetime
            due_at = datetime.fromisoformat(rem.get("remind_at", ""))
            if due_at.tzinfo is None:
                due_at = config.get_tz().localize(due_at)
            if (datetime.now(config.get_tz()) - due_at).total_seconds() > 90:
                label = "Delayed retry, scheduled for " if rem["delivery_state"] == reminders_service.RETRY_DUE else "Delayed reminder, originally due "
                reminder_text += "\n<i>" + label + escape(due_at.astimezone(config.get_tz()).strftime("%d %b, %I:%M %p")) + ".</i>"
        except (ValueError, TypeError):
            pass
        if is_rec and interval > 0:
            msg = (
                f"⏰ <b>RECURRING REMINDER FOR {recipient_title}</b>\n\n"
                f"• {reminder_text}\n\n"
                f"<i>Repeats every {interval} mins.\n"
                "To stop this reminder, send /remind stop followed by a keyword.</i>"
            )
        else:
            msg = f"⏰ <b>REMINDER FOR {recipient_title}</b>\n\n• {reminder_text}"

        try:
            if not await asyncio.to_thread(reminders_service.claim_delivery, rem):
                continue
            try:
                await context.bot.send_message(chat_id=user_id, text=msg, parse_mode=ParseMode.HTML)
            except RetryAfter as exc:
                delay = exc.retry_after
                if job:
                    seconds = delay.total_seconds() if isinstance(delay, timedelta) else delay
                    job.data["retry_at"] = clock.monotonic() + max(15, seconds)
                await asyncio.to_thread(reminders_service.finish_delivery, rem, retry_after=delay)
                return
            except (BadRequest, Forbidden):
                await asyncio.to_thread(reminders_service.finish_delivery, rem)
            else:
                await asyncio.to_thread(reminders_service.finish_delivery, rem, delivered=True)
        except Exception as exc:
            # An uncertain send or a failed receipt write must never cause a replay.
            logger.warning("Reminder #%s delivery could not be verified (%s)", rem_id, type(exc).__name__)


# Scheduled Jobs
async def scheduled_morning_briefing(context: ContextTypes.DEFAULT_TYPE):
    for uid in config.ALLOWED_USER_IDS:
        await send_briefing_to_user(context, uid)

async def scheduled_evening_habits(context: ContextTypes.DEFAULT_TYPE):
    for uid in config.ALLOWED_USER_IDS:
        with config.user_context(uid):
            habits = habits_service.list_habits()
        uncompleted = [h['name'] for h in habits if not h['completed_today']]
        if not habits:
            continue
        if uncompleted:
            msg = f"🌙 **Evening Habit Check-In**\n\nYou still have pending habits today:\n" + "\n".join([f"• {h}" for h in uncompleted]) + "\n\nReply 'I did [habit]' to log your streak!"
        else:
            msg = "🌙 **Evening Habit Check-In**\n\nOutstanding work! All your daily habits are marked completed! 🔥"
        try:
            html_msg = markdown_to_telegram_html(msg)
            await context.bot.send_message(chat_id=uid, text=html_msg, parse_mode=ParseMode.HTML)
        except Exception as e:
            logger.error(f"Failed to send evening habit check-in: {e}")

# Natural Language Text Handler
async def interpret_chat(update, context, text):
    # Slash commands and replies to explicit bot prompts already identify the workflow.
    original = getattr(update.message, "reply_to_message", None)
    if text.strip().startswith(("/", "\\")) or (
        original and original.from_user and original.from_user.id == context.bot.id
        and (original.text or "").startswith(("YoBot daily check-in", "Telegram message from "))
    ):
        return None
    localized = parse_localized_command(text)
    if localized is not None:
        if localized.kind == "reminder_list":
            return await asyncio.to_thread(_active_reminders_text)
        if localized.kind == "reminder_history":
            return await asyncio.to_thread(reminders_service.describe_reminder_history)
        # Only the allowlisted local routes get canonical commands. The authenticated
        # reminder path still claims the update ID to prevent duplicate side effects.
        return await asyncio.to_thread(ai_agent.route_chat, localized.canonical,
                                       getattr(update, "update_id", None))
    if text.strip().casefold().rstrip(".!") in {"daily check-in status", "weekly check-in summary", "stop daily check-in",
            "accept daily check-in", "connect me to revanth", "disconnect from revanth", "telegram outbox"}:
        return None
    if re.fullmatch(r"(?:hi|hello|hey)(?:[\s,!]+how (?:are )?you(?: doing)?)?[\s.!?]*",
                    text.strip(), re.I):
        return f"Hi, {config.get_current_user_name()}! What’s on your mind?"
    if config.is_admin(update.effective_user.id) and checkin_service.is_explicit_schedule(text):
        return None
    import telegram_relay
    if config.is_admin(update.effective_user.id) and re.fullmatch(
        r"(?:my |the )?reminder system (?:is not|isn't) working[.!?]*|(?:yobot |manager )status[.!?]*", text.strip(), re.I
    ):
        return await asyncio.to_thread(manager_status)
    followup = await telegram_relay.owner_followup(update, context, text)
    if followup is not None:
        return followup
    return await asyncio.to_thread(ai_agent.route_chat, text, getattr(update, "update_id", None))


@restricted
async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_msg = update.message.text
    if not user_msg:
        return

    await request_progress.acknowledge_text(update, context)
    import telegram_relay
    try:
        answer = await interpret_chat(update, context, user_msg)
        if answer:
            await send_rich_reply(update, answer)
            return
        if await checkin_service.handle(update, context):
            return
        if not checkin_service.is_workflow_request(user_msg) and await telegram_relay.handle(update, context):
            return
    except Exception:
        logger.warning("Telegram workflow failed; no automatic replay")
        await update.message.reply_text("I could not verify that action. Check daily check-in status or telegram outbox before retrying.")
        return

    # Instant normalization for backslash commands & aliases (e.g. \Expense, \expenses, \sheet)
    trimmed = user_msg.strip()
    if trimmed.startswith("\\") or trimmed.startswith("/"):
        parts = trimmed[1:].split()
        if parts:
            cmd = parts[0].lower()
            context.args = parts[1:]
            if cmd in ["expense", "expenses"]:
                await cmd_expenses(update, context)
                return
            elif cmd in ["sheet", "sheets"]:
                await cmd_sheets(update, context)
                return
            elif cmd in ["syncsheets", "syncsheet"]:
                await cmd_syncsheets(update, context)
                return
            elif cmd in ["task", "tasks"]:
                await cmd_tasks(update, context)
                return
            elif cmd in ["habit", "habits"]:
                await cmd_habits(update, context)
                return
            elif cmd in ["note", "notes"]:
                await cmd_notes(update, context)
                return
            elif cmd in ["book", "books"]:
                await cmd_books(update, context)
                return
            elif cmd in ["remind", "reminders", "reminder"]:
                await cmd_remind(update, context)
                return
            elif cmd in ["weather"]:
                await cmd_weather(update, context)
                return
            elif cmd in ["cricket"]:
                await cmd_cricket(update, context)
                return
            elif cmd in ["briefing"]:
                await cmd_briefing(update, context)
                return
            elif cmd in ["vault", "backup"]:
                await cmd_backup(update, context)
                return

    reply = await asyncio.to_thread(ai_agent.query_agent, user_msg, request_id=str(update.update_id))
    await send_rich_reply(update, reply)

def _voice_reply_chunks(text, limit=4000):
    while len(text) > limit:
        split = max(text.rfind(" ", 0, limit + 1), text.rfind("\n", 0, limit + 1))
        if split <= 0:
            split = limit
        yield text[:split]
        text = text[split:].lstrip()
    if text:
        yield text


# Voice Note Handler (Transcribe -> Reason -> Speak back)
@restricted
async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        voice = update.message.voice or update.message.audio
        if (getattr(voice, "file_size", 0) or 0) > speech_input.MAX_INPUT_BYTES:
            await update.message.reply_text("Please send a shorter voice note or type your message.")
            return
        await request_progress.acknowledge_voice(update, context)
        file = await context.bot.get_file(voice.file_id)
        bio = io.BytesIO()
        await file.download_to_memory(bio)
        audio_data = bio.getvalue()
        if len(audio_data) > speech_input.MAX_INPUT_BYTES:
            await update.message.reply_text("I couldn’t read this recording. Send a shorter voice note or type your message.")
            return
    except Exception as exc:
        logger.warning("Voice download failed (%s)", type(exc).__name__)
        await update.message.reply_text("I couldn’t download that recording. Resend it or send the message as text.")
        return

    try:
        try:
            transcript = await asyncio.to_thread(ai_agent.transcribe_audio, audio_data)
        except speech_input.SpeechUnavailable:
            import telegram_relay
            transcript = await asyncio.to_thread(speech_input.local_transcript, audio_data)
            original = getattr(update.message, "reply_to_message", None)
            if (not original and config.is_admin(update.effective_user.id)
                    and telegram_relay.is_reply_question(transcript)):
                answer = await telegram_relay.owner_followup(update, context, transcript)
                await update.message.reply_text(answer)
            else:
                instruction = ("Reply to the original prompt with the words you want to submit."
                               if original else "Send the words as text, with any corrections, to continue.")
                await update.message.reply_text(f"I heard “{transcript[:3500]}”.\n{instruction}")
            return
        reply_text = await interpret_chat(update, context, transcript)
        if reply_text is None:
            if await checkin_service.handle(update, context, transcript):
                return
            import telegram_relay
            if not checkin_service.is_workflow_request(transcript) and await telegram_relay.handle(update, context, transcript):
                return
            reply_text = await asyncio.to_thread(ai_agent.query_agent, transcript, request_id=str(update.update_id))
        warning = sheets_store.warning_text()
        if warning and warning not in reply_text:
            reply_text = f"{reply_text}\n\n{warning}"

        # Keep long text and links readable even when the audio upload/TTS fails.
        send_text = len(reply_text) > 200 or bool(warning)
        if send_text:
            for chunk in _voice_reply_chunks(reply_text):
                await update.message.reply_text(chunk)

        reply_audio = None
        try:
            reply_audio = await voice_service.text_to_speech(reply_text)
            with open(reply_audio, "rb") as v_out:
                caption = "🗣️ Voice reply" if send_text else f"🗣️ {reply_text}"
                await update.message.reply_voice(voice=v_out, caption=caption)
        except Exception:
            if not send_text:
                await update.message.reply_text("Voice is unavailable right now. Here is my reply:")
                await update.message.reply_text(reply_text)
        finally:
            if reply_audio and os.path.exists(reply_audio):
                os.remove(reply_audio)
    except speech_input.SpeechUnavailable as exc:
        await update.message.reply_text(str(exc) or "I couldn’t transcribe that recording. Please send text.")
    except Exception as exc:
        logger.warning("Voice workflow failed (%s)", type(exc).__name__)
        await update.message.reply_text("I couldn’t verify the result of that voice request. Check its status before retrying.")

# Photo Handler (Receipt parsing / Visual queries)
@restricted
async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    
    photo = update.message.photo[-1]
    file = await context.bot.get_file(photo.file_id)
    
    bio = io.BytesIO()
    await file.download_to_memory(bio)
    photo_bytes = bio.getvalue()

    caption = update.message.caption or ""
    if "receipt" in caption.lower() or "bill" in caption.lower() or "expense" in caption.lower():
        res = await asyncio.to_thread(ai_agent.parse_receipt_image, photo_bytes, update.update_id)
        await send_rich_reply(update, res.get("message", "Processed receipt."))
    else:
        query = caption if caption else "Analyze this image and describe what it contains."
        res = await asyncio.to_thread(ai_agent.analyze_image, photo_bytes, query)
        await send_rich_reply(update, res)

def main():
    if not config.TELEGRAM_BOT_TOKEN:
        print("ERROR: TELEGRAM_BOT_TOKEN not configured in .env file.")
        return

    if sheets_store.enabled():
        try:
            restore_res = sheets_store.restore_on_startup()
        except Exception:
            raise RuntimeError("Google Sheets recovery failed; bot polling was not started.") from None
        logger.info("Google Sheets startup recovery completed.")
    else:
        # Legacy local-vault mode remains available when remote recovery is disabled.
        try:
            restore_res = backup_service.restore_all_databases()
            logger.info(f"Data Guardian auto-restore completed: {restore_res}")
        except Exception as e:
            logger.warning(f"Data Guardian restore warning: {e}")

    # Free-host redeploys can reload a snapshot with already delivered alerts.
    # Never send that historical backlog as if the user just requested it.
    cleanup = reminders_service.reconcile_overdue_at_startup()
    logger.info("Startup reminder reconciliation: %s", cleanup)
    if sheets_store.enabled():
        storage = sheets_store.health_status()
        if not storage.get("ready") or storage.get("pending"):
            raise RuntimeError("Google Sheets startup save is incomplete; bot polling was not started.")

    port = int(os.environ.get("PORT", 8080))
    start_health_server(port)

    app = ApplicationBuilder().token(config.TELEGRAM_BOT_TOKEN).build()

    # Commands
    app.add_handler(CommandHandler("myid", cmd_myid))
    app.add_handler(CommandHandler("models", cmd_models))
    app.add_handler(CommandHandler("manager", cmd_manager))
    app.add_handler(CommandHandler("forgetchat", cmd_forgetchat))
    app.add_handler(CommandHandler(["connectgoogle", "confirmgoogle", "disconnectgoogle", "googlestatus"], cmd_google))
    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler(["device", "pc"], cmd_device))
    app.add_handler(CommandHandler("screenshot", cmd_screenshot))
    app.add_handler(CommandHandler("lock", cmd_lock))
    app.add_handler(CommandHandler("volume", cmd_volume))
    app.add_handler(CommandHandler("clipboard", cmd_clipboard))
    app.add_handler(CommandHandler("tasks", cmd_tasks))
    app.add_handler(CommandHandler("notes", cmd_notes))
    app.add_handler(CommandHandler("books", cmd_books))
    app.add_handler(CommandHandler(["expenses", "expences", "expense"], cmd_expenses))
    app.add_handler(CommandHandler(["sheets", "sheet"], cmd_sheets))
    app.add_handler(CommandHandler("syncsheets", cmd_syncsheets))
    app.add_handler(CommandHandler("repair", cmd_repair))
    app.add_handler(CommandHandler(["backup", "vault"], cmd_backup))
    app.add_handler(CommandHandler("habits", cmd_habits))
    app.add_handler(CommandHandler("weather", cmd_weather))
    app.add_handler(CommandHandler("cricket", cmd_cricket))
    app.add_handler(CommandHandler("convert", cmd_convert))
    app.add_handler(CommandHandler("agenda", cmd_agenda))
    app.add_handler(CommandHandler(["emails", "email"], cmd_emails))
    app.add_handler(CommandHandler("linkedin", cmd_linkedin))
    app.add_handler(CommandHandler("remind", cmd_remind))
    app.add_handler(CommandHandler("speak", cmd_speak))
    app.add_handler(CommandHandler("briefing", cmd_briefing))

    # Messages
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, handle_voice))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))

    # Scheduled Jobs
    job_queue = app.job_queue
    if job_queue:
        tz = config.get_tz()
        job_queue.run_daily(scheduled_morning_briefing, time(hour=8, minute=0, tzinfo=tz))
        job_queue.run_daily(scheduled_evening_habits, time(hour=21, minute=0, tzinfo=tz))
        job_queue.run_repeating(check_reminders_job, interval=15, first=5, data={})
        job_queue.run_repeating(run_checkin_tick, interval=60, first=30)
        job_queue.run_repeating(notify_model_issues, interval=60, first=15)
        job_queue.run_repeating(scheduled_sheets_sync_job, interval=1800, first=60)
        job_queue.run_repeating(recover_pending_save, interval=30, first=30, data={})
        logger.info("Daily proactive scheduled jobs & dynamic reminder engine registered.")

    print("==================================================")
    print("  YoBot Executive Assistant is active & polling!  ")
    print("==================================================")
    
    if os.getenv("RENDER_EXTERNAL_URL"):
        import telegram_webhook
        asyncio.run(telegram_webhook.serve(app, os.environ["RENDER_EXTERNAL_URL"], config.TELEGRAM_BOT_TOKEN))
    else:
        app.run_polling()

if __name__ == "__main__":
    main()
