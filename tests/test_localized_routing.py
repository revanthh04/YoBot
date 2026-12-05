"""Check the path from authorized Telegram updates to bounded local commands."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from test_regressions import IsolatedTest, SERVICES, ai_agent, bot, config


class LocalizedRoutingTests(IsolatedTest):
    def test_kannada_subject_is_preserved_by_the_offline_reminder_parser(self):
        with patch.object(ai_agent, "interpret_message", side_effect=AssertionError("model called")):
            answer = ai_agent.route_chat("remind me to ನೀರು ಕುಡಿ in 2 minutes", 740)
        self.assertIn("reminder set", answer.casefold())
        self.assertEqual([row["message"] for row in SERVICES["reminders"].list_active_reminders()],
                         ["ನೀರು ಕುಡಿ"])

    def text_update(self, text, update_id=741):
        uid = config.ADMIN_USER_ID
        return SimpleNamespace(update_id=update_id, effective_user=SimpleNamespace(id=uid, first_name="Owner"),
            effective_chat=SimpleNamespace(id=uid, type="private"),
            message=SimpleNamespace(text=text, reply_to_message=None, reply_text=AsyncMock()))

    def test_kannada_date_and_list_handle_english_replies_without_model(self):
        for text, snippet in (("Ivattu date enu?", "Asia/Kolkata"),
                              ("Nanna reminders torisu", "No active reminders")):
            update = self.text_update(text)
            context = SimpleNamespace(bot=SimpleNamespace(send_chat_action=AsyncMock()))
            with patch.object(ai_agent, "interpret_message", side_effect=AssertionError("model called")), \
                    patch.object(bot, "send_rich_reply", AsyncMock()) as reply:
                asyncio.run(bot.handle_text(update, context))
            self.assertIn(snippet, reply.await_args.args[1])

    def test_kannada_relative_request_replay_creates_one_reminder(self):
        update = self.text_update("ನನಗೆ ೫ ನಿಮಿಷದ ನಂತರ ನೀರು ಕುಡಿಯಲು ನೆನಪಿಸು", 742)
        context = SimpleNamespace(bot=SimpleNamespace(send_chat_action=AsyncMock()))
        with patch.object(ai_agent, "interpret_message", side_effect=AssertionError("model called")), \
                patch.object(bot, "send_rich_reply", AsyncMock()) as reply:
            asyncio.run(bot.handle_text(update, context))
            asyncio.run(bot.handle_text(update, context))
        answers = [entry.args[1] for entry in reply.await_args_list]
        self.assertEqual(len(answers), 2)
        self.assertEqual(answers[0], answers[1])
        self.assertEqual([row["message"] for row in SERVICES["reminders"].list_active_reminders()],
                         ["ನೀರು ಕುಡಿಯಲು"])
