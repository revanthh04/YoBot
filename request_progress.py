"""Best-effort Telegram feedback independent of model execution."""
import asyncio


async def _notify(send):
    try:
        await asyncio.wait_for(send(), timeout=1.5)
    except Exception:
        # An unavailable feedback channel must not block or replay the request.
        # asyncio.CancelledError is not caught: shutdown/cancellation still applies.
        pass


async def acknowledge_text(update, context):
    await _notify(lambda: context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing"))


async def acknowledge_voice(update, context):
    await _notify(lambda: update.message.reply_text("I got your voice note. I’m transcribing it now."))
