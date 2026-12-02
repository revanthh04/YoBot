"""Dependency-free behavioural tests; use fake Telegram and isolated state only."""
import asyncio
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]

class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = ModuleType('config')
        self.config.DATA_DIR = self.temp.name
        self.config.ADMIN_USER_ID = 1
        self.config.SHEETS_DURABLE_STORAGE = False
        self.config.USER_TIMEZONE = 'Asia/Kolkata'
        self.config.get_tz = lambda: timezone.utc
        self.config.is_authorized = lambda uid: uid in (1, 2)
        self.config.require_admin = lambda fn: fn
        self.relay = ModuleType('telegram_relay')
        self.relay.AISHWARYA = 2
        self.relay.connection = lambda uid: True
        telegram = ModuleType('telegram')
        telegram.ForceReply = lambda **kw: kw
        self.modules = patch.dict(sys.modules, {'config': self.config, 'telegram_relay': self.relay, 'telegram': telegram})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        for name in ('assistant_state', 'relay_outbox', 'checkin_service'):
            spec = importlib.util.spec_from_file_location(name, ROOT / (name + '.py'))
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            setattr(self, name, module)
        self.store = self.assistant_state

    def test_exact_setup_message_and_repeat_preserve_one_proposal(self):
        text = ("Set up daily check-ins for Aishwarya: ask for her day’s plan at 8:30 AM "
                "and collect her completed work, day summary, and tomorrow’s plan at "
                "10:30 PM, every day in Asia/Kolkata.")
        update = SimpleNamespace(message=SimpleNamespace(text=text, reply_text=AsyncMock()),
                                 effective_user=SimpleNamespace(id=1),
                                 effective_chat=SimpleNamespace(type='private'))
        self.assertTrue(asyncio.run(self.checkin_service.handle(update, None)))
        first = self.store.get(1, 'checkin')
        self.assertEqual((first['morning_time'], first['evening_time']), ('08:30', '22:30'))
        self.assertEqual(first['status'], 'active')
        self.assertTrue(asyncio.run(self.checkin_service.handle(update, None)))
        self.assertEqual(first, self.store.get(1, 'checkin'))

    def test_explicit_setup_rejects_invalid_times_and_other_timezone(self):
        for text in ('Set up Aishwarya daily check-ins at 13:30 AM and 10:30 PM',
                     'Set up Aishwarya daily check-ins at 8:30 AM and 10:30 PM in America/New_York'):
            self.assertIn('Nothing was changed', self.checkin_service.propose(text, 2))
            self.assertIsNone(self.store.get(1, 'checkin'))
        self.assertIsNone(self.checkin_service.propose(
            'Are Aishwarya daily check-ins at 8:30 AM and 10:30 PM?', 2))

    def test_state_survives_reload_and_keeps_users_separate(self):
        self.store.remember(1, 'Tuesday', 'What time?')
        self.store.remember(2, 'Private guest text', 'Guest reply')
        spec = importlib.util.spec_from_file_location('reloaded_state', ROOT / 'assistant_state.py')
        fresh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fresh)
        self.assertEqual(fresh.get(1, 'conversation')[0]['text'], 'Tuesday')
        self.assertNotIn('Private guest text', json.dumps(fresh.get(1, 'conversation')))
        for i in range(20):
            fresh.remember(1, str(i), 'reply')
        self.assertEqual(len(fresh.get(1, 'conversation')), 20)

    def test_failed_transaction_does_not_partially_save(self):
        self.store.set_value(1, 'value', 'original')
        def bad(state):
            state['value'] = 'changed'
            raise RuntimeError('abort')
        with self.assertRaises(RuntimeError):
            self.store.mutate(1, bad)
        self.assertEqual(self.store.get(1, 'value'), 'original')

    def test_outbox_retains_uncertain_delivery_without_retry(self):
        key, status = self.relay_outbox.enqueue(1, 2, 'hello', 10)
        send = AsyncMock(side_effect=TimeoutError())
        asyncio.run(self.relay_outbox.send(None, key, send))
        asyncio.run(self.relay_outbox.send(None, key, send))
        send.assert_awaited_once()
        row = self.store.get(1, 'outbox')[key]
        self.assertEqual(row['status'], 'delivery_uncertain')
        self.assertEqual(row['body'], 'hello')

    def test_duplicate_update_does_not_send_twice(self):
        key, _ = self.relay_outbox.enqueue(1, 2, 'hello', 10)
        same, _ = self.relay_outbox.enqueue(1, 2, 'hello', 10)
        self.assertEqual(key, same)
        send = AsyncMock(return_value=SimpleNamespace(message_id=55))
        asyncio.run(self.relay_outbox.send(None, key, send))
        asyncio.run(self.relay_outbox.send(None, same, send))
        send.assert_awaited_once()
        self.assertEqual(self.store.get(1, 'outbox')[key]['message_id'], 55)

    def test_crash_after_claim_does_not_resend(self):
        key, _ = self.relay_outbox.enqueue(1, 2, 'hello', 10)
        self.store.mutate(1, lambda s: s['outbox'][key].update(status='sending'))
        send = AsyncMock()
        asyncio.run(self.relay_outbox.send(None, key, send))
        send.assert_not_awaited()

    def update(self, uid, text, original=None):
        return SimpleNamespace(effective_user=SimpleNamespace(id=uid),
            effective_chat=SimpleNamespace(type='private'),
            message=SimpleNamespace(text=text, reply_text=AsyncMock(), reply_to_message=original))

    def activate(self):
        self.checkin_service.configure_daily_checkin()
        self.store.mutate(1, lambda s: s['checkin'].update(status='active', accepted='2026-11-29T00:00:00+00:00'))

    def test_existing_proposal_runs_after_link_and_preserves_stop(self):
        self.relay.connection = lambda uid: False
        self.checkin_service.configure_daily_checkin()
        self.assertEqual(self.store.get(1, 'checkin')['status'], 'awaiting_connection')
        self.store.mutate(1, lambda s: s['checkin'].update(status='awaiting_consent'))
        self.relay.connection = lambda uid: True
        ctx = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
        asyncio.run(self.checkin_service.tick(ctx))
        self.assertEqual(self.store.get(1, 'checkin')['status'], 'active')
        self.checkin_service.stop_daily_checkin()
        asyncio.run(self.checkin_service.tick(ctx))
        self.assertEqual(self.store.get(1, 'checkin')['status'], 'stopped')

    def test_one_scheduled_prompt_and_reply_collection(self):
        self.activate()
        ctx = SimpleNamespace(bot=SimpleNamespace(id=9, send_message=AsyncMock(return_value=SimpleNamespace(message_id=55))))
        now = datetime(2026, 11, 30, 8, 31, tzinfo=timezone.utc)
        with patch.object(self.checkin_service, 'datetime', wraps=datetime) as clock:
            clock.now.return_value = now
            asyncio.run(self.checkin_service.tick(ctx))
            asyncio.run(self.checkin_service.tick(ctx))
        ctx.bot.send_message.assert_awaited_once()
        original = SimpleNamespace(from_user=SimpleNamespace(id=9), message_id=55,
                                   text='YoBot daily check-in — 2026-11-30 morning')
        asyncio.run(self.checkin_service.handle(self.update(2, 'Solve ten Java problems', original), ctx))
        self.assertEqual(self.store.get(1, 'checkin')['responses']['2026-11-30 morning'], 'Solve ten Java problems')

    def test_mentor_shares_plan_once_and_carries_partial_work(self):
        self.activate()
        day = '2026-11-30'
        self.store.mutate(1, lambda s: s['checkin']['deliveries'].update({
            day+' morning': {'message_id': 55}, day+' evening': {'message_id': 56}}))
        send = AsyncMock()
        ctx = SimpleNamespace(bot=SimpleNamespace(id=9, send_message=send))
        def reply(prompt_id, msg_id, text):
            prompt = SimpleNamespace(from_user=SimpleNamespace(id=9), message_id=prompt_id,
                                     text='YoBot daily check-in')
            update = self.update(2, text, prompt)
            update.message.message_id = msg_id
            asyncio.run(self.checkin_service.handle(update, ctx))
            return update.message.reply_text.await_args.args[0]
        plan = 'Solve five SQL problems and record a video'
        reply(55, 70, plan)
        reply(55, 70, plan)
        send.assert_awaited_once()
        self.assertIn(plan, send.await_args.kwargs['text'])
        self.assertEqual(send.await_args.kwargs['chat_id'], 1)
        review = {'remaining': '2 SQL problems', 'unknown': 'video'}
        with patch.object(self.checkin_service, 'review_day', return_value=review) as compare:
            result = reply(56, 80, 'Solved three SQL problems')
            compare.assert_called_once_with(plan, 'Solved three SQL problems')
        self.assertIn('by tomorrow: 2 SQL problems', result)
        morning = self.checkin_service.prompt_body(self.store.get(1, 'checkin'), datetime(2026,12,1), 'morning')
        self.assertIn('finish these today: 2 SQL problems', morning)
        self.assertIn('confirm how these went? video', morning)

    def test_stopped_or_disconnected_workflow_sends_nothing(self):
        self.activate()
        ctx = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
        with patch.object(self.checkin_service, 'datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 11, 30, 8, 31, tzinfo=timezone.utc)
            self.relay.connection = lambda uid: False
            asyncio.run(self.checkin_service.tick(ctx))
            self.relay.connection = lambda uid: True
            self.checkin_service.stop_daily_checkin()
            asyncio.run(self.checkin_service.tick(ctx))
        ctx.bot.send_message.assert_not_awaited()

    def test_replacing_stopped_schedule_preserves_reports_but_closes_old_prompts(self):
        self.activate()
        key = '2026-11-30 morning'
        def seed(state):
            workflow = state['checkin']
            workflow['deliveries'][key] = {'status': 'sent', 'message_id': 77}
            workflow['responses'][key] = 'Original plan'
        self.store.mutate(1, seed)
        self.checkin_service.stop_daily_checkin()
        self.checkin_service.configure_daily_checkin('09:00', '22:00')
        self.assertEqual(self.store.get(1, 'checkin')['responses'].get(key), 'Original plan')
        ctx = SimpleNamespace(bot=SimpleNamespace(id=9, send_message=AsyncMock()))
        original = SimpleNamespace(from_user=SimpleNamespace(id=9), message_id=77, text='YoBot daily check-in')
        update = self.update(2, 'Late reply', original)
        self.assertTrue(asyncio.run(self.checkin_service.handle(update, ctx)))
        ctx.bot.send_message.assert_not_awaited()
        self.assertEqual(self.store.get(1, 'checkin')['responses'][key], 'Original plan')

    def test_old_prompt_cannot_be_attached_to_new_workflow(self):
        self.activate()
        original = SimpleNamespace(from_user=SimpleNamespace(id=9), message_id=99, text='YoBot daily check-in — old')
        update = self.update(2, 'old reply', original)
        asyncio.run(self.checkin_service.handle(update, SimpleNamespace(bot=SimpleNamespace(id=9))))
        self.assertEqual(self.store.get(1, 'checkin')['responses'], {})

    def test_status_reads_saved_updates_without_a_write_and_fits_telegram(self):
        self.activate()
        day = '2026-11-30'
        def populate(state):
            workflow = state['checkin']
            for label in ('morning', 'evening'):
                key = day + ' ' + label
                workflow['deliveries'][key] = {'status': 'sent'}
                workflow['responses'][key] = '📚' * 3000
        self.store.mutate(1, populate)
        update = self.update(1, 'daily check-in status')
        with patch.object(self.store, 'mutate', wraps=self.store.mutate) as write:
            self.assertTrue(asyncio.run(self.checkin_service.handle(update, None)))
            write.assert_not_called()
        result = update.message.reply_text.await_args.args[0]
        self.assertIn('2026-11-30 evening', result)
        self.assertIn('📚', result)
        self.assertLessEqual(len(result.encode('utf-16-le')) // 2, 4096)

    def test_weekly_summary_counts_reports_and_excludes_older_records(self):
        self.activate()
        self.store.mutate(1, lambda state: state['checkin']['responses'].update({
            '2026-11-24 morning': 'Old private plan',
            '2026-11-25 morning': 'Practice SQL',
            '2026-12-01 evening': 'Completed SQL practice',
        }))
        with patch.object(self.checkin_service, 'datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 12, 1, 23, tzinfo=timezone.utc)
            for uid in (1, 2):
                update = self.update(uid, 'weekly check-in summary')
                self.assertTrue(asyncio.run(self.checkin_service.handle(update, None)))
                result = update.message.reply_text.await_args.args[0]
                self.assertIn('1 morning plan', result)
                self.assertIn('1 evening update', result)
                self.assertIn('Completed SQL practice', result)
                self.assertNotIn('Old private plan', result)
            self.assertFalse(asyncio.run(self.checkin_service.handle(self.update(3, 'weekly check-in summary'), None)))

    def test_idle_tick_does_not_query_relay_connection(self):
        self.activate()
        with patch.object(self.checkin_service, 'datetime', wraps=datetime) as clock, patch.object(self.relay, 'connection') as linked:
            clock.now.return_value = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
            asyncio.run(self.checkin_service.tick(None))
            linked.assert_not_called()

    def test_question_about_morning_and_evening_never_creates_schedule(self):
        result = self.checkin_service.propose("Does Aishwarya have daily check-ins at 8:30 in the morning and 10:30 at night?", 2)
        self.assertIsNone(result)
        self.assertIsNone(self.store.get(1, 'checkin'))

    def test_cloud_write_failure_does_not_fall_back_to_local_success(self):
        self.config.SHEETS_DURABLE_STORAGE = True
        fake = ModuleType('sheets_store')
        fake.connect = Mock(side_effect=RuntimeError('unavailable'))
        with patch.dict(sys.modules, {'sheets_store': fake}):
            with self.assertRaises(RuntimeError):
                self.store.set_value(1, 'test', 'value')
            self.store.set_value(2, 'private', 'guest')
        self.config.SHEETS_DURABLE_STORAGE = False
        self.assertIsNone(self.store.get(1, 'test'))
        self.assertEqual(self.store.get(2, 'private'), 'guest')

    def test_cloud_update_consumes_previous_revision_atomically(self):
        self.config.SHEETS_DURABLE_STORAGE = True
        fake = ModuleType('sheets_store')
        api = Mock()
        service = Mock()
        service.spreadsheets.return_value = api
        fake.connect = lambda: (service, 'workbook')
        fake.metadata = lambda *args: {'sheets': [{'properties': {'title': '_assistant_state', 'sheetId': 42}}]}
        api.values.return_value.get.return_value.execute.return_value = {'values': [[json.dumps({
            'owner': 1, 'revision': 'old_revision', 'state': {'value': 'before'}})]]}
        with patch.dict(sys.modules, {'sheets_store': fake}):
            self.store.set_value(1, 'value', 'after')
        requests = api.batchUpdate.call_args.kwargs['body']['requests']
        self.assertEqual(requests[0]['addNamedRange']['namedRange']['namedRangeId'],
                         'assistant_consumed_old_revision')
        payload = ''.join(row['values'][0]['userEnteredValue']['stringValue']
                          for row in requests[1]['updateCells']['rows'])
        self.assertEqual(json.loads(payload)['state']['value'], 'after')
        self.assertNotEqual(json.loads(payload)['revision'], 'old_revision')
        api.batchUpdate.assert_called_once()

    def test_cloud_read_does_not_write_or_create_state(self):
        self.config.SHEETS_DURABLE_STORAGE = True
        fake = ModuleType('sheets_store')
        service = Mock()
        fake.connect = lambda: (service, 'workbook')
        fake.metadata = lambda *args: {'sheets': []}
        with patch.dict(sys.modules, {'sheets_store': fake}):
            self.assertEqual(self.store.get(1, 'missing', []), [])
        service.spreadsheets.assert_not_called()

    def test_late_wake_does_not_send_stale_checkin(self):
        self.activate()
        ctx = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
        with patch.object(self.checkin_service, 'datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 11, 30, 11, 0, tzinfo=timezone.utc)
            asyncio.run(self.checkin_service.tick(ctx))
        ctx.bot.send_message.assert_not_awaited()

if __name__ == '__main__':
    unittest.main()
