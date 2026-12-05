import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from test_regressions import IsolatedTest, OTHER, ai_agent, bot, config
import assistant_state


class ManagerChatTests(IsolatedTest):
    def test_interpreter_tries_openai_after_gemini_rejects_and_saves_only_final_answer(self):
        import provider_router
        client = Mock()
        choice = SimpleNamespace(finish_reason="stop", message=SimpleNamespace(
            content=json.dumps({"route": "answer", "reply": "Earth orbits the Sun."})))
        client.chat.completions.create.return_value = SimpleNamespace(choices=[choice])
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key", "XAI_API_KEY": ""}), patch.object(
                provider_router, "_client", return_value=client), patch.object(ai_agent.genai_client.models,
                "generate_content", side_effect=RuntimeError("unavailable")):
            answer = ai_agent.route_chat("Why do we have a year?", 321)
        self.assertEqual(answer, "Earth orbits the Sun.")
        rows = assistant_state.get(config.ADMIN_USER_ID, "conversation")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1]["text"], answer)
        client.chat.completions.create.assert_called_once()

    def test_model_status_is_owner_private_and_probe_is_explicit(self):
        import provider_router
        ctx = SimpleNamespace(args=[], bot=SimpleNamespace())
        update = SimpleNamespace(effective_user=SimpleNamespace(id=OTHER, first_name="Guest"),
            effective_chat=SimpleNamespace(id=OTHER, type="private"),
            message=SimpleNamespace(reply_text=AsyncMock()))
        with patch.object(provider_router, "status_text", return_value="Provider status") as status, patch.object(
                provider_router, "probe", return_value="Probe result") as probe:
            asyncio.run(bot.cmd_models(update, ctx))
            status.assert_not_called()
            probe.assert_not_called()
            update.effective_user.id = update.effective_chat.id = config.ADMIN_USER_ID
            asyncio.run(bot.cmd_models(update, ctx))
            status.assert_called_once()
            probe.assert_not_called()
            ctx.args = ["test"]
            asyncio.run(bot.cmd_models(update, ctx))
            probe.assert_called_once()
            self.assertIn("Probe result", update.message.reply_text.await_args.args[0])

    def test_failure_alert_goes_to_owner_once_across_a_restart(self):
        import provider_router
        sink = AsyncMock()
        for _ in range(2):
            ctx = SimpleNamespace(bot_data={}, bot=SimpleNamespace(send_message=sink))
            with patch.object(provider_router, "take_alert", return_value="OpenAI key rejected."):
                asyncio.run(bot.notify_model_issues(ctx))
        sink.assert_awaited_once()
        self.assertEqual(sink.await_args.kwargs["chat_id"], config.ADMIN_USER_ID)

    def test_owner_clock_reminder_works_when_all_models_are_offline(self):
        from test_regressions import SERVICES
        self.freeze_reminders(17, 40)
        with patch.object(ai_agent, "interpret_message", side_effect=AssertionError("unexpected model")):
            for _ in range(2):
                result = ai_agent.route_chat("remind me to drink water at 5: 45 pm", 400)
                self.assertIn("05:45 PM", result)
        self.assertEqual(len(SERVICES["reminders"].list_active_reminders()), 1)

    def test_tomorrow_draft_keeps_its_date_when_owner_gives_time(self):
        from test_regressions import SERVICES
        self.freeze_reminders(9)
        with patch.object(ai_agent, "interpret_message", side_effect=AssertionError("unexpected model")):
            result = ai_agent.route_chat("Remind me tomorrow to attend my meeting.", 500)
            self.assertIn("What time", result)
            result = ai_agent.route_chat("10 am", 501)
        self.assertIn("10:00 AM", result)
        rows = SERVICES["reminders"].list_active_reminders()
        self.assertEqual(rows[0]["raw_remind_at"][:16], "2026-11-04T10:00")
