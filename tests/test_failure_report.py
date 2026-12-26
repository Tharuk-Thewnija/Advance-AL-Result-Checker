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
from unittest.mock import patch

from al_results.failure_report import capture_failures, record_failure, record_result_error
from al_results.models import WorkerEvent
from al_results.nonecap.budget import Budget
from al_results.nonecap.client import Client, ServiceError
from al_results.nonecap.solver import Solver
from al_results.result_error import result_error_details


class FailureReportTests(unittest.TestCase):
    def test_results_failures_preserve_cause_charge_and_row_without_retry(self):
        from http.client import IncompleteRead
        from types import SimpleNamespace
        from al_results import collector as core
        from al_results.nonecap.collector import AutomaticCollector
        from al_results.nonecap.direct import DirectSession

        cases = [
            (TimeoutError(), 'timeout'),
            (urllib.error.URLError(socket.gaierror()), 'dns_error'),
            (ssl.SSLError('private-url'), 'tls_error'),
            (ConnectionResetError(), 'connection_reset'),
            (ConnectionRefusedError(), 'connection_refused'),
            (IncompleteRead(b'private-body'), 'incomplete_response'),
            ((429, b'{"message":"No records found"}'), 'rate_limited'),
            ((503, b'<html>private-body'), 'server_error'),
            ((404, b''), 'empty_response'),
            ((404, b'<html>private-body'), 'html_response'),
            ((404, b'{"message":"Sorry for the inconvenience"}'), 'unconfirmed_lookup'),
            ((404, b'{"message":"Verification service unavailable"}'), 'unconfirmed_lookup'),
            ((400, b'{"error":{"message":"CAPTCHA verification failed"}}'), 'captcha'),
            ((200, b'{"year":'), 'invalid_json'),
            ((200, b'[]'), 'invalid_shape'),
            ((200, b'{"year":2025,"nic":"private-nic"}'), 'nic_mismatch'),
            ((200, b'{"studentInfo":[{"param":"Year","value":2024}]}'), 'year_mismatch'),
            ((200, b'{"year":[2025],"message":"No records found"}'), 'invalid_shape'),
            ((200, b'{"year":2025,"studentInfo":false}'), 'invalid_shape'),
            ((404, b'{"message":"Invalid session token"}'), 'unconfirmed_lookup'),
            ((200, b'{"subjectResults":[]}'), 'missing_year'),
            ((200, b'{"year":2025,"subjectResults":{}}'), 'invalid_shape'),
            ((200, b'{"year":2025,"message":"No records found. Server error."}'), 'unconfirmed_lookup'),
            ((200, b'{"year":2025,"message":"No records found","subjectResults":[{}]}'), 'conflicting_response'),
        ]
        config = SimpleNamespace(captcha_timeout=60, exam_year='2025')
        with capture_failures(self.events.append) as emit:
            for i, (reply, expected) in enumerate(cases):
                with self.subTest(expected=expected):
                    emit(WorkerEvent('current', {'position': i, 'worker': 2}))
                    owner = AutomaticCollector(lambda data: None)
                    solver = SimpleNamespace(client=SimpleNamespace(), last_charge=11,
                                             solve=lambda *a, **kw: 'private-token')
                    with patch('al_results.nonecap.direct.http_get', side_effect=[reply]) as request:
                        session = DirectSession(owner, core, solver, emit, 'Worker 2')
                        with self.assertRaises(core.StopRequested):
                            session.fetch('200000000000', config, threading.Event(), threading.Event())
                        self.assertEqual(request.call_count, 1)
                    self.assertTrue(owner.pause.is_set())
                    self.assertIn('11 credits', owner.pause_reason)
                    self.assertNotIn('private-', owner.pause_reason)
                    failure = self.rows()[-1]
                    self.assertEqual(failure['code'], expected)
                    self.assertEqual((failure['row'], failure['worker'], failure['credits_charged']),
                                     (i + 1, 2, 11))
                    self.assertEqual((failure['source'], failure['action']), ('results', 'pause'))
                    self.assertGreaterEqual(failure['elapsed_ms'], 0)

    def test_provider_http_codes_are_classified_without_echoing_unknown_fields(self):
        with capture_failures(self.events.append) as emit, patch('urllib.request.build_opener') as opener:
            for i, (status, code) in enumerate([(401, 'unauthorized'), (429, 'rate_limited'),
                                                 (503, 'server_error'), (418, 'http_error')]):
                emit(WorkerEvent('current', {'position': i}))
                opener.return_value.open.side_effect = urllib.error.HTTPError(
                    'private-url', status, 'private-body', {}, io.BytesIO(b'{"error":{"code":"private-token"}}'))
                with self.assertRaises(ServiceError) as caught:
                    Client(self.key).balance()
                self.assertNotIn('private-', str(caught.exception))
                self.assertEqual(self.rows()[-1]['code'], code)
                self.assertEqual(self.rows()[-1]['source'], 'nonecap')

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

    def test_result_error_fields_and_plain_text_keep_the_server_wording(self):
        message = 'Sorry for the inconvenience, Please try again!'
        for key in ('errMsge', 'errMsg', 'error', 'message', 'errorMessage', 'detail'):
            with self.subTest(key=key):
                raw = json.dumps({key: message}).encode()
                self.assertEqual(result_error_details(raw), ('json', {key: message}))
        self.assertEqual(result_error_details(message.encode()), ('text', {'text': message}))
        self.assertEqual(result_error_details(json.dumps(message).encode()), ('json', {'text': message}))
        self.assertEqual(result_error_details(b'Sorry for the inconvenience,Please\r\ntry again.'),
                         ('text', {'text': 'Sorry for the inconvenience,Please try again.'}))
        self.assertEqual(result_error_details(b'{"error":"NO_RESULTS_FOUND"}'),
                         ('json', {'error': 'NO_RESULTS_FOUND'}))
        raw = json.dumps({'error': {'message': 'Not Found', 'path': 'private-url'},
                          'message': message, 'errMsg': ''}).encode()
        self.assertEqual(result_error_details(raw), ('json', {'message': message, 'error.message': 'Not Found'}))

    def test_result_messages_redact_echoed_private_values_and_bound_output(self):
        raw = json.dumps({
            'message': 'No results found for NIC 900000000V Alice Sample\n200000000001 '
                       + self.key + ' https://example.test/?nic=private-nic&token=private-token',
            'error': {'description': 'Please try again. ' * 100},
            'studentInfo': [{'value': 'private-body'}], 'name': 'Alice Sample',
            'subjectResults': [{'subjectResult': 'Physics B'}],
        }).encode()
        with capture_failures(self.events.append) as emit:
            emit(WorkerEvent('current', {'position': 24, 'worker': 4}))
            detail = record_result_error('unavailable', raw, http_status=404, elapsed_ms=231)
        failure, = self.rows()
        self.assertEqual(failure['api_messages']['message'], 'No results found for NIC [redacted]')
        self.assertLessEqual(len(failure['api_messages']['error.description']), 200)
        self.assertEqual(failure['elapsed_ms'], 231)
        self.assertIn('Row 25', detail)
        visible = detail + str(self.events) + str(failure)
        for private in ('900000000V', '200000000001', 'Alice', 'Sample', 'Physics', 'example.test',
                        self.key, 'private-nic', 'private-body', 'private-token'):
            self.assertNotIn(private, visible)

    def test_public_lookup_labels_are_visible_but_identifiers_stay_private(self):
        raw = b'{"errMsge":"Invalid Index/NIC Number. Please check your N.I.C. number and try again."}'
        self.assertEqual(result_error_details(raw)[1], json.loads(raw))
        raw = b'{"errMsge":"Invalid Index/200000000001 Number. NIC/900000000V"}'
        self.assertEqual(result_error_details(raw)[1]['errMsge'], 'Invalid [redacted] Number. [redacted]')

    def test_404_without_message_never_invents_a_site_notice(self):
        for raw, expected in [(b' ', 'empty'), (b'<html>private-body</html>', 'html'),
                              (b'{"message":"private-body', 'invalid_json'), (b'\xff\x00', 'unreadable'),
                              (b'{"name":"private-body","error":true}', 'json')]:
            with self.subTest(expected=expected):
                self.assertEqual(result_error_details(raw), (expected, {}))
                detail = record_result_error('unavailable', raw, http_status=404, elapsed_ms=250)
                self.assertIn('HTTP 404', detail)
                self.assertNotIn('private-body', detail)
                self.assertNotIn('Sorry', detail)

    def test_simultaneous_result_errors_keep_their_own_row_and_message(self):
        messages = ('No results found', 'Invalid NIC', 'Not Found', 'Please try again', 'Service unavailable')
        barrier = threading.Barrier(5)
        with capture_failures(self.events.append) as emit:
            def worker(n):
                emit(WorkerEvent('current', {'position': 24+n, 'worker': n+1}))
                barrier.wait(timeout=5)
                raw = json.dumps({'message': messages[n]}).encode()
                record_result_error('unavailable', raw, http_status=404, elapsed_ms=210)
            with ThreadPoolExecutor(max_workers=5) as pool:
                list(pool.map(worker, range(5)))
        self.assertCountEqual([(r['worker'], r['row'], r['api_messages']['message']) for r in self.rows()],
                              [(n+1, n+25, text) for n, text in enumerate(messages)])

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
        self.assertEqual(rows[-1]['action'], 'finished')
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
        from qt_app.backend import Bridge

        app = QApplication.instance() or QApplication([])
        book = self.root / 'fictional.xlsx'
        pd.DataFrame({'NIC': [f'00000000{i:04}' for i in range(100)]}).to_excel(book, index=False)
        bridge = Bridge()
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
            self.assertEqual(bridge.progressState, 'Paused')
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
