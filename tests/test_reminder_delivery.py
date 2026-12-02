import asyncio
from types import SimpleNamespace
from telegram.error import Forbidden, RetryAfter, TimedOut
from unittest.mock import AsyncMock, Mock, patch

from test_regressions import IsolatedTest, SERVICES, OTHER, config, bot, ai_agent


class ReminderDeliveryTests(IsolatedTest):
    def test_exact_followup_is_saved_for_each_user_and_delivered_to_correct_chat(self):
        now = self.freeze_reminders(13, 22)
        service = SERVICES["reminders"]
        with patch.object(ai_agent, "query_gemini_agent") as model:
            for uid in (config.ADMIN_USER_ID, OTHER):
                with config.user_context(uid):
                    reply = ai_agent.query_agent("and remind me at 2pm to start sloving problems on tai for tidays company task")
                    self.assertIn("02:00 PM", reply)
                    saved = service.list_active_reminders()
                    self.assertEqual(len(saved), 1)
                    self.assertIn("tai", saved[0]["message"].lower())
                    self.assertNotIn("And remind", saved[0]["message"])
            model.assert_not_called()
        self.freeze_reminders(14, 0)
        ctx = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
        asyncio.run(bot.check_reminders_job(ctx))
        self.assertEqual({c.kwargs["chat_id"] for c in ctx.bot.send_message.call_args_list}, {config.ADMIN_USER_ID, OTHER})
        asyncio.run(bot.check_reminders_job(ctx))
        self.assertEqual(ctx.bot.send_message.await_count, 2)

    def test_model_cannot_confirm_a_reminder_without_successful_write(self):
        session = Mock()
        session.send_message.return_value = SimpleNamespace(text="Reminder set for 2 PM today!")
        with patch.object(ai_agent, "get_or_create_chat_session", return_value=session):
            result = ai_agent.query_gemini_agent("set a reminder to call Mom at 2pm")
        self.assertIn("could not verify", result)
        self.assertEqual(SERVICES["reminders"].list_active_reminders(), [])

    def test_model_failure_after_write_does_not_repeat_side_effect(self):
        self.freeze_reminders(13, 0)
        session = Mock()
        def perform(_):
            SERVICES["reminders"].create_reminder("Call Mom", delay_minutes=2)
            raise RuntimeError("Model response failed after tool execution")
        session.send_message.side_effect = perform
        with patch.object(ai_agent, "get_or_create_chat_session", return_value=session):
            result = ai_agent.query_gemini_agent("set a reminder to call Mom in 2 minutes")
        self.assertIn("Reminder set", result)
        session.send_message.assert_called_once()
        self.assertEqual(len(SERVICES["reminders"].list_active_reminders()), 1)

    def test_missing_history_never_claims_it_was_not_scheduled(self):
        result = ai_agent.query_agent("you did not remind me at 2 ig")
        self.assertIn("does not prove", result)
        self.assertIn("lost its local records", result)

    def test_uncertain_delivery_is_held_and_history_is_user_isolated(self):
        self.freeze_reminders(13, 0)
        service = SERVICES["reminders"]
        with config.user_context(OTHER):
            result = service.create_reminder("Guest private task", delay_minutes=2)
        self.freeze_reminders(13, 3)
        ctx = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock(side_effect=TimedOut())))
        asyncio.run(bot.check_reminders_job(ctx))
        asyncio.run(bot.check_reminders_job(ctx))
        ctx.bot.send_message.assert_awaited_once()
        with config.user_context(OTHER):
            self.assertIn("uncertain", service.get_reminder_history()[0]["state"])
            self.assertIsNone(service.get_reminder_history()[0]["last_delivered_at"])
        self.assertNotIn("Guest private task", service.describe_reminder_history())

    def test_durable_restart_catches_up_instead_of_discarding_overdue_reminders(self):
        self.freeze_reminders(13, 0)
        service = SERVICES["reminders"]
        service.create_reminder("Real durable reminder", delay_minutes=2)
        self.freeze_reminders(13, 5)
        with patch.object(config, "SHEETS_DURABLE_STORAGE", True):
            self.assertEqual(service.reconcile_overdue_at_startup(), {"expired": 0, "rescheduled": 0})
        self.assertEqual(len(service.get_due_reminders()), 1)

    def test_ephemeral_confirmation_discloses_restart_risk(self):
        self.freeze_reminders()
        result = SERVICES["reminders"].create_reminder("Water", delay_minutes=2)
        self.assertIn("restart or deployment can erase", result["status"])

    def test_removed_user_receives_no_pending_reminders(self):
        self.freeze_reminders(13, 0)
        service = SERVICES["reminders"]
        with config.user_context(OTHER):
            service.create_reminder("Private task", delay_minutes=2)
        self.freeze_reminders(13, 3)
        ctx = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
        with patch.object(config, "ALLOWED_USER_IDS", []):
            asyncio.run(bot.check_reminders_job(ctx))
        ctx.bot.send_message.assert_not_awaited()
        self.assertEqual(len(service.get_due_reminders()), 1)

    def test_overlapping_polls_send_once(self):
        self.freeze_reminders(13, 0)
        service = SERVICES["reminders"]
        service.create_reminder("Once", delay_minutes=2)
        self.freeze_reminders(13, 3)
        entered = asyncio.Event()
        release = asyncio.Event()
        async def slow_send(**kwargs):
            entered.set()
            await release.wait()
        send = AsyncMock(side_effect=slow_send)
        ctx = SimpleNamespace(bot=SimpleNamespace(send_message=send))
        async def polls():
            first = asyncio.create_task(bot.check_reminders_job(ctx))
            await asyncio.wait_for(entered.wait(), 3)
            second = asyncio.create_task(bot.check_reminders_job(ctx))
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(first, second)
        asyncio.run(polls())
        send.assert_awaited_once()

    def test_rate_limit_defers_one_retry_and_then_stops(self):
        self.freeze_reminders(13, 0)
        service = SERVICES["reminders"]
        service.create_reminder("Test rate limit", delay_minutes=2)
        self.freeze_reminders(13, 3)
        send = AsyncMock(side_effect=RetryAfter(120))
        ctx = SimpleNamespace(bot=SimpleNamespace(send_message=send))
        asyncio.run(bot.check_reminders_job(ctx))
        self.freeze_reminders(13, 4)
        asyncio.run(bot.check_reminders_job(ctx))
        send.assert_awaited_once()
        self.freeze_reminders(13, 5)
        asyncio.run(bot.check_reminders_job(ctx))
        self.freeze_reminders(14, 0)
        asyncio.run(bot.check_reminders_job(ctx))
        self.assertEqual(send.await_count, 2)
        self.assertIn("rejected", service.get_reminder_history()[0]["state"])

    def test_definite_rejection_does_not_poll_again_or_claim_delivery(self):
        self.freeze_reminders(13, 0)
        service = SERVICES["reminders"]
        service.create_reminder("Unavailable chat", delay_minutes=2)
        self.freeze_reminders(13, 3)
        send = AsyncMock(side_effect=Forbidden("blocked"))
        ctx = SimpleNamespace(bot=SimpleNamespace(send_message=send))
        asyncio.run(bot.check_reminders_job(ctx))
        asyncio.run(bot.check_reminders_job(ctx))
        send.assert_awaited_once()
        self.assertIn("rejected", service.get_reminder_history()[0]["state"])

    def test_stopping_while_recurring_send_is_in_flight_does_not_reactivate_it(self):
        self.freeze_reminders(13, 0)
        service = SERVICES["reminders"]
        service.create_reminder("Drink water every 2 minutes")
        self.freeze_reminders(13, 3)
        async def stop_then_acknowledge(**kwargs):
            self.assertTrue(service.stop_recurring_reminders("water")["success"])
        send = AsyncMock(side_effect=stop_then_acknowledge)
        asyncio.run(bot.check_reminders_job(SimpleNamespace(bot=SimpleNamespace(send_message=send))))
        self.assertEqual(service.list_active_reminders(), [])

    def test_rate_limit_pauses_other_due_sends_for_the_same_scheduler(self):
        service = SERVICES["reminders"]
        self.freeze_reminders(13, 0)
        service.create_reminder("First", delay_minutes=2)
        service.create_reminder("Second", delay_minutes=2)
        self.freeze_reminders(13, 3)
        send = AsyncMock(side_effect=[RetryAfter(120), None, None])
        ctx = SimpleNamespace(bot=SimpleNamespace(send_message=send), job=SimpleNamespace(data={}))
        with patch("time.monotonic", return_value=100.0):
            asyncio.run(bot.check_reminders_job(ctx))
            send.assert_awaited_once()
        with patch("time.monotonic", return_value=219.0):
            asyncio.run(bot.check_reminders_job(ctx))
            send.assert_awaited_once()
        self.freeze_reminders(13, 5)
        with patch("time.monotonic", return_value=220.0):
            asyncio.run(bot.check_reminders_job(ctx))
        self.assertEqual(send.await_count, 3)

    def test_private_history_command_returns_a_held_reminder_without_model_calls(self):
        self.freeze_reminders(13, 0)
        service = SERVICES["reminders"]
        with config.user_context(OTHER):
            service.create_reminder("Guest appointment", delay_minutes=2)
        self.freeze_reminders(13, 3)
        ctx = SimpleNamespace(args=["history"], bot=SimpleNamespace(send_message=AsyncMock(side_effect=TimedOut())))
        asyncio.run(bot.check_reminders_job(ctx))
        update = SimpleNamespace(effective_chat=SimpleNamespace(type="private"),
                                 effective_user=SimpleNamespace(id=OTHER, first_name="Guest"),
                                 message=SimpleNamespace(reply_text=AsyncMock()))
        asyncio.run(bot.cmd_remind(update, ctx))
        reply = update.message.reply_text.await_args.args[0]
        self.assertIn("Guest appointment", reply)
        self.assertIn("uncertain", reply)
        self.assertIn("Check your Telegram chat", reply)

    def test_long_recurring_reminder_fits_telegram_and_keeps_full_history(self):
        from html import unescape
        import re
        self.freeze_reminders(13, 0)
        service = SERVICES["reminders"]
        message = "Review <the plan> " + "📘" * 2400
        service.create_reminder(message, delay_minutes=2, is_recurring=True, repeat_interval_minutes=20)
        self.freeze_reminders(13, 3)
        send = AsyncMock()
        asyncio.run(bot.check_reminders_job(SimpleNamespace(bot=SimpleNamespace(send_message=send))))
        text = send.await_args.kwargs["text"]
        displayed = unescape(re.sub(r"<[^>]+>", "", text))
        self.assertLessEqual(len(displayed.encode("utf-16-le")) // 2, 4096)
        self.assertIn("Review &lt;the plan&gt;", text)
        self.assertIn("/remind history", text)
        self.assertEqual(service.get_reminder_history()[0]["message"], message)
