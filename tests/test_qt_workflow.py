"""Real Excel/SQLite/collector integration; only the network browser is substituted."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import pandas as pd
from PySide6.QtWidgets import QApplication
from al_results.collector import StopRequested, SkipCurrentRow
from tests.test_parsing import CARD
from qt_app.backend import Bridge
from qt_app.storage import qt_data_root, configure_storage
from al_results.models import WorkerEvent
from selenium.common.exceptions import InvalidSessionIdException


def api_reply(nic, token, year):
    return 200, json.dumps(dict(nic=nic, year=year, name=f'STUDENT {nic}', subjectResults=[
        dict(subjectName='ICT', subjectResult='A'),
        dict(subjectName='Physics', subjectResult='B'),
        dict(subjectName='Chemistry', subjectResult='C')])).encode()


class Browser:
    stop_after = None
    calls = []
    wait_for_stop = False
    wait_for_skip = False

    def fetch(self, nic, config, stop, skip, captcha_ready):
        type(self).calls.append(nic)
        captcha_ready()
        if self.wait_for_skip and len(self.calls) == 1:
            while not skip.wait(.01):
                if stop.is_set():
                    raise StopRequested()
            skip.clear()
            raise SkipCurrentRow('Skipped from Qt')
        if self.wait_for_stop:
            while not stop.wait(.01):
                pass
            raise StopRequested()
        if self.stop_after and len(self.calls) >= self.stop_after:
            stop.set()
        return f'NIC Number: {nic}\n' + CARD.replace('2025', config.exam_year) + 'Accounting B\n'

    def close(self):
        pass


class WorkflowTests(unittest.TestCase):
    def test_blank_nics_are_skipped_locally_and_distinguished_in_excel(self):
        pd.DataFrame({'NIC': [None, '  ', '-', '123', '900000000V'],
                      'Row': range(5)}).to_excel(self.path, index=False)
        self.start()
        self.assertEqual(Browser.calls, ['900000000V'])
        self.assertEqual((self.bridge.completed, self.bridge.skipped), (1, 4))
        self.bridge.exportResults()
        self.pump()
        output = pd.read_excel(self.bridge.lastOutput, keep_default_na=False)
        self.assertEqual(output['Scrape Notes'].tolist()[:4],
                         ['Blank NIC', 'Blank NIC', 'Invalid NIC format', 'Invalid NIC format'])
        self.assertEqual(output['Scrape Status'].tolist()[:4], ['Skipped'] * 4)

    def test_fresh_batches_reset_attempts_charges_and_receipts_after_limits(self):
        from tests.nonecap.test_solver import FakeClient
        client = FakeClient()
        self.bridge.client_factory = lambda key: client
        self.bridge.captchaMode = 'Automatic'
        self.bridge.maxAttempts = '1'
        self.bridge.creditLimit = '2'
        pd.DataFrame({'NIC': ['900000000V']}).to_excel(self.path, index=False)
        with patch('al_results.nonecap.direct.http_get', api_reply):
            self.start()
            self.assertEqual(self.bridge.completed, 1)
            self.assertEqual((client.creates, self.bridge.budget.spent), (1, 2))
            second = self.root / 'second.xlsx'
            pd.DataFrame({'NIC': ['200000000001']}).to_excel(second, index=False)
            self.bridge.filePath = str(second)
            self.start()
            self.assertTrue(self.bridge.decisionMismatch, self.bridge.status)
            self.bridge.decide('cancel')
            self.assertEqual((self.bridge.budget.attempts, self.bridge.budget.spent), (1, 2))
            self.start()
            with patch.object(Path, 'rename', side_effect=PermissionError('Archive locked')):
                self.bridge.decide('restart')
                self.pump()
            self.assertEqual((client.creates, self.bridge.budget.attempts, self.bridge.budget.spent), (1, 1, 2))
            for expected in (2, 3):
                self.start()
                self.assertTrue(self.bridge.needsDecision)
                self.bridge.decide('restart')
                self.pump()
                self.assertEqual((client.creates, self.bridge.completed), (expected, 1))
                self.assertEqual((self.bridge.budget.attempts, self.bridge.budget.spent), (1, 2))
                self.assertIn('1 / 1 attempts', self.bridge.usageText)
                self.assertIn('2 / 2 credits', self.bridge.usageText)

    def test_resume_keeps_attempts_even_after_pausing_before_first_save(self):
        from tests.nonecap.test_solver import FakeClient
        client = FakeClient()
        self.bridge.client_factory = lambda key: client
        self.bridge.captchaMode = 'Automatic'
        self.bridge.maxAttempts = '1'
        with patch('al_results.nonecap.direct.http_get', side_effect=TimeoutError) as get:
            self.start()
            self.assertEqual((self.bridge.processed, client.creates), (0, 1))
            self.start()
            self.assertEqual((self.bridge.processed, client.creates, get.call_count), (0, 1, 1))
            self.assertEqual(self.bridge.progressState, 'Paused')
            self.assertEqual((self.bridge.budget.attempts, self.bridge.budget.spent), (1, 2))

    def test_resume_of_partial_batch_keeps_charges_until_limits_are_raised(self):
        from tests.nonecap.test_solver import FakeClient
        client = FakeClient()
        self.bridge.client_factory = lambda key: client
        self.bridge.captchaMode = 'Automatic'
        self.bridge.creditLimit = '2'
        with patch('al_results.nonecap.direct.http_get', api_reply):
            self.start()
            self.assertEqual((client.creates, self.bridge.completed), (1, 1))
            self.start()
            self.assertTrue(self.bridge.needsDecision)
            self.bridge.decide('resume')
            self.pump()
            self.assertEqual(self.bridge.progressState, 'Paused')
            self.assertEqual((client.creates, self.bridge.budget.spent), (1, 2))
            self.bridge.creditLimit = '4'
            client.response['id'] = 'solve_second'
            self.start()
            self.bridge.decide('resume')
            self.pump()
            self.assertEqual((client.creates, self.bridge.completed), (2, 2))
            self.assertEqual((self.bridge.budget.attempts, self.bridge.budget.spent), (2, 4))

    def test_results_connection_reset_shows_cause_and_keeps_saved_work(self):
        from types import SimpleNamespace
        self.bridge.client_factory = lambda key: SimpleNamespace()
        self.bridge.captchaMode = 'Automatic'
        self.bridge.workerCount = '1'
        replies = [api_reply('900000000V', 'offline', '2025'), ConnectionResetError('private-url')]
        with patch('al_results.nonecap.solver.Solver.solve', return_value='offline') as solve, \
                patch('al_results.nonecap.direct.http_get', side_effect=replies):
            self.start()
        self.assertEqual((self.bridge.completed, self.bridge.processed, solve.call_count), (1, 1, 2))
        self.assertEqual(self.bridge.progressState, 'Paused')
        self.assertIn('Connection reset', self.bridge.status)
        self.assertNotIn('timed out', self.bridge.status)
        self.assertNotIn('private-url', self.bridge.status + self.bridge.logText)
        self.bridge.exportResults()
        self.pump()
        self.assertEqual(pd.read_excel(self.bridge.lastOutput)['Scrape Status'].tolist(), ['Completed', 'Pending'])

    def test_expired_solve_has_one_failure_with_confirmed_charge(self):
        from tests.nonecap.test_solver import FakeClient
        client = FakeClient()
        client.response.update(status='expired', credits_charged=2)
        self.bridge.client_factory = lambda key: client
        self.bridge.captchaMode = 'Automatic'
        self.bridge.workerCount = '1'
        with patch('al_results.nonecap.direct.http_get', side_effect=AssertionError('No usable token')):
            self.start()
        self.assertEqual((client.creates, self.bridge.processed), (1, 0))
        self.assertIn('expired', self.bridge.status)
        self.assertIn('2 credits', self.bridge.status)
        report, = self.root.rglob('failure-*.jsonl')
        failure, end = [json.loads(line) for line in report.read_text(encoding='utf-8').splitlines()]
        self.assertEqual((failure['code'], failure['credits_charged']), ('expired', 2))
        self.assertEqual(end['action'], 'pause')

    def test_uncertain_solve_charge_blocks_next_run_even_after_raising_limit(self):
        from tests.nonecap.test_solver import FakeClient
        client = FakeClient()
        client.response.pop('credits_charged')
        self.bridge.client_factory = lambda key: client
        self.bridge.captchaMode = 'Automatic'
        self.bridge.workerCount = '1'
        self.start()
        self.assertTrue(self.bridge.budget.blocked)
        self.assertEqual(self.bridge.progressState, 'Paused')
        self.bridge.creditLimit = '100'
        self.start()
        self.assertEqual((client.creates, self.bridge.processed), (1, 0))
        report, = self.root.rglob('failure-*.jsonl')
        rows = [json.loads(line) for line in report.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(rows[-1]['action'], 'block')
        self.assertNotIn('credits_charged', rows[-2])

        # Starting a different workbook manually cannot clear the billing stop.
        self.bridge.captchaMode = 'Manual'
        pd.DataFrame({'NIC': ['900000001V']}).to_excel(self.path, index=False)
        self.start()
        self.assertTrue(self.bridge.decisionMismatch)
        self.bridge.decide('restart')
        self.pump()
        self.assertEqual(self.bridge.completed, 1)
        self.bridge.captchaMode = 'Automatic'
        self.start()
        self.assertTrue(self.bridge.budget.blocked)
        self.assertFalse(self.bridge.needsDecision)
        self.assertEqual(client.creates, 1)

    def test_invalid_number_404s_are_saved_skips_and_other_rows_continue(self):
        from types import SimpleNamespace

        local_invalid = {1, 6, 12, 13, 19, 22, 39, 42, 54, 60, 72}
        nics = ['invalid' if i in local_invalid else f'20000000{i:04}' for i in range(1, 101)]
        pd.DataFrame({'NIC': nics}).to_excel(self.path, index=False)
        rejected = {nics[24], nics[40]}
        requested = []

        def get(nic, token, year):
            requested.append(nic)
            if nic in rejected:
                return 404, json.dumps(dict(
                    errMsge='Invalid Index/NIC Number. Please check your index/NIC number and try again.',
                    year=None, nic=None, name=None, indexNo=None, studentInfo=[], subjectResults=[])).encode()
            return api_reply(nic, token, year)

        self.bridge.client_factory = lambda key: SimpleNamespace()
        self.bridge.captchaMode = 'Automatic'
        self.bridge.workerCount = '5'
        with patch('al_results.nonecap.solver.Solver.solve', return_value='offline') as solve, \
                patch('al_results.nonecap.direct.http_get', get):
            self.start()
            self.assertEqual((self.bridge.processed, self.bridge.completed, self.bridge.skipped,
                              self.bridge.failed), (100, 87, 13, 0), self.bridge.status)
            self.assertNotIn('collection paused', self.bridge.logText)
            self.assertNotIn('Failure report:', self.bridge.logText)
            self.start()
            self.assertEqual(self.bridge.retryCounts['Skipped'], 2)
            self.bridge.decide('resume')
            self.pump()
            self.assertCountEqual(requested, [nic for nic in nics if nic != 'invalid'])
            self.assertEqual(solve.call_count, 89)
            self.bridge.exportResults()
            self.pump()
            output = pd.read_excel(self.bridge.lastOutput, keep_default_na=False)
            for position in (24, 40):
                self.assertEqual(output.loc[position, 'Scrape Status'], 'Skipped')
                self.assertEqual(output.loc[position, 'Scrape Notes'],
                                 'Results service reported Invalid Index/NIC Number (HTTP 404)')
                self.assertNotIn(nics[position], output.loc[position, 'Scrape Notes'])
            self.start()
            self.bridge.resumeWithRetries(False, False, True)
            self.pump()
            self.assertCountEqual(requested[89:], rejected)
            self.assertIn('Invalid Index/NIC Number (HTTP 404)', self.bridge.logText)
            self.assertNotIn('results API — invalid_number', self.bridge.logText)
            self.assertNotIn('Failure report:', self.bridge.logText)
            self.assertFalse(list(self.root.rglob('failure-*.jsonl')))

    def test_confirmed_no_result_is_excluded_from_a_later_service_failure_report(self):
        import io
        from types import SimpleNamespace
        import urllib.error

        self.bridge.client_factory = lambda key: SimpleNamespace()
        self.bridge.captchaMode = 'Automatic'
        self.bridge.workerCount = '1'
        with patch('al_results.nonecap.solver.Solver.solve', return_value='offline'), \
                patch('urllib.request.build_opener') as opener:
            opener.return_value.open.side_effect = [
                urllib.error.HTTPError('private-url', 404, 'Not Found', {},
                                       io.BytesIO(b'{"year":2025,"message":"No records found"}')),
                urllib.error.HTTPError('private-url', 503, 'Unavailable', {},
                                       io.BytesIO(b'{"message":"Service unavailable"}')),
            ]
            self.start()
        self.assertEqual((self.bridge.skipped, self.bridge.processed), (1, 1))
        self.assertEqual(self.bridge.progressState, 'Paused')
        self.assertIn('The results service has no result for this NIC.', self.bridge.logText)
        report, = self.root.rglob('failure-*.jsonl')
        failure, end = [json.loads(line) for line in report.read_text(encoding='utf-8').splitlines()]
        self.assertEqual((failure['row'], failure['http_status']), (2, 503))
        self.assertEqual(end['reason'], 'result_response')

    def test_automatic_404_reports_server_message_and_keeps_row_pending(self):
        import io
        from types import SimpleNamespace
        import urllib.error

        message = 'Sorry for the inconvenience, Please try again'
        payload = json.dumps({'errMsge': message, 'name': 'Private Student',
                              'nic': '900000000V', 'subjectResults': ['Physics A']}).encode()
        self.bridge.client_factory = lambda key: SimpleNamespace()
        self.bridge.captchaMode = 'Automatic'
        self.bridge.workerCount = '1'
        with patch('al_results.nonecap.solver.Solver.solve', return_value='private-token') as solve, \
                patch('urllib.request.build_opener') as opener:
            request = opener.return_value.open
            request.side_effect = urllib.error.HTTPError('private-url', 404, 'Not Found', {}, io.BytesIO(payload))
            self.start()
            self.assertEqual((solve.call_count, request.call_count), (1, 1))
        self.assertEqual(self.bridge.progressState, 'Paused')
        self.assertEqual((self.bridge.processed, self.bridge.skipped), (0, 0))
        self.assertIn(message, self.bridge.status)
        self.assertIn('pending', self.bridge.status.lower())
        self.assertNotIn('when the connection is available', self.bridge.status)
        line = next(line for line in self.bridge.logText.splitlines() if message in line)
        for value in ('Worker 1, row 1', 'HTTP 404', 'errMsge'):
            self.assertIn(value, line)
        report, = self.root.rglob('failure-*.jsonl')
        raw = report.read_text(encoding='utf-8')
        failure, end = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual((failure['row'], failure['worker'], failure['http_status']), (1, 1, 404))
        self.assertEqual(failure['api_messages'], {'errMsge': message})
        self.assertEqual(failure['response_type'], 'json')
        self.assertEqual(failure['outcome'], 'unavailable')
        self.assertEqual(end['reason'], 'result_response')
        for private in ('private-url', 'private-token', 'Private Student', 'Physics A', '900000000V'):
            self.assertNotIn(private, raw + self.bridge.logText + self.bridge.status)

    def test_automatic_progress_reports_waiting_workers_and_actual_saves(self):
        from types import SimpleNamespace
        gates = [threading.Event(), threading.Event()]

        from al_results.api_results import classify
        from al_results.nonecap.direct import DirectSession

        def fetch(session, nic, config, *args):
            index = int(nic.endswith('1'))
            session.solver.update(stage='results' if index else 'verifying')
            if not gates[index].wait(6):
                raise StopRequested()
            return classify(*api_reply(nic, 'offline', config.exam_year), nic, config.exam_year)[1]

        self.bridge.client_factory = lambda key: SimpleNamespace()
        self.bridge.captchaMode = 'Automatic'
        self.bridge.workerCount = '2'
        with patch.object(DirectSession, 'fetch', fetch):
            self.bridge.startCollection()
            try:
                self.pump(lambda: self.bridge.collecting and 'Worker' in self.bridge.currentStudent)
                self.assertIn('1 verifying', self.bridge.status)
                self.assertIn('1 fetching results', self.bridge.status)
                self.assertEqual(self.bridge.progressState, 'Running')
                self.pump(lambda: self.bridge.elapsedSeconds >= 1)
                self.assertEqual((self.bridge.progressRows, self.bridge.progressTotal), (0, 2))
                self.assertEqual(self.bridge.secondsSinceSave, -1)
                gates[0].set()
                self.pump(lambda: self.bridge.processed == 1)
                self.assertEqual(self.bridge.progressRows, 1)
                self.assertGreaterEqual(self.bridge.secondsSinceSave, 0)
                self.assertNotIn('verifying', self.bridge.status)
                self.assertIn('fetching results', self.bridge.status)
            finally:
                for gate in gates:
                    gate.set()
                self.pump()
        self.assertEqual((self.bridge.progressRows, self.bridge.progressTotal), (2, 2))
        self.assertEqual(self.bridge.progressState, 'Finished')

    def test_paused_and_error_states_never_report_ready(self):
        with patch.object(Browser, 'fetch', side_effect=RuntimeError('No response')):
            self.start()
        self.assertIn('No response', self.bridge.status)
        self.assertEqual(self.bridge.progressState, 'Error')
        Browser.stop_after = 1
        self.start()
        self.assertEqual(self.bridge.progressState, 'Stopped')
        self.assertEqual(self.bridge.progressRows, 1)

    def test_retry_choice_in_visible_dialog_is_opt_in_and_resets_each_time(self):
        from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject
        from qt_app.main import load_ui
        from selenium.common.exceptions import TimeoutException
        engine, window = load_ui(self.bridge)
        try:
            with patch.object(Browser, 'fetch', side_effect=TimeoutException()):
                self.start()
                self.start()
                self.app.processEvents()
                checkbox = window.findChild(QObject, 'retryErrors')
                button = window.findChild(QObject, 'resumeCollection')
                self.assertTrue(checkbox.property('visible'))
                self.assertFalse(checkbox.property('checked'))
                QMetaObject.invokeMethod(checkbox, 'click')
                QMetaObject.invokeMethod(button, 'click')
                self.pump()
                self.start()
                self.assertFalse(checkbox.property('checked'))
                QMetaObject.invokeMethod(checkbox, 'click')
            QMetaObject.invokeMethod(button, 'click')
            self.pump()
            self.assertEqual(self.bridge.completed, 2)
        finally:
            if self.bridge.needsDecision:
                self.bridge.decide('cancel')
            window.close()
            engine.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_resume_can_retry_errors_review_or_valid_skips_without_repeating_success(self):
        from selenium.common.exceptions import TimeoutException
        nics = ['900000000V', '200000000001', '200000000002', '200000000003', 'invalid']
        pd.DataFrame({'NIC': nics}).to_excel(self.path, index=False)
        valid = 'NIC: 900000000V\n' + CARD + 'Accounting S'
        cases = [valid, TimeoutException(), SkipCurrentRow('Skipped by user'), CARD]
        with patch.object(Browser, 'fetch', side_effect=cases):
            self.start()
        self.start()
        self.bridge.decide('resume')
        self.pump()
        self.assertEqual(Browser.calls, [])
        self.start()
        self.assertEqual(self.bridge.retryCounts, {'Error': 1, 'Review': 1, 'Skipped': 1})
        self.bridge.resumeWithRetries(True, False, False)
        self.assertEqual((self.bridge.progressRows, self.bridge.progressTotal), (0, 1))
        self.pump()
        self.assertEqual((self.bridge.progressRows, self.bridge.progressTotal), (1, 1))
        self.assertEqual(Browser.calls, [nics[1]])
        self.assertEqual((self.bridge.processed, self.bridge.completed, self.bridge.failed,
                          self.bridge.skipped, self.bridge.review), (5, 2, 0, 2, 1))
        self.start()
        self.bridge.resumeWithRetries(False, True, True)
        self.pump()
        self.assertEqual(Browser.calls, nics[1:4])
        self.bridge.exportResults()
        self.pump()
        output = pd.read_excel(self.bridge.lastOutput)
        self.assertEqual(output['Scrape Status'].tolist(), ['Completed'] * 4 + ['Skipped'])

    def test_five_workers_issue_one_lookup_per_distinct_nic_and_preserve_all_rows(self):
        from types import SimpleNamespace
        nics = ['900000000V', '200000000001', '900 000 000-v', '200000000002',
                '200000000001', '200000000003', '200000000004', 'invalid', '900000000V']
        pd.DataFrame({'NIC': nics, 'Row': range(9)}).to_excel(self.path, index=False)
        requested = []
        barrier = threading.Barrier(5)

        def get(nic, token, year):
            requested.append(nic)
            if len(requested) <= 5:
                barrier.wait(timeout=5)
            return api_reply(nic, token, year)

        self.bridge.client_factory = lambda key: SimpleNamespace()
        self.bridge.selectField('Candidate Name', True)
        self.bridge.captchaMode = 'Automatic'
        self.bridge.workerCount = '5'
        with patch('al_results.nonecap.solver.Solver.solve', return_value='offline'), \
                patch('al_results.nonecap.direct.http_get', get), \
                patch('al_results.parsing._read_card', side_effect=AssertionError('Unexpected text parsing')):
            self.start()
        self.assertCountEqual(requested, [nics[i] for i in (0, 1, 3, 5, 6)])
        self.assertEqual((self.bridge.processed, self.bridge.completed, self.bridge.skipped), (9, 8, 1))
        self.bridge.exportResults()
        self.pump()
        output = pd.read_excel(self.bridge.lastOutput, keep_default_na=False)
        self.assertEqual(output['NIC'].tolist(), nics)
        self.assertEqual(output['Row'].tolist(), list(range(9)))
        self.assertEqual(output['Candidate Name'].tolist(), [
            'STUDENT ' + nics[i] if i != 7 else '' for i in (0, 1, 0, 3, 1, 5, 6, 7, 0)])

    def test_single_automatic_worker_skip_during_result_request(self):
        from types import SimpleNamespace
        entered, release = threading.Event(), threading.Event()

        def get(nic, token, year):
            entered.set()
            if not release.wait(5):
                raise TimeoutError()
            return api_reply(nic, token, year)

        self.bridge.client_factory = lambda key: SimpleNamespace()
        self.bridge.captchaMode = 'Automatic'
        with patch('al_results.nonecap.solver.Solver.solve', return_value='offline'), \
                patch('al_results.nonecap.direct.http_get', get):
            self.bridge.startCollection()
            self.pump(entered.is_set)
            self.bridge.skipCurrent()
            release.set()
            self.pump()
        self.bridge.exportResults()
        self.pump()
        self.assertEqual(pd.read_excel(self.bridge.lastOutput)['Scrape Status'].tolist(),
                         ['Skipped', 'Completed'])

    def test_browser_closed_message_is_actionable_and_saved_results_can_resume(self):
        Browser.stop_after = 1
        self.start()
        Browser.stop_after = None
        self.start()
        with patch.object(Browser, 'fetch', side_effect=InvalidSessionIdException('session deleted', stacktrace=['Native stack detail'])):
            self.bridge.decide('resume'); self.pump()
        self.assertIn('Chrome was closed', self.bridge.status)
        self.assertNotIn('Native stack detail', self.bridge.logText)
        self.assertEqual(self.bridge.processed, 1)
        self.assertTrue(self.bridge.canExport)
        self.start(); self.bridge.decide('resume'); self.pump()
        self.assertEqual(self.bridge.completed, 2)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {'LOCALAPPDATA': str(self.root / 'data')})
        env.start(); self.addCleanup(env.stop)
        browser = patch('al_results.collector.BrowserSession', Browser)
        browser.start(); self.addCleanup(browser.stop)
        Browser.calls = []; Browser.stop_after = None; Browser.wait_for_stop = False; Browser.wait_for_skip = False
        self.path = self.root / 'students.xlsx'
        pd.DataFrame({'NIC': ['900000000V', '200000000001'],
                      'Student': ['Example A', 'Example B']}).to_excel(self.path, index=False)
        self.bridge = Bridge()
        self.bridge.filePath = str(self.path)
        self.bridge.outputFolder = str(self.root / 'out')
        self.addCleanup(self.cleanup_bridge)

    def cleanup_bridge(self):
        self.bridge.requestClose()
        self.pump(lambda: not self.bridge.running)
        self.bridge.timer.stop()
        self.bridge.deleteLater()
        self.app.processEvents()

    def pump(self, condition=None):
        condition = condition or (lambda: not self.bridge.running or self.bridge.needsDecision)
        deadline = time.monotonic() + 15
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents(); time.sleep(.005)
        self.app.processEvents()
        self.assertTrue(condition(), self.bridge.status)

    def start(self):
        self.bridge.startCollection(); self.pump()

    def test_auto_subjects_follow_each_card_and_export_with_original_mode(self):
        self.bridge.clearSubjects()
        self.bridge.autoSubjects = True
        self.bridge.selectField('Candidate Name', True)
        cards = ['NIC: 900000000V\n' + CARD + 'Accounting B\nGeneral English S\nCommon General Test 75',
                 'Name\nEXAMPLE B\nPhysics A\nChemistry C\nGeneral English B']
        with patch.object(Browser, 'fetch', side_effect=cards):
            self.start()
        self.assertEqual(self.bridge.completed, 1)
        self.assertEqual(self.bridge.review, 1)
        self.bridge.autoSubjects = False
        self.bridge.selectSubject('01', True)
        self.start()
        self.assertTrue(self.bridge.decisionMismatch)
        self.bridge.decide('cancel')
        self.bridge.exportResults(); self.pump()
        output = pd.read_excel(self.bridge.lastOutput, keep_default_na=False)
        self.assertEqual(output['Candidate Name'].tolist(), ['SAMPLE STUDENT', 'EXAMPLE B'])
        self.assertEqual(output.loc[0, 'Subject 1':'Grade 3'].tolist(),
                         ['Information & Communication Technology', 'A', 'Business Studies', 'C', 'Accounting', 'B'])
        self.assertEqual(output.loc[1, 'Subject 1':'Grade 3'].tolist(),
                         ['Physics', 'A', 'Chemistry', 'C', '', ''])
        self.assertIn('2 of 3', output.loc[1, 'Scrape Notes'])
        self.assertEqual(output['Scrape Status'].tolist(), ['Completed', 'Review'])
        self.bridge.autoSubjects = True
        self.start()
        self.assertTrue(self.bridge.needsDecision)
        self.assertFalse(self.bridge.decisionMismatch)
        self.bridge.decide('resume'); self.pump()
        self.assertEqual(Browser.calls, [])

    def test_selected_fields_export_and_input_is_unchanged(self):
        before = self.path.read_bytes()
        self.bridge.selectField('Candidate Name', True)
        self.start()
        self.assertEqual(self.bridge.completed, 2)
        # Editing the next run must not change the captured run being exported.
        self.bridge.clearSubjects(); self.bridge.selectSubject('01', True)
        self.bridge.filePath = str(self.root / 'another.xlsx')
        self.bridge.exportResults(); self.pump()
        output = pd.read_excel(self.bridge.lastOutput)
        self.assertEqual(output['Information & Communication Technology Result'].tolist(), ['A', 'A'])
        self.assertEqual(output['Candidate Name'].tolist(), ['SAMPLE STUDENT'] * 2)
        self.assertNotIn('District Rank', output.columns)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(self.bridge.canExport)  # Export again without recollecting.

    def test_missing_checkpoint_stops_export_and_can_be_restored(self):
        from al_results.checkpoints import checkpoint_path
        self.start()
        path = checkpoint_path()
        backup = path.with_suffix('.backup')
        self.assertTrue(path.resolve().is_relative_to(self.root.resolve()))
        path.rename(backup)
        self.bridge.exportResults(); self.pump()
        self.assertIn('checkpoint', self.bridge.status.lower())
        self.assertFalse(path.exists())
        self.assertFalse(self.bridge.lastOutput)
        backup.rename(path)
        self.bridge.exportResults(); self.pump()
        self.assertEqual(pd.read_excel(self.bridge.lastOutput)['Scrape Status'].tolist(), ['Completed'] * 2)

    def test_partial_export_resume_only_pending_rows(self):
        Browser.stop_after = 1
        self.start()
        self.assertEqual(self.bridge.processed, 1)
        self.bridge.exportResults(); self.pump()
        self.assertEqual(pd.read_excel(self.bridge.lastOutput)['Scrape Status'].tolist(), ['Completed', 'Pending'])
        Browser.stop_after = None
        self.start(); self.assertTrue(self.bridge.needsDecision)
        self.bridge.decide('resume'); self.pump()
        self.assertEqual(self.bridge.completed, 2)
        self.assertEqual(len(Browser.calls), 2)

    def test_manual_retry_resumes_original_checkpoint_without_provider(self):
        Browser.stop_after = 1
        self.start()
        self.assertTrue(self.bridge.canRetryPendingManually)
        self.bridge.captchaMode = 'Automatic'
        self.bridge.filePath = str(self.root / 'next-workbook.xlsx')
        Browser.stop_after = None
        with patch.object(self.bridge, 'client_factory', side_effect=AssertionError('Unexpected provider call')):
            self.bridge.retryPendingManually()
            self.pump()
        self.assertEqual(self.bridge.captchaMode, 'Manual')
        self.assertEqual(self.bridge.completed, 2)
        self.assertEqual(Browser.calls, ['900000000V', '200000000001'])
        self.assertFalse(self.bridge.canRetryPendingManually)

    def test_mismatch_cancel_preserves_saved_rows_and_restart_archives(self):
        self.start()
        self.bridge.examYear = '2024'
        self.start(); self.assertTrue(self.bridge.decisionMismatch)
        self.bridge.decide('cancel'); self.assertFalse(self.bridge.running)
        self.bridge.examYear = '2025'
        self.start(); self.assertFalse(self.bridge.decisionMismatch)
        self.bridge.decide('resume'); self.pump()
        self.assertEqual(len(Browser.calls), 2)
        self.bridge.examYear = '2024'
        self.start(); self.bridge.decide('restart'); self.pump()
        self.assertEqual(len(Browser.calls), 4)
        self.assertEqual(len(list((self.root / 'data' / 'ALResultsCollector').glob('archived-*.sqlite3'))), 1)

    def test_export_failure_keeps_recoverable_results(self):
        self.start()
        with patch('qt_app.backend.export_results', side_effect=PermissionError('Locked output')):
            self.bridge.exportResults(); self.pump()
        self.assertIn('Locked output', self.bridge.status)
        self.assertTrue(self.bridge.canExport)
        self.bridge.exportResults(); self.pump()
        self.assertTrue(Path(self.bridge.lastOutput).is_file())

    def test_invalid_configuration_and_bad_workbook_do_not_start_browser(self):
        self.bridge.captchaTimeout = 'bad'
        self.start(); self.assertIn('timeout', self.bridge.status.lower())
        self.bridge.captchaTimeout = '180'
        pd.DataFrame({'wrong': ['bad']}).to_excel(self.path, index=False)
        self.start(); self.assertIn('NIC', self.bridge.status)
        self.assertEqual(Browser.calls, [])

    def test_close_waits_for_worker_and_keeps_ui_event_loop_alive(self):
        Browser.wait_for_stop = True
        self.bridge.startCollection()
        self.pump(lambda: bool(Browser.calls))
        self.assertFalse(self.bridge.requestClose())
        self.assertTrue(self.bridge.running)
        self.pump(lambda: not self.bridge.running)
        self.assertTrue(self.bridge.requestClose())

    def test_skip_is_forwarded_and_settings_are_frozen_while_collecting(self):
        Browser.wait_for_skip = True
        self.bridge.startCollection()
        self.pump(lambda: bool(Browser.calls))
        self.bridge.examYear = '2024'
        self.assertEqual(self.bridge.examYear, '2025')
        self.bridge.autoSubjects = True
        self.assertFalse(self.bridge.autoSubjects)
        self.bridge.skipCurrent(); self.pump()
        self.assertEqual((self.bridge.completed, self.bridge.skipped), (1, 1))
        self.bridge.exportResults(); self.pump()
        self.assertEqual(pd.read_excel(self.bridge.lastOutput)['Scrape Status'].tolist(), ['Skipped', 'Completed'])

    def test_close_during_loading_never_starts_collection(self):
        from al_results.excel_io import load_workbook
        entered = threading.Event(); release = threading.Event()
        def delayed(path):
            entered.set(); release.wait(5)
            return load_workbook(path)
        with patch('qt_app.backend.load_workbook', side_effect=delayed):
            self.bridge.startCollection(); self.pump(entered.is_set)
            self.assertFalse(self.bridge.requestClose())
            release.set(); self.pump(lambda: not self.bridge.running)
        self.assertEqual(Browser.calls, [])

    def test_close_during_export_waits_for_atomic_file_write(self):
        from al_results.excel_io import export_results
        self.start()
        entered = threading.Event(); release = threading.Event()
        def delayed(*args):
            entered.set(); release.wait(5)
            return export_results(*args)
        with patch('qt_app.backend.export_results', side_effect=delayed):
            self.bridge.exportResults(); self.pump(entered.is_set)
            self.assertFalse(self.bridge.requestClose())
            release.set(); self.pump(lambda: not self.bridge.running)
        self.assertTrue(Path(self.bridge.lastOutput).is_file())

    def test_1001_rows_real_import_checkpoint_export(self):
        pd.DataFrame({'NIC': [f'20000000{i:04}' for i in range(1001)]}).to_excel(self.path, index=False)
        self.start(); self.assertEqual(self.bridge.completed, 1001)
        self.bridge.exportResults(); self.pump()
        self.assertEqual(len(pd.read_excel(self.bridge.lastOutput)), 1001)
        self.assertLessEqual(len(self.bridge.logText.splitlines()), 200)

    def test_log_burst_refreshes_the_view_once(self):
        notifications = []
        self.bridge.logChanged.connect(lambda: notifications.append(True))
        for i in range(1000):
            self.bridge.events.put(WorkerEvent('log', {'text': f'message {i}'}))
        self.pump(lambda: 'message 999' in self.bridge.logText)
        self.assertEqual(len(notifications), 1)
        self.assertEqual(len(self.bridge.logText.splitlines()), 200)

    def test_qt_storage_namespace_is_separate(self):
        self.assertEqual(qt_data_root(Path('base')), Path('base') / 'ALResultsCollectorQt')
        legacy = self.root / 'data' / 'ALResultsCollector'
        legacy.mkdir(parents=True)
        (legacy / 'current.sqlite3').write_bytes(b'Existing app checkpoint must stay untouched')
        (legacy / 'preferences.json').write_text('{"year":"2020"}')
        isolated = configure_storage()
        self.start()
        self.assertTrue((isolated / 'current.sqlite3').is_file())
        self.assertEqual((legacy / 'current.sqlite3').read_bytes(), b'Existing app checkpoint must stay untouched')
        self.assertEqual((legacy / 'preferences.json').read_text(), '{"year":"2020"}')


if __name__ == '__main__':
    unittest.main()
