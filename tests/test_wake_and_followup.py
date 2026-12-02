from test_regressions import IsolatedTest, SERVICES, OTHER, config, ai_agent, bot
import asyncio
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace
import telegram_webhook
import assistant_state
import telegram_relay


class TelegramRoutingTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(SERVICES["reminders"]._unfinished, clear=True))
        self.model = self.stack.enter_context(patch.object(
            ai_agent.genai_client.models, "generate_content", side_effect=RuntimeError("offline")))
        self.rich = self.stack.enter_context(patch.object(bot, "send_rich_reply", new_callable=AsyncMock))
        self.ctx = SimpleNamespace(bot=SimpleNamespace(id=99, send_chat_action=AsyncMock(),
                                                      send_message=AsyncMock()))

    def send(self, text, update_id, uid=None, original=None):
        uid = uid or config.ADMIN_USER_ID
        msg = SimpleNamespace(text=text, reply_text=AsyncMock(), reply_to_message=original,
                              message_id=update_id)
        update = SimpleNamespace(effective_user=SimpleNamespace(id=uid, first_name="Test"),
                                 effective_chat=SimpleNamespace(type="private", id=uid),
                                 update_id=update_id, message=msg)
        self.rich.reset_mock()
        asyncio.run(bot.handle_text(update, self.ctx))
        if msg.reply_text.await_count:
            return msg.reply_text.await_args.args[0]
        return self.rich.await_args.args[1]

    def test_greetings_work_offline_and_compound_requests_still_use_interpreter(self):
        for user in (config.ADMIN_USER_ID, OTHER):
            for greeting in ("hi", "Hi, how you doing?", "hello!"):
                self.assertIn("Hi", self.send(greeting, 1, user))
        self.model.assert_not_called()
        self.assertIn("No action", self.send("Hi, could you schedule a meeting?", 2))
        self.assertTrue(self.model.called)
        self.ctx.bot.send_message.assert_not_awaited()

    def test_pending_daypart_reply_survives_restart_and_redelivery(self):
        self.freeze_reminders(21, 45)
        self.assertIn("What time", self.send("remind me to send the forms to the trainers desk", 10))
        SERVICES["reminders"]._unfinished.clear()
        answer = self.send("morning 7", 11)
        self.assertIn("07:00 AM", answer)
        self.assertEqual(self.send("morning 7", 11), answer)
        rows = SERVICES["reminders"].list_active_reminders()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["message"], "Send the forms to the trainers desk")
        self.assertEqual(rows[0]["raw_remind_at"], "2026-11-04T07:00:00+05:30")
        self.assertFalse(rows[0]["is_recurring"])
        self.model.assert_not_called()
        self.ctx.bot.send_message.assert_not_awaited()

    def test_misspelled_cancel_closes_only_an_unfinished_reminder(self):
        self.assertIn("What time", self.send("remind me to pack", 30))
        self.assertIn("cancelled", self.send("no cancle", 31).lower())
        self.assertIsNone(assistant_state.get(config.ADMIN_USER_ID, "pending_reminder"))
        self.assertIn("/remind", self.send("no cancle", 32))
        self.model.assert_not_called()

    def test_failed_draft_claim_cannot_create_a_reminder_twice(self):
        self.freeze_reminders(21, 45)
        self.send("remind me to pack", 51)
        with patch.object(assistant_state, "set_value", side_effect=OSError("storage offline")):
            self.assertNotIn("Reminder set for", self.send("morning 7", 52))
        self.assertEqual(SERVICES["reminders"].list_active_reminders(), [])
        self.assertIn("07:00 AM", self.send("morning 7", 53))
        self.assertEqual(len(SERVICES["reminders"].list_active_reminders()), 1)

    def test_invalid_time_and_another_users_reply_preserve_original_draft(self):
        self.freeze_reminders(12, 0)
        self.send("remind me to pack", 61)
        self.assertIn("No action", self.send("morning 7", 62, OTHER))
        self.assertIn("valid future time", self.send("morning 19", 63))
        self.assertIn("07:15 PM", self.send("7:15 in the evening", 64))
        self.assertEqual(len(SERVICES["reminders"].list_active_reminders()), 1)

    def test_greeting_in_a_recognized_checkin_reply_reaches_workflow(self):
        original = SimpleNamespace(from_user=SimpleNamespace(id=99), text="YoBot daily check-in",
                                   message_id=100)
        with patch.object(telegram_relay, "connection", return_value=False):
            self.stack.enter_context(patch.object(config, "ALLOWED_USER_IDS", [telegram_relay.AISHWARYA]))
            self.assertIn("connection is closed", self.send("hi", 71, telegram_relay.AISHWARYA, original))
        self.model.assert_not_called()

    def test_exact_checkin_setup_and_repeat_work_offline(self):
        text = ("Set up daily check-ins for Aishwarya: ask for her day’s plan at 8:30 AM "
                "and collect her completed work, day summary, and tomorrow’s plan at "
                "10:30 PM, every day in Asia/Kolkata.")
        with patch.object(telegram_relay, "connection", return_value=False):
            self.assertIn("08:30 and 22:30", self.send(text, 21))
            first = assistant_state.get(config.ADMIN_USER_ID, "checkin")
            repeat = self.send(text, 22)
            self.assertIn("08:30 and 22:30", repeat)
            self.assertIn("connect", repeat.lower())
            self.assertEqual(first, assistant_state.get(config.ADMIN_USER_ID, "checkin"))
        self.model.assert_not_called()
        self.ctx.bot.send_message.assert_not_awaited()
        self.assertIn("No action", self.send(text + " Only if I confirm later.", 23))
        self.assertIn("No action", self.send(text, 24, OTHER))

    def test_history_write_failure_preserves_model_answer_without_retry(self):
        self.model.side_effect = None
        self.model.return_value = SimpleNamespace(text='{"route":"answer","reply":"It is Tuesday."}')
        with patch.object(assistant_state, "remember", side_effect=OSError("storage offline")):
            self.assertIn("It is Tuesday.", self.send("Which day follows Monday?", 41))
        self.model.assert_called_once()


