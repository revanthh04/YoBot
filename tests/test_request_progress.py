"""Offline tests for progress feedback. No Telegram or model clients."""
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from request_progress import acknowledge_text, acknowledge_voice


class RequestProgressTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.update = SimpleNamespace(
            effective_chat=SimpleNamespace(id=17),
            message=SimpleNamespace(reply_text=AsyncMock()),
        )
        self.context = SimpleNamespace(bot=SimpleNamespace(send_chat_action=AsyncMock()))

    async def test_text_types_without_sending_extra_message(self):
        await acknowledge_text(self.update, self.context)
        self.context.bot.send_chat_action.assert_awaited_once_with(chat_id=17, action="typing")
        self.update.message.reply_text.assert_not_awaited()

    async def test_voice_sends_a_plain_acknowledgment(self):
        await acknowledge_voice(self.update, self.context)
        self.update.message.reply_text.assert_awaited_once_with(
            "I got your voice note. I’m transcribing it now."
        )

    async def test_feedback_errors_do_not_abort_work(self):
        self.context.bot.send_chat_action.side_effect = RuntimeError("transport failed")
        self.update.message.reply_text.side_effect = RuntimeError("transport failed")
        await acknowledge_text(self.update, self.context)
        await acknowledge_voice(self.update, self.context)
