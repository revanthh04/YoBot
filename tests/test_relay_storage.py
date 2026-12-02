"""Offline relay initialization tests. No live workbook or Telegram messages."""
import unittest
from unittest.mock import Mock, patch

import httplib2
from googleapiclient.errors import HttpError

from test_regressions import config
from test_sheets_store import FakeSheets
import sheets_store
import telegram_relay as relay


class RelayStorageTests(unittest.TestCase):
    def setUp(self):
        self.sheet = FakeSheets()
        self.sheet.sheets[0] = {'properties': {'sheetId': 0, 'title': 'Dashboard'}, 'rows': [['keep']]}
        self.api = Mock(wraps=self.sheet)
        self.service = Mock()
        self.service.spreadsheets.return_value = self.api
        self.values = Mock()
        self.api.values.return_value = self.values
        self.missing = HttpError(httplib2.Response({'status': '400'}), b'invalid range')
        self.values.get.return_value.execute.side_effect = self.missing
        store = patch.object(sheets_store, 'connect', return_value=(self.service, 'test-workbook'))
        durable = patch.object(config, 'SHEETS_DURABLE_STORAGE', True)
        store.start()
        durable.start()
        self.addCleanup(store.stop)
        self.addCleanup(durable.stop)

    def test_fresh_workbook_is_disconnected_without_a_write(self):
        self.assertFalse(relay.connection(relay.AISHWARYA))
        self.assertFalse(relay.pending('peek'))
        self.assertFalse(relay.pending('take'))
        relay.connection(relay.AISHWARYA, False)
        self.assertEqual(set(self.sheet.sheets), {0})
        self.values.update.assert_not_called()

    def test_first_link_creates_a_hidden_tab_with_the_connection(self):
        relay.connection(relay.AISHWARYA, True)
        self.assertEqual(self.sheet.rows('_telegram_relay')[0][0], 'connected')
        self.assertTrue(self.sheet.sheets[1]['properties']['hidden'])
        self.assertEqual(self.sheet.rows('Dashboard'), [['keep']])
        self.assertEqual(self.sheet.commits, 1)

    def test_first_legacy_message_is_written_as_literal_text(self):
        relay.pending('save', '=Keep this literal')
        self.assertEqual(self.sheet.rows('_telegram_relay'), [['', '=Keep this literal']])

    def test_existing_queue_is_preserved_on_connect(self):
        self.values.get.return_value.execute.side_effect = None
        self.values.get.return_value.execute.return_value = {'values': [['', 'Keep me']]}
        relay.connection(relay.AISHWARYA, True)
        args = self.values.update.call_args.kwargs
        self.assertEqual(args['body']['values'], [['connected', 'Keep me']])
        self.assertEqual(args['valueInputOption'], 'RAW')
        self.api.batchUpdate.assert_not_called()

    def test_access_failure_never_initializes_or_returns_disconnected(self):
        self.values.get.return_value.execute.side_effect = HttpError(httplib2.Response({'status': '403'}), b'forbidden')
        with self.assertRaises(HttpError):
            relay.connection(relay.AISHWARYA, True)
        self.api.batchUpdate.assert_not_called()
        self.values.update.assert_not_called()

    def test_bad_range_on_existing_relay_tab_is_not_treated_as_missing(self):
        self.sheet.sheets[7] = {'properties': {'sheetId': 7, 'title': '_telegram_relay'}, 'rows': [['connected', 'keep']]}
        with self.assertRaises(HttpError):
            relay.connection(relay.AISHWARYA, True)
        self.api.batchUpdate.assert_not_called()
        self.values.update.assert_not_called()

    def test_simultaneous_initialization_preserves_the_first_writers_queue(self):
        def concurrent_write():
            self.sheet.sheets[1] = {
                'properties': {'sheetId': 1, 'title': '_telegram_relay'},
                'rows': [['', 'Message from first writer']],
            }
        self.sheet.before_batch = concurrent_write
        with self.assertRaisesRegex(ValueError, 'already exists'):
            relay.connection(relay.AISHWARYA, True)
        self.assertEqual(self.sheet.rows('_telegram_relay'), [['', 'Message from first writer']])
        self.values.update.assert_not_called()
