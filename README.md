# YoBot — Autonomous AI Executive Assistant & Second Brain 🤖

[![Telegram Bot](https://img.shields.io/badge/Telegram-@Revu04__bot-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white)](https://telegram.me/Revu04_bot)
[![Python Version](https://img.shields.io/badge/Python-3.13-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![Google Gemini](https://img.shields.io/badge/AI-Google%20Gemini-8E75C2?style=for-the-badge&logo=google&logoColor=white)](https://ai.google.dev/)
[![OpenAI](https://img.shields.io/badge/AI-OpenAI%20GPT--4o--mini-412991?style=for-the-badge&logo=openai&logoColor=white)](https://openai.com/)
[![Render](https://img.shields.io/badge/Deployed%20on-Render-46E3B7?style=for-the-badge&logo=render&logoColor=white)](https://jarvis-bot-rhuk.onrender.com/)

YoBot is a Python Telegram assistant for tasks, expenses, reading, reminders and daily check-ins. It can use Google Gemini, OpenAI and xAI Grok for model-assisted requests.

👉 **Live Telegram Bot:** [https://telegram.me/Revu04_bot](https://telegram.me/Revu04_bot) *(or search `@Revu04_bot` on Telegram)*  
🌐 **Web Client Alternative:** [https://web.telegram.org/k/#@Revu04_bot](https://web.telegram.org/k/#@Revu04_bot)

---

## 🌟 Key Features

- **AI provider fallback** tries another configured provider when a model fails. A request-scoped manager delegates tool calls to the services available to that Telegram user.
- **⏰ Smart Recurring Reminders:** Natural-language interval detection (`"every 20 mins"`, `"every hour"`, `"daily"`) with 12-hour AM/PM smart resolution and automated background rescheduling.
- **💰 Expense & Financial Ledger:** Tracks spendings, calculates monthly totals, groups by category, and normalizes natural-language dates.
- **📚 Book Reading Tracker:** Logs current reading progress, pages read, completion status, and personal reading notes.
- **🛡️ Data Guardian Master Vault:** Atomic JSON snapshots of SQLite data, including habit completion history. Cloud durability requires persistent storage for both the databases and the vault.
- **📊 Google Sheets Live Cloud Sync:** Instant SQLite transactions coupled with non-blocking background synchronization to a live Google Spreadsheet dashboard accessible directly from your phone.
- **🎙️ Voice & Multimodal:** Supports voice message transcription, receipt image recognition, and Edge-TTS voice replies.
- **🔒 Multi-Tenant Privacy Isolation:** Thread-safe user session isolation via Python `contextvars`, allowing seamless sharing with friends while keeping personal records private.
- **Cloud availability:** Incoming Telegram webhooks can wake the free Render service. Scheduled jobs run while the process is awake. See [the operating limits and roadmap](ROADMAP.md).

---

## 🛠️ Tech Stack

- **Language:** Python 3.13 (Asyncio)
- **Bot Framework:** `python-telegram-bot` (v20+ with JobQueue)
- **AI Models:** Google Gemini, OpenAI and xAI Grok with capability-specific model selection
- **Database:** SQLite3 (partitioned per user) with JSON vault backup
- **Audio & TTS:** Microsoft Edge Neural TTS (`edge-tts`)
- **Hosting:** Render web service with Telegram webhooks and scheduled delivery checks

---

## 💬 How to Use YoBot on Telegram

Simply open [@Revu04_bot](https://t.me/Revu04_bot) on Telegram and start chatting naturally:

| Capability | Example Telegram Prompt |
| :--- | :--- |
| **Recurring Reminder** | *"Remind me every 20 mins to drink water"* |
| **Specific Reminder** | *"Remind me at 7:45 PM to review budget"* |
| **Stop Reminders** | *"/remind stop water"* or *"stop water reminder"* |
| **Log Expense** | *"Spent 150 on filter coffee and snacks today"* |
| **Expense Summary** | *"How much did I spend this month?"* |
| **Google Sheets Dashboard** | *"/sheets"* or *"Give me the link to my Google Sheet"* |
| **Reading Progress** | *"I read up to page 88 in The Pragmatic Programmer"* |
| **Habits & Tasks** | *"Add habit Morning Meditation"* or *"Add task Call accountant"* |
| **Live Info** | *"What is the weather in Hyderabad today?"* |

---

## 🚀 Local Installation & Setup

1. **Clone the repository:**
   ```bash
   git clone https://github.com/revanthh04/YoBot.git
   cd YoBot
   ```

2. **Create and activate a virtual environment:**
   ```bash
   python -m venv venv
   # Windows:
   .\venv\Scripts\activate
   # Linux/macOS:
   source venv/bin/activate
   ```

3. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure environment variables:**
   Create a `.env` file in the root directory:
   ```env
   TELEGRAM_BOT_TOKEN="your_telegram_bot_token"
   GEMINI_API_KEY="your_gemini_api_key"
   OPENAI_API_KEY="your_openai_api_key"
   XAI_API_KEY="your_xai_api_key"
   ALLOWED_USER_IDS="your_telegram_user_id"
   TIMEZONE="Asia/Kolkata"
   PORT=8080
   ```

5. **Run the diagnostic verification suite:**
   ```bash
   python test_suite.py
   ```

6. **Start YoBot:**
   ```bash
   python bot.py
   ```

---

## AI providers and operations

Set the keys for the providers you use in the YoBot service’s Render Environment settings. The bot reads `GEMINI_API_KEY`, `OPENAI_API_KEY` and `XAI_API_KEY`. Each configured fallback receives the input needed for the request, which can include recent conversation, images, audio or tool results. Provider account limits and charges apply independently.

In your private owner chat, send `/models` to see key presence and observed errors. Send `/models test` to send a short synthetic text request to each configured provider. YoBot also sends private notices when it detects provider problems. To replace a rejected key, create or select a key in the relevant provider dashboard, update the matching Render environment variable, then run the test after deployment. [Google AI Studio](https://aistudio.google.com/apikey) · [OpenAI API keys](https://platform.openai.com/api-keys) · [xAI Console](https://console.x.ai/)

To add another model from a supported provider, set a comma-separated `GEMINI_MODELS`, `OPENAI_MODELS` or `XAI_MODELS` list. Capability-specific lists take precedence, for example `OPENAI_AUDIO_MODELS` or `XAI_TOOLS_MODELS`. Audio transcription uses its own model defaults. The router tries one model from each available provider before additional models and respects cooldowns for authentication and quota failures.

The action manager selects specialist functions from the current user’s permitted services. It keeps a per-request record of tool results and limits execution to ten steps. A failed provider can be replaced during lookups. After a write starts, the manager reports available receipts and stops if the outcome becomes uncertain. Use `/manager` for owner storage and scheduler diagnostics. On free Render, scheduled jobs can run late or be missed while the instance sleeps. Google Sheets restores owner records and shared check-ins. Guest-local data requires a persistent storage configuration to survive a replacement.

## 🧪 Testing & Verification

Run the offline regression suite with the project dependencies installed. It uses temporary databases and substitutes for external services.

```bash
python test_suite.py
```

The separate `--live` diagnostics can contact external accounts and write records.

---

## 👤 Author & Links

- **Developer:** Revanth Acharya
- **GitHub:** [@revanthh04](https://github.com/revanthh04)
- **Live Bot:** [@Revu04_bot](https://t.me/Revu04_bot)


## Regression testing and storage

Run `python test_suite.py` or `python -m unittest discover -s tests -v` for the offline regression suite. It copies source files into a temporary workspace, uses synthetic records, and mocks external services. It does not run the Telegram bot or read local credentials.

The original diagnostics are available only through `python test_suite.py --live`. They modify databases and the clipboard, call paid AI services, and can create or overwrite Google Sheets. They are not the default verification path.

Access is closed by default (`OPEN_ACCESS=false`). Personal commands and AI replies require a private Telegram chat. Approved users can link their own Google account where multi-user OAuth is configured. Workstation controls, LinkedIn and the owner recovery workbook require owner access. A guest's identity comes from the Telegram update. Use `/forgetchat` to review and confirm deletion of your own recent AI dialogue and cached replies.

`YOBOT_DATA_DIR` optionally selects the directory containing all six SQLite files, `data_vault_backup.json`, and `sheets_config.json`. If omitted, the project directory is used as before. Before switching directories, stop the bot and copy the existing databases and vault into the new directory, then restart one bot instance. Do not point it at an empty directory expecting an automatic migration.

The checked-in Render blueprint still uses the free plan. Render documents that local files are lost on restarts, redeploys, and spin-downs, and that persistent disks require a paid service: [free service limitations](https://render.com/docs/free#local-files-lost-on-redeploy), [persistent disk setup](https://render.com/docs/disks). After provisioning a persistent mount such as `/var/data`, set `YOBOT_DATA_DIR` to that mount and migrate the existing data before starting the bot. A local vault alone is not an off-server backup.

See [BUGFIX_REPORT.md](BUGFIX_REPORT.md) for verified fixes and remaining work.

### Check a reminder delivery

Send `/remind history` in your private chat to see recent delivery outcomes. A timeout can mean Telegram received a reminder even though YoBot missed its acknowledgement. YoBot pauses that reminder so it cannot send the same occurrence again automatically. Check your chat before scheduling a replacement. See [reminder recovery](REMINDER_RELIABILITY.md) for rate limits, recurring schedules and restart behavior.

## Durable Sheets recovery

When Sheets recovery is enabled, the owner workbook holds seven hidden recovery tables and a separate assistant-state tab. On startup YoBot validates the owner snapshot before accepting traffic. Visible dashboards are exports. See [storage history](SHEETS_STORAGE_STATUS.md) and [the release checklist](ROADMAP.md#release-and-recovery) before a deployment. Bootstrap applies to a new installation and must not be repeated against a working store.

### Free voice replies

Short voice recordings are decoded as 16 kHz WAV before transcription. If
cloud transcription is unavailable, YoBot can recognize clips of up to 45 seconds on the
host using a checksum-verified, quantized multilingual Whisper tiny model.
The first fallback downloads about 31 MiB of model weights. Audio stays in
memory during the local pass. An exact reply-status question can be answered
immediately. For other locally recognized speech, YoBot shows the words so
the sender can correct them before submitting a message or an action.

YoBot uses `edge-tts` (Microsoft Edge online speech). No voice API key,
subscription, or payment method is required. This community integration is not
an official Azure API and availability is not guaranteed. There is no paid TTS
fallback. Send `/speak Hello YoBot` to hear it, or send a voice note for a spoken
reply. If speech generation fails, times out, or the reply is too long, YoBot
returns the text instead.

The default is the friendly Indian English female voice `en-IN-NeerjaExpressiveNeural`.
Replies containing Kannada script use the native female voice `kn-IN-SapnaNeural`.
Mixed English/Kannada replies stay in that single voice to avoid speaker changes.
Romanized Kannada is not automatically detected; use Kannada script for native pronunciation.
Punctuation and sentence breaks are preserved for natural pauses.

Set these optional Render environment variables to change voices without editing code
(Render must apply the settings/restart the service):

| Variable | Default | Purpose |
| --- | --- | --- |
| `TTS_VOICE` | `en-IN-NeerjaExpressiveNeural` | English voice; `en-IN-NeerjaNeural` is an alternative |
| `TTS_KANNADA_VOICE` | `kn-IN-SapnaNeural` | Voice for replies containing Kannada script |
| `TTS_PITCH` | `+0Hz` | Natural pitch, without an artificial high-pitched shift |
| `TTS_RATE` | `-5%` | Slightly relaxed conversational speed |

Existing environment overrides take precedence over these defaults.
Speech is limited to 3,000 characters per reply. Output remains MP3 for Telegram.

Branding is now **YoBot**, including the GitHub repository and Render service.
The existing Render hostname is retained for Telegram webhooks and Google OAuth
callbacks. `JARVIS_DATA_DIR` and `JARVIS_PERSISTENT_DISK` remain accepted as legacy
aliases; new installations should use `YOBOT_DATA_DIR` and `YOBOT_PERSISTENT_DISK`.

### Reliability update (prepared November 30, 2026)

Recent dialogue (20 messages), pending email/LinkedIn drafts, reminder follow-ups,
Telegram outbox records, and daily check-in state now survive process restarts.
The owner uses a separate hidden `_assistant_state` tab when
`SHEETS_DURABLE_STORAGE=true`; guest conversation state stays in
`YOBOT_DATA_DIR/assistant_state.db` and requires persistent disk storage to survive
host replacement. Guest conversations are never copied to the owner's workbook.
The paired check-in stores its replies in the owner's workbook.
Do not run multiple bot instances. Conflicting state writes fail closed.

The new state worksheet is created on the first authorized state write. Existing
recovery tabs are unchanged. Cloud errors do not silently switch to local-only
success. Do not manually edit the state tab or its revision markers. The store
uses the existing Sheets connection and requires no new credentials.

Ask for Aishwarya's daily check-in with both times (for example 8:30 AM and 10:30 PM).
The morning prompt requests today's plan; the evening prompt requests results,
a short daily summary, and tomorrow's plan. The proposal sends no invitation.
Aishwarya must be an allowed user and connect to Revanth in her private chat.
An existing connection activates a saved schedule. Each prompt says her reply
will be shared with Revanth. YoBot forwards text or a voice transcript only
when she replies to a recognized prompt. Either participant can send
`stop daily check-in`, `daily check-in status`, or `weekly check-in summary`.
The summary counts recorded plans and evening reports over seven local dates.
An absent report gives no evidence about whether the work was completed.

The [scheduler check](.github/workflows/checkin-schedule.yml) starts shortly
before the default 08:30 and 22:30 India-time slots. It requests the service’s
public health endpoint and waits for the scheduler to complete a check in the
due window. The public timestamp contains no recipient, reply, or delivery
data. Use private check-in status for Telegram delivery receipts. GitHub can
delay scheduled runs. A run that misses the window fails and records the gap.
If you change the two check-in times, update the workflow schedule as well.

In the owner’s private chat, “Did Aishwarya reply?” checks today’s saved
check-ins and the latest incoming Telegram relay message. To ask a one-time
question, use “Ask Aishwarya: How was your day?” YoBot also understands a
request to ask what she did from morning to evening. If you say “ask her,”
YoBot asks you to name the recipient before sending. These text requests work
when the conversation model is unavailable.

Prompts have a 30-minute catch-up window. The active workflow keeps up to
60 prompt records. Replacing a stopped schedule for the same pair retains
these records and closes its old prompts to new replies. A delivery
marked uncertain needs review before sending a new message.

Telegram messages have a durable outbox with delivery states. Send
`telegram outbox` to review recent entries. A timeout or crash after claiming a
message is treated as uncertain and is not automatically retried, because
Telegram does not supply an idempotency key for message sends. Check the recipient
chat before sending it again. Successful sends retain their Telegram message ID.
A disconnect pauses delivery. Previously queued legacy messages migrate when the
recipient reconnects. Runtime records and backups are excluded from future source
commits; historical Git objects must be addressed separately.

The AI no longer replays a failed request against another model after possible
tool execution. Telegram update IDs also prevent immediate duplicate processing
(the latest 100 requests per user are retained). This does not guarantee exactly-once
execution for all external APIs or repeated requests with new update IDs.

Validation: `python -m unittest discover -s tests -p test_assistant_reliability.py -v`
runs dependency-free behaviour checks. Run the complete existing `python test_suite.py`
after installing requirements before deployment. Never use `--live` for offline QA.

Deployment prerequisite: set `GOOGLE_SPREADSHEET_ID` in Render to the existing recovery workbook before deploying this cleanup. Runtime `sheets_config.json` is no longer distributed with the source. See [the release notes](ROADMAP.md) for test coverage and recovery checks.

### Briefing location

Set `BRIEFING_CITY` (default: Bengaluru) for scheduled briefings. Use `/briefing Mysuru` to override the city for just that request. This does not change anyone's saved profile or timezone.
