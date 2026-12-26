from pathlib import Path
import tempfile
import threading
import unittest
import time
import tracemalloc
from unittest.mock import patch
from selenium.common.exceptions import TimeoutException, InvalidSessionIdException, NoSuchWindowException, WebDriverException
from al_results.collector import collect, StopRequested, SkipCurrentRow, open_search_form
from al_results.checkpoints import CheckpointStore
from al_results.models import InputWorkbook, RunConfig, RowResult
from tests.test_parsing import CARD
from al_results.events import EventBuffer


class BrowserStub:
    calls = []
    failure = None
    closed = False
    stop_after = None

    def fetch(self, nic, config, stop_event, skip_event, captcha_ready):
        self.calls.append(nic)
        captcha_ready()
        if self.failure:
            raise self.failure
        if self.stop_after and len(self.calls) >= self.stop_after:
            stop_event.set()
        return f'NIC Number: {nic}\n' + CARD + 'Accounting B\n'

    def close(self):
        type(self).closed = True


class CollectorTests(unittest.TestCase):
    def test_interrupted_retry_keeps_original_rows_and_readable_review_grades(self):
        from dataclasses import replace
        self.config = replace(self.config, retry_statuses=frozenset({'Review', 'Error'}))
        store = CheckpointStore.open(self.book, self.config)
        store.save(RowResult(0, 'Review', {'subject:20': 'A'}, 'Incomplete card.'))
        store.save(RowResult(1, 'Error', {}, 'Timed out'))
        with patch.object(BrowserStub, 'fetch', side_effect=[TimeoutException(), StopRequested()]):
            self.run_worker(store)
        reader = CheckpointStore.open(self.book, self.config)
        self.addCleanup(reader.close)
        first, second = reader.results()
        self.assertEqual((first.status, first.values['subject:20']), ('Review', 'A'))
        self.assertEqual((second.status, second.note), ('Error', 'Timed out'))
        self.assertEqual(reader.pending_positions(), [2])
        self.assertEqual(self.events[-1].payload['processed'], 2)

    def test_normalized_duplicate_nics_share_lookup_and_resume_from_success(self):
        self.book = InputWorkbook(self.book.path, 'hash', 'First', ('NIC',),
                                  (('900000000V',), ('200000000001',), ('900 000 000-v',)))
        self.run_worker()
        self.assertEqual(BrowserStub.calls, ['900000000V', '200000000001'])
        store = CheckpointStore.open(self.book, self.config)
        self.assertEqual([r.values['subject:20'] for r in store.results()], ['A', 'A', 'A'])
        store.discard()
        store = CheckpointStore.open(self.book, self.config)
        store.save(RowResult(2, 'Completed', {'subject:20': 'B'}))
        BrowserStub.calls.clear()
        self.run_worker(store)
        self.assertEqual(BrowserStub.calls, ['200000000001'])
        reader = CheckpointStore.open(self.book, self.config)
        self.addCleanup(reader.close)
        self.assertEqual([r.values['subject:20'] for r in reader.results()], ['B', 'A', 'B'])
        self.assertEqual(self.events[-1].payload['processed'], 3)

    def test_manual_identity_checks_and_transient_notice(self):
        from al_results.collector import SiteNoResults
        complete = CARD + 'Accounting B\n'
        for card, status, expected in [
                ('NIC: 200000000001\n' + complete, 'Error', None),
                ('NIC: 900000000V\n' + complete.replace('2025', '2024'), 'Error', None),
                (complete, 'Review', 'A'),
                ('NIC Number\n900000000v\n' + complete, 'Completed', 'A'),
                (SiteNoResults("Site returned 'Sorry for the inconvenience'"), 'Error', None)]:
            with self.subTest(status=status, card=card):
                with patch.object(BrowserStub, 'fetch', side_effect=[card, complete]):
                    self.run_worker()
                store = CheckpointStore.open(self.book, self.config)
                row = store.results()[0]
                store.discard()
                self.assertEqual(row.status, status)
                self.assertEqual(row.values.get('subject:20'), expected)
                if status != 'Completed':
                    self.assertTrue(row.note)

    def test_closed_browser_keeps_current_row_pending_and_stops_cleanly(self):
        for error in (InvalidSessionIdException('session deleted'), NoSuchWindowException('target window already closed'),
                      WebDriverException('disconnected: not connected to DevTools')):
            with self.subTest(error=type(error).__name__):
                self.events.clear()
                store = CheckpointStore.open(self.book, self.config)
                store.save(RowResult(0, 'Completed', {'subject:20': 'B'}))
                BrowserStub.failure = error
                self.run_worker(store)
                self.assertEqual(self.events[-1].kind, 'stopped')
                self.assertEqual(self.events[-1].payload['reason'], 'browser_closed')
                self.assertEqual(self.events[-1].payload['processed'], 1)
                reader = CheckpointStore.open(self.book, self.config)
                self.assertEqual(reader.pending_positions(), [1, 2])
                self.assertEqual(reader.results()[0].values['subject:20'], 'B')
                reader.discard()
                self.assertTrue(BrowserStub.closed)

    def test_webdriver_error_during_stop_is_not_reported_as_fatal(self):
        def fetch(*args):
            self.stop.set()
            raise WebDriverException('Browser command failed while stop was requested')
        with patch.object(BrowserStub, 'fetch', side_effect=fetch):
            self.run_worker()
        self.assertEqual(self.events[-1].kind, 'stopped')
        self.assertEqual(self.events[-1].payload['processed'], 0)

    def test_unrelated_webdriver_error_stays_fatal_without_native_stack_dump(self):
        BrowserStub.failure = WebDriverException('A genuine browser problem', stacktrace=['Native stack detail'])
        self.run_worker()
        self.assertEqual(self.events[-1].kind, 'fatal')
        self.assertEqual(self.events[-1].payload['error'], 'A genuine browser problem')

    def test_timeout_racing_with_stop_keeps_the_student_pending(self):
        def fetch(*args):
            self.stop.set()
            raise TimeoutException('Wait ended during Stop')
        with patch.object(BrowserStub, 'fetch', side_effect=fetch):
            self.run_worker()
        self.assertEqual(self.events[-1].kind, 'stopped')
        self.assertEqual(self.events[-1].payload['processed'], 0)
        reader = CheckpointStore.open(self.book, self.config)
        self.assertEqual(reader.pending_positions(), [0, 1, 2]); reader.close()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path_patch = patch('al_results.checkpoints.checkpoint_path', return_value=self.root / 'current.sqlite3')
        self.path_patch.start(); self.addCleanup(self.path_patch.stop)
        self.browser_patch = patch('al_results.collector.BrowserSession', BrowserStub)
        self.browser_patch.start(); self.addCleanup(self.browser_patch.stop)
        BrowserStub.calls = []; BrowserStub.failure = None; BrowserStub.closed = False; BrowserStub.stop_after = None
        self.book = InputWorkbook(self.root / 'a.xlsx', 'hash', 'First', ('NIC',),
                                  (('900000000V',), ('200000000001',), ('bad',)))
        self.config = RunConfig(self.book.path, ('20',), (), '2025', 1, self.root)
        self.stop = threading.Event(); self.skip = threading.Event(); self.events = []

    def run_worker(self, store=None):
        store = store or CheckpointStore.open(self.book, self.config)
        collect(self.config, self.book, store, self.events.append, self.stop, self.skip)
        return store

    def test_pending_only_and_commit_before_progress(self):
        store = CheckpointStore.open(self.book, self.config)
        store.save(RowResult(0, 'Completed', {'subject:20': 'B'}))
        def emit(event):
            if event.kind == 'progress':
                reader = CheckpointStore.open(self.book, self.config)
                self.assertEqual(len(reader.results()), event.payload['processed']); reader.close()
            self.events.append(event)
        collect(self.config, self.book, store, emit, self.stop, self.skip)
        self.assertEqual(BrowserStub.calls, ['200000000001'])
        reader = CheckpointStore.open(self.book, self.config)
        self.assertEqual([r.status for r in reader.results()], ['Completed', 'Completed', 'Skipped'])
        self.assertEqual(reader.results()[0].values['subject:20'], 'B'); reader.close()
        self.assertTrue(store.closed); self.assertTrue(BrowserStub.closed)
        self.assertEqual(self.events[-1].kind, 'finished')

    def test_timeout_and_skip_are_recorded(self):
        for error, status in [(TimeoutException('captcha timeout'), 'Error'), (SkipCurrentRow('Skipped'), 'Skipped')]:
            with self.subTest(status=status):
                BrowserStub.failure = error
                self.run_worker()
                reader = CheckpointStore.open(self.book, self.config)
                self.assertEqual(reader.results()[0].status, status); reader.discard()

    def test_stop_preserves_committed_rows(self):
        BrowserStub.stop_after = 1
        self.run_worker()
        reader = CheckpointStore.open(self.book, self.config)
        self.assertEqual(reader.pending_positions(), [1, 2]); reader.close()
        self.assertEqual(self.events[-1].kind, 'stopped')

    def test_navigation_and_database_failure_close_resources(self):
        BrowserStub.failure = RuntimeError('Site form unavailable')
        self.run_worker()
        self.assertEqual(self.events[-1].kind, 'fatal')
        self.assertTrue(BrowserStub.closed)
        BrowserStub.failure = None
        store = CheckpointStore.open(self.book, self.config)
        with patch.object(store, 'save', side_effect=OSError('Disk full')):
            self.run_worker(store)
        self.assertEqual(self.events[-1].kind, 'fatal')
        self.assertNotIn('progress', [event.kind for event in self.events])
        self.assertTrue(store.closed)

    def test_stop_before_form_navigation(self):
        self.stop.set()
        with self.assertRaises(StopRequested):
            open_search_form(None, '2025', self.stop, self.skip)

    def test_1000_rows_bounded_handoff_and_no_automatic_export(self):
        self.book = InputWorkbook(self.book.path, 'large', 'First',
                                  ('NIC',), tuple((f'20000000{i:04}',) for i in range(1000)))
        buffer = EventBuffer()
        start = time.perf_counter()
        tracemalloc.start()
        store = CheckpointStore.open(self.book, self.config)
        with patch('al_results.excel_io.export_results', side_effect=AssertionError('Unexpected export')):
            collect(self.config, self.book, store, buffer.put, self.stop, self.skip)
        _, peak = tracemalloc.get_traced_memory(); tracemalloc.stop()
        events = buffer.drain()
        self.assertLessEqual(len(events), 503)
        self.assertEqual(events[-1].kind, 'finished')
        self.assertEqual(events[-1].payload['processed'], 1000)
        self.assertEqual(events[-1].payload['completed'], 1000)
        reader = CheckpointStore.open(self.book, self.config)
        self.assertEqual(len(reader.results()), 1000); reader.close()
        print(f'\nSynthetic 1000-row parse/checkpoint: {time.perf_counter()-start:.2f}s, traced peak {peak/1024/1024:.2f} MiB')
