"""Failure evidence from source runs, using only simulated network responses."""
import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import socket
import ssl
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest.mock import Mock, patch

from al_results.failure_report import capture_failures, record_failure
from al_results.models import WorkerEvent
from al_results.nonecap.budget import Budget
from al_results.nonecap.client import Client, ServiceError
from al_results.nonecap.solver import Solver


class FailureReportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        env = patch.dict(os.environ, {'LOCALAPPDATA': str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        self.events = []
        self.key = 'nc_live_' + 'x' * 32

    def rows(self):
        files = list(self.root.rglob('failure-*.jsonl'))
        self.assertEqual(len(files), 1)
        raw = files[0].read_text(encoding='utf-8')
        for sensitive in (self.key, 'private-nic', 'private-body', 'private-url', 'solve_private', 'private-token'):
            self.assertNotIn(sensitive, raw)
        return [json.loads(line) for line in raw.splitlines()]

    def test_five_workers_keep_each_error_in_its_own_row(self):
        with capture_failures(self.events.append) as emit, patch('urllib.request.build_opener') as opener:
            opener.return_value.open.side_effect = urllib.error.URLError(socket.gaierror(-1, 'private-body'))
            def worker(n):
                emit(WorkerEvent('current', {'position': 34+n, 'worker': n, 'nic': 'private-nic'}))
                with self.assertRaises(ServiceError):
                    Client(self.key).balance()
                record_failure('billing', 'billing_unconfirmed')
            with ThreadPoolExecutor(max_workers=5) as pool:
                list(pool.map(worker, range(1, 6)))
            self.assertEqual(opener.return_value.open.call_count, 5)
        rows = self.rows()
        self.assertEqual(len(rows), 10)
        self.assertEqual({(r['row'], r['worker']) for r in rows}, {(35+n, n) for n in range(1, 6)})
        for n in range(1, 6):
            events = [r for r in rows if r['worker'] == n]
            self.assertEqual([r['outcome'] for r in events], ['dns_error', 'billing_unconfirmed'])
            self.assertEqual(events[0]['operation'], 'balance check')
            self.assertGreaterEqual(events[0]['elapsed_ms'], 0)

    def run_status_case(self, second_timeout=False, late_result=False):
        # Exercise the actual transport wrapper, solver and batch reporter together.
        replies = iter([
            {'credits_balance': 50}, {'id': 'solve_private', 'status': 'pending'},
            None, None if second_timeout else {
                'id': 'solve_private', 'status': 'solved', 'credits_charged': 1, 'token': 'private-token'},
            {'id': 'solve_private', 'status': 'cancelled', 'credits_charged': 0},
        ])
        def transport(*args):
            response = next(replies)
            if response is None:
                raise ServiceError('network_error', outcome='timeout')
            return response

        solver = Solver(Client(self.key, transport=transport), Budget(), lambda update: None)
        with capture_failures(self.events.append) as emit:
            emit(WorkerEvent('current', {'position': 4, 'worker': 2, 'nic': 'private-nic'}))
            widget = {'sitekey': '00000000-0000-0000-0000-000000000001'}
            stop = threading.Event()
            with patch.object(stop, 'wait', return_value=False):
                if second_timeout:
                    with self.assertRaises(ServiceError):
                        solver.solve(widget, stop, threading.Event())
                else:
                    solver.solve(widget, stop, threading.Event())
            if late_result:
                record_failure('result wait', 'result_timeout', elapsed_ms=20031, wait_limit_s=20)
            reason = 'submission_timeout' if late_result else 'service_connection' if second_timeout else ''
            emit(WorkerEvent('stopped' if reason else 'finished', {'reason': reason, 'error': 'private-body'}))
        return self.rows()

    def test_recovered_check_keeps_the_original_error_and_final_outcome(self):
        rows = self.run_status_case()
        self.assertEqual([r['outcome'] for r in rows], ['timeout', 'retry', 'recovered', 'solve_received', 'finished'])
        self.assertEqual([e['operation'] for e in rows[0]['recent']], ['balance check', 'solve creation'])
        self.assertTrue(all(r['row'] == 5 and r['worker'] == 2 for r in rows[:-1]))
        self.assertGreaterEqual(rows[2]['elapsed_ms'], 0)
        self.assertEqual(rows[-1]['event'], 'batch_end')
        self.assertFalse(rows[-1]['reason'])

    def test_second_timeout_and_cancellation_are_distinct_from_one_recovered_timeout(self):
        rows = self.run_status_case(second_timeout=True)
        self.assertEqual([r['outcome'] for r in rows], ['timeout', 'retry', 'timeout', 'cancelled', 'stopped'])
        self.assertEqual(rows[-1]['reason'], 'service_connection')
        self.assertEqual(rows[-2]['operation'], 'cancellation')

    def test_recovered_timeout_does_not_hide_a_later_result_timeout(self):
        rows = self.run_status_case(late_result=True)
        self.assertEqual([r['outcome'] for r in rows if r.get('event') == 'failure'],
                         ['timeout', 'result_timeout'])
        self.assertEqual(rows[-2]['wait_limit_s'], 20)
        self.assertEqual(rows[-2]['elapsed_ms'], 20031)
        self.assertEqual(rows[-1]['reason'], 'submission_timeout')

    def test_unknown_terminal_reason_and_raw_error_cannot_escape(self):
        with capture_failures(self.events.append) as emit:
            emit(WorkerEvent('current', {'position': 0}))
            record_failure('private-url', 'private-body')
            emit(WorkerEvent('fatal', {'reason': 'private-nic', 'error': 'private-body'}))
        rows = self.rows()
        self.assertEqual(rows[-1].get('reason'), 'unknown')
        self.assertEqual(rows[0]['operation'], 'unknown')
        self.assertEqual(rows[0]['outcome'], 'unclassified')

    @unittest.skipUnless(os.name == 'nt', 'Windows system counters')
    def test_windows_load_is_sampled_for_the_affected_row(self):
        with capture_failures(self.events.append) as emit:
            emit(WorkerEvent('current', {'position': 0}))
            time.sleep(.1)
            record_failure('result wait', 'result_timeout')
        first = self.rows()[0]
        self.assertIn(first.get('system_ram_percent'), range(101))
        self.assertIn(first.get('system_cpu_percent'), range(101))
        self.assertGreaterEqual(first.get('row_elapsed_ms', 0), 80)

    def test_no_report_for_healthy_request_or_clean_batch_end(self):
        with capture_failures(self.events.append) as emit:
            emit(WorkerEvent('current', {'position': 0}))
            Client(self.key, transport=lambda *args: {'credits_balance': 50}).balance()
            emit(WorkerEvent('finished', {}))
        self.assertFalse(list(self.root.rglob('*.jsonl')))

    def test_reports_distinguish_http_socket_and_invalid_replies(self):
        with capture_failures(self.events.append) as emit, patch('urllib.request.build_opener') as opener:
            for i, failure in enumerate((TimeoutError(), ssl.SSLError(), ConnectionResetError(),
                    urllib.error.HTTPError('private-url', 503, 'private-body', {}, io.BytesIO(b'private-body')))):
                emit(WorkerEvent('current', {'position':i}))
                opener.return_value.open.side_effect = failure
                with self.assertRaises(ServiceError):
                    Client(self.key).balance()
            opener.return_value.open.side_effect = None
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'<private-body>'
            emit(WorkerEvent('current', {'position':4}))
            with self.assertRaises(ServiceError):
                Client(self.key).balance()
            emit(WorkerEvent('current', {'position':5}))
            record_failure('result wait', 'result_timeout', wait_limit_s=20)
        rows = self.rows()
        self.assertEqual([r['outcome'] for r in rows], ['timeout','tls_error','connection_reset','http_error','invalid_json','result_timeout'])
        self.assertEqual([r.get('http_status') for r in rows], [None,None,None,503,200,None])
        self.assertEqual(rows[-1]['wait_limit_s'], 20)

    def test_clean_run_creates_no_report_and_unwritable_report_preserves_error(self):
        with capture_failures(self.events.append) as emit:
            emit(WorkerEvent('current', {'position':0}))
        self.assertFalse(list(self.root.rglob('*.jsonl')))
        with capture_failures(self.events.append) as emit:
            emit(WorkerEvent('current', {'position':1}))
            with patch.object(Path, 'open', side_effect=PermissionError('private-body')):
                record_failure('unexpected-private-operation', 'private-body')
        self.assertTrue(any('could not be saved' in e.payload.get('text','') for e in self.events))
        record_failure('billing', 'billing_unconfirmed')
        self.assertFalse(list(self.root.rglob('*.jsonl')))

    def test_source_workflow_reports_five_simultaneous_failures_and_keeps_rows_pending(self):
        import pandas as pd
        from PySide6.QtWidgets import QApplication
        from al_results.nonecap.collector import private_core
        from qt_app.backend import Bridge

        app = QApplication.instance() or QApplication([])
        book = self.root / 'fictional.xlsx'
        pd.DataFrame({'NIC': [f'00000000{i:04}' for i in range(100)]}).to_excel(book, index=False)
        bridge = Bridge()
        core = private_core()
        class OfflineSession:
            def __init__(self):
                self.driver = Mock()
                self.driver.execute_script.return_value = {'sitekey': 'offline'}

            def fetch(self, nic, config, stop, skip, ready):
                ready()
                raise AssertionError('Continued after the connection failure')

            def close(self):
                pass

        core.BrowserSession = OfflineSession
        bridge._collector.core_factory = lambda: core
        bridge.filePath = str(book)
        bridge.outputFolder = str(self.root)
        bridge.captchaMode = 'Automatic'
        bridge.apiKey = self.key
        bridge.workerCount = '5'
        barrier = threading.Barrier(5)

        def unavailable(request, timeout):
            self.assertEqual(request.get_method(), 'GET')
            barrier.wait(timeout=5)
            raise urllib.error.URLError(TimeoutError('private-body'))

        try:
            with patch('urllib.request.build_opener') as opener:
                opener.return_value.open.side_effect = unavailable
                bridge.startCollection()
                deadline = time.monotonic() + 15
                while bridge.running and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(.005)
                app.processEvents()
                self.assertFalse(bridge.running, bridge.status)
                self.assertEqual(opener.return_value.open.call_count, 5)
            self.assertEqual((bridge.total, bridge.processed, bridge.failed), (100, 0, 0))
            self.assertIn('Failure report:', bridge.logText)
            *rows, end = self.rows()
            self.assertEqual(end.get('reason'), 'service_connection')
            self.assertEqual(len(rows), 5)
            self.assertEqual({r['row'] for r in rows}, set(range(1, 6)))
            self.assertEqual({r['worker'] for r in rows}, set(range(1, 6)))
            self.assertTrue(all(r['operation']=='balance check' and r['outcome']=='timeout' for r in rows))
        finally:
            bridge.requestClose()
            bridge.timer.stop()
            bridge.deleteLater()
