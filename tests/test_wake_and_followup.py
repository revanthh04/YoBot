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

    def test_owner_checks_both_reply_channels_offline_without_writes(self):
        with patch.object(assistant_state, "mutate", side_effect=AssertionError("Read only")):
            answer = self.send("so did she replyed back", 91)
        self.assertIn("no check-in reply", answer.lower())
        self.assertIn("no incoming telegram message", answer.lower())
        self.ctx.bot.send_message.assert_not_awaited()
        self.model.assert_not_called()

    def test_reply_lookup_labels_recorded_messages_and_excludes_outgoing_text(self):
        uid, peer = config.ADMIN_USER_ID, telegram_relay.AISHWARYA
        from datetime import datetime
        today = datetime.now(config.get_tz()).date().isoformat()
        assistant_state.set_value(uid, "checkin", {"recipient": peer,
            "responses": {today + " morning": "Ready for class"}})
        assistant_state.set_value(uid, "outbox", {
            "a": {"sender": peer, "recipient": uid, "body": "At the library", "status": "sent"},
            "b": {"sender": uid, "recipient": peer, "body": "Owner-only sample", "status": "sent"}})
        answer = self.send("Has Aishwarya replied yet?", 92)
        self.assertIn("Ready for class", answer)
        self.assertIn("At the library", answer)
        self.assertNotIn("Owner-only sample", answer)
        self.assertNotIn("At the library", self.send("Has Aishwarya replied yet?", 93, OTHER))

    def test_missing_checkin_reply_distinguishes_unsent_and_delivered_prompts(self):
        from datetime import datetime
        day = datetime.now(config.get_tz()).date().isoformat()
        uid = config.ADMIN_USER_ID
        workflow = {"recipient": telegram_relay.AISHWARYA, "status": "active",
                    "responses": {}, "deliveries": {}}
        assistant_state.set_value(uid, "checkin", workflow)
        self.assertIn("no prompt", self.send("Did she reply?", 81).lower())
        workflow["deliveries"][day + " evening"] = {"status": "sent", "message_id": 35}
        assistant_state.set_value(uid, "checkin", workflow)
        self.assertIn("evening prompt was sent", self.send("Did she reply?", 82).lower())
        self.ctx.bot.send_message.assert_not_awaited()

    def test_pronoun_clarifies_and_named_day_question_sends_once(self):
        self.stack.enter_context(patch.object(config, "ALLOWED_USER_IDS", [telegram_relay.AISHWARYA]))
        with patch.object(telegram_relay, "connection", return_value=True):
            clarification = self.send("ask her that what and all she did mroning till evning", 94)
            self.assertIn("Ask Aishwarya:", clarification)
            self.ctx.bot.send_message.assert_not_awaited()
            self.assertFalse(assistant_state.get(config.ADMIN_USER_ID, "outbox"))
            text = "ask aishwarya that waht she did from morning till evening ?"
            self.ctx.bot.send_message.return_value = SimpleNamespace(message_id=400)
            self.assertIn("Sent", self.send(text, 95))
            self.send(text, 95)
        self.ctx.bot.send_message.assert_awaited_once()
        sent = self.ctx.bot.send_message.await_args.kwargs
        self.assertEqual(sent["chat_id"], telegram_relay.AISHWARYA)
        self.assertIn("What did you do from morning to evening?", sent["text"])
        self.model.assert_not_called()

    def test_explicit_telegram_question_uses_existing_queue_when_disconnected(self):
        self.stack.enter_context(patch.object(config, "ALLOWED_USER_IDS", [telegram_relay.AISHWARYA]))
        with patch.object(telegram_relay, "connection", return_value=False):
            self.assertIn("waiting", self.send("Ask Aishwarya: Can we meet at 5?", 96))
        rows = assistant_state.get(config.ADMIN_USER_ID, "outbox")
        self.assertEqual([r["body"] for r in rows.values()], ["Can we meet at 5?"])
        self.ctx.bot.send_message.assert_not_awaited()
        self.model.assert_not_called()

    def test_quoted_conditional_and_guest_questions_cannot_send(self):
        for text in ('What happens if I say "Ask Aishwarya: Are you free?"',
                     'Ask Aishwarya what she did from morning to evening only if I confirm',
                     'Do not ask Aishwarya what she did from morning to evening'):
            self.send(text, 97)
        self.send("Ask Aishwarya: Are you available?", 98, OTHER)
        self.assertFalse(assistant_state.get(config.ADMIN_USER_ID, "outbox"))
        self.ctx.bot.send_message.assert_not_awaited()

    def test_request_to_wait_does_not_send_even_if_model_returns_action(self):
        self.stack.enter_context(patch.object(config, "ALLOWED_USER_IDS", [telegram_relay.AISHWARYA]))
        self.model.side_effect = None
        self.model.return_value = SimpleNamespace(text='{"route":"action"}')
        with patch.object(telegram_relay, "connection", return_value=True):
            for text in ("Ask Aishwarya: Are you free? Only if I confirm.",
                         "Ask Aishwarya what she did from morning to evening, but do not send yet"):
                self.send(text, 84)
        self.ctx.bot.send_message.assert_not_awaited()
        self.assertFalse(assistant_state.get(config.ADMIN_USER_ID, "outbox"))

    def test_literal_question_keeps_punctuation_and_accepts_missing_question_mark(self):
        self.stack.enter_context(patch.object(config, "ALLOWED_USER_IDS", [telegram_relay.AISHWARYA]))
        self.ctx.bot.send_message.return_value = SimpleNamespace(message_id=700)
        with patch.object(telegram_relay, "connection", return_value=True):
            self.assertIn("Sent", self.send("Ask Aishwarya: Did you finish unit 2.5", 85))
        self.assertIn("Did you finish unit 2.5", self.ctx.bot.send_message.await_args.kwargs["text"])
        self.model.assert_not_called()

    def test_duplicate_update_after_disconnect_reports_original_delivery(self):
        self.stack.enter_context(patch.object(config, "ALLOWED_USER_IDS", [telegram_relay.AISHWARYA]))
        self.ctx.bot.send_message.return_value = SimpleNamespace(message_id=701)
        with patch.object(telegram_relay, "connection", side_effect=[True, False]):
            self.send("Ask Aishwarya: Are you free?", 86)
            again = self.send("Ask Aishwarya: Are you free?", 86)
        self.assertIn("already sent", again.lower())
        self.assertNotIn("waiting", again.lower())
        self.ctx.bot.send_message.assert_awaited_once()

    def test_gemini_diagnostic_logs_known_reason_without_private_details(self):
        from google.genai import errors
        self.model.side_effect = errors.ClientError(400, {"error": {"status": "INVALID_ARGUMENT",
            "message": "private message", "details": [{"reason": "API_KEY_INVALID",
            "metadata": {"key": "private credential"}}]}})
        with self.assertLogs(ai_agent.logger, level="WARNING") as cap:
            self.send("Which day follows Monday?", 99)
        logs = " ".join(cap.output)
        self.assertIn("API_KEY_INVALID", logs)
        self.assertNotIn("private", logs)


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
