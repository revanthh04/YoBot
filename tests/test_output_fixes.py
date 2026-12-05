import asyncio
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from test_regressions import IsolatedTest, OTHER, SERVICES, ai_agent, bot, config
import test_voice_recovery


class OutputFixTests(IsolatedTest):
    def test_local_relative_reminder_and_redelivery(self):
        with patch.object(ai_agent, "interpret_message", side_effect=AssertionError("model called")):
            SERVICES["reminders"]._unfinished.clear()
            self.assertIn("What time", ai_agent.route_chat("remind me to send the report", 81))
            self.assertIn("7", ai_agent.route_chat("in seven minutes", 82))
            first = ai_agent.route_chat("A reminder for drinking water in two minutes", 83)
            self.assertEqual(first, ai_agent.route_chat("A reminder for drinking water in two minutes", 83))
        rows = SERVICES["reminders"].list_active_reminders()
        self.assertCountEqual([row["message"] for row in rows], ["Send the report", "Drinking water"])
        self.assertTrue(all(not row["is_recurring"] for row in rows))

    def test_time_without_matching_draft_does_not_create_generic_reminder(self):
        with patch.object(ai_agent, "interpret_message", side_effect=AssertionError("model called")):
            self.assertIn("No reminder", ai_agent.route_chat("in seven minutes", 84))
            self.assertIn("What time", ai_agent.route_chat("remind me to finish the form", 85))
            self.assertIn("draft is still open", ai_agent.route_chat("in zero minutes", 86))
            self.assertIn("No reminder was created", ai_agent.route_chat("remind me to stretch in zero hours", 87))
            self.assertEqual([], SERVICES["reminders"].list_active_reminders())
            self.assertIn("reminder set", ai_agent.route_chat("after twenty-one mins", 88).lower())
        self.assertEqual(["Finish the form"], [row["message"] for row in SERVICES["reminders"].list_active_reminders()])

    def test_compound_reminder_not_committed_by_offline_parser(self):
        text = "Remind me to drink water in 3 minutes and send a note"
        with patch.object(ai_agent, "interpret_message", return_value="Clarify") as interpret:
            self.assertEqual("Clarify", ai_agent.route_chat(text, 89))
        interpret.assert_called_once_with(text)
        self.assertEqual([], SERVICES["reminders"].list_active_reminders())

    def test_local_date_time_uses_configured_timezone(self):
        with patch.object(config, "USER_TIMEZONE", "America/Los_Angeles"), \
                patch.object(ai_agent, "interpret_message", side_effect=AssertionError("model called")):
            self.assertIn("America/Los_Angeles", ai_agent.route_chat("What is today's date?", 91))
            self.assertIn("America/Los_Angeles", ai_agent.route_chat("What time is it?", 92))

    def test_image_failure_is_classified_without_exposing_secrets(self):
        import provider_router
        class Failure(Exception):
            def __init__(self, code):
                super().__init__("private-token-here")
                self.code = code

        for code, expected in ((401, "credentials"), (429, "rate limit"), (503, "temporarily"), (404, "model")):
            with self.subTest(code=code), patch.object(provider_router, "_state", provider_router._Health()), patch.object(
                    ai_agent.genai_client.models, "generate_content",
                    side_effect=Failure(code)):
                response = ai_agent.analyze_image(b"fixture")
                self.assertIn(expected, response.lower())
                self.assertNotIn("private-token-here", response)
                self.assertEqual("rate limit" in response.lower(), code == 429)
                with patch.object(ai_agent.expenses_service, "log_expense") as expense:
                    self.assertIn(expected, ai_agent.parse_receipt_image(b"fixture")["message"].lower())
                    expense.assert_not_called()

    def test_briefing_uses_bengaluru_by_default_or_supplied_city(self):
        ctx = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
        for city, expected in ((None, "Bengaluru"), ("Mysuru", "Mysuru")):
            with patch.object(bot.weather_service, "get_weather", return_value={}) as weather, \
                    patch.object(ai_agent, "query_agent", return_value="Summary"):
                asyncio.run(bot.send_briefing_to_user(ctx, OTHER, city))
            weather.assert_called_once_with(expected)

    def test_briefing_reports_missing_weather_without_guessing(self):
        for response in ({"error": "private provider text"}, {}, None,
                         {"condition": "Cloudy", "temp_c": ""}, RuntimeError("private provider text")):
            with self.subTest(response_type=type(response).__name__):
                ctx = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
                weather = {"side_effect": response} if isinstance(response, Exception) else {"return_value": response}
                with patch.object(config, "BRIEFING_CITY", "Mysuru"), \
                        patch.object(bot.weather_service, "get_weather", **weather), \
                        patch.object(ai_agent, "query_agent", side_effect=AssertionError("do not invent weather")) as model:
                    asyncio.run(bot.send_briefing_to_user(ctx, OTHER))
                message = ctx.bot.send_message.await_args.kwargs["text"]
                self.assertIn("Weather unavailable for Mysuru", message)
                self.assertNotIn("Clear", message)
                self.assertNotIn("private provider text", message)
                model.assert_not_called()

    def test_chunk_boundary_keeps_normal_length_url_intact(self):
        url = "https://example.org/resource"
        chunks = list(bot._voice_reply_chunks("a" * 3990 + " " + url))
        self.assertEqual(chunks[1], url)
        self.assertTrue(all(len(chunk) <= 4000 for chunk in chunks))

    def test_long_voice_reply_sends_full_text_once_with_warning_and_link(self):
        update, context = test_voice_recovery.VoiceRecoveryTests.voice_update(self)
        answer = "Text " * 100 + "https://example.org/resource"
        with NamedTemporaryFile(delete=False) as audio:
            audio_path = audio.name
        with patch.object(ai_agent, "transcribe_audio", return_value="Question"), \
                patch.object(bot, "interpret_chat", AsyncMock(return_value=answer)) as interpret, \
                patch.object(bot.sheets_store, "warning_text", return_value="Sync is pending."), \
                patch.object(bot.voice_service, "text_to_speech", AsyncMock(return_value=audio_path)):
            asyncio.run(bot.handle_voice(update, context))
        update.message.reply_voice.assert_awaited_once()
        replies = [entry.args[0] for entry in update.message.reply_text.await_args_list]
        self.assertEqual(replies, ["I got your voice note. I’m transcribing it now.",
                                   answer + "\n\nSync is pending."])
        interpret.assert_awaited_once()