class FollowupTests(IsolatedTest):
    def test_time_reply_completes_only_originating_users_reminder(self):
        self.freeze_reminders(12, 34)
        self.assertIn("What time", ai_agent.query_agent("remind me to split dinner"))
        with config.user_context(OTHER):
            self.assertIsNone(ai_agent.direct_request("at 5"))
        self.assertIn("05:00 PM", ai_agent.query_agent("at 5"))
        self.assertIsNone(ai_agent.direct_request("5 pm"))
        self.assertEqual(SERVICES["reminders"].list_active_reminders()[0]["message"], "Split dinner")

    def test_untrusted_webhook_cannot_queue_updates(self):
        with patch.object(telegram_webhook, "_receiver", (None, None, "expected")):
            self.assertEqual(telegram_webhook.receive(SimpleNamespace(path=telegram_webhook.PATH, headers={})), 403)

    def test_startup_does_not_generate_artificial_traffic(self):
        # Stop at application construction, after HTTP setup and before polling.
        with patch.object(bot, 'start_health_server') as health, patch.object(
                bot.threading, 'Thread') as extra_thread, patch.object(
                bot, 'ApplicationBuilder', side_effect=RuntimeError('reached Telegram setup')):
            with self.assertRaisesRegex(RuntimeError, 'reached Telegram setup'):
                bot.main()
        health.assert_called_once()
        extra_thread.assert_not_called()

    def test_render_startup_stops_if_webhook_port_cannot_bind(self):
        with patch.dict(bot.os.environ, {'RENDER_EXTERNAL_URL': 'https://example.invalid'}), patch.object(
                bot, 'HTTPServer', side_effect=OSError('port in use')), patch.object(
                bot, 'ApplicationBuilder', side_effect=AssertionError('must stop before starting Telegram')):
            with self.assertRaisesRegex(RuntimeError, 'webhook'):
                bot.main()
