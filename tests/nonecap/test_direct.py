import json
import threading
import types
import unittest

from al_results import collector as core
from al_results.nonecap.collector import AutomaticCollector
from al_results.nonecap.direct import classify, DirectSession
from al_results.parsing import parse_results

NIC = '200000000000'


class DirectTests(unittest.TestCase):
    def test_404_rejecting_the_lookup_number_does_not_need_a_result_year(self):
        for label in ('Index/NIC', 'NIC/Index', 'N.I.C.', 'NIC', 'Index', 'ID', 'Index / NIC'):
            message = f'Invalid {label} Number.  Please check your {label.lower()} number and try again.'
            for extra in ({}, {'year': '2025', 'nic': NIC}):
                with self.subTest(label=label, extra=extra):
                    raw = json.dumps(dict(errMsge=message, **extra)).encode()
                    self.assertEqual(classify(404, raw, NIC, '2025'), ('invalid_number', None))

    def test_invalid_number_exception_does_not_hide_service_or_identity_errors(self):
        message = 'Invalid Index/NIC Number. Please check your Index/NIC number and try again.'
        for status, extra in [
                (500, {}), (429, {}), (403, {}), (200, {}),
                (404, {'nic': '200000000099'}), (404, {'examYear': '2024'}),
                (404, {'studentInfo': [{'param': 'Exam Year', 'value': '2024'}]}),
                (404, {'error': 'Service unavailable'}),
                (404, {'error': {'message': 'Service unavailable'}, 'year': '2025'}),
                (404, {'subjectResults': [{'subjectName': 'ICT', 'subjectResult': 'A'}]}),
                (404, {'errMsge': 'No records found'}),
                (404, {'errMsge': 'Invalid Index/NIC Number.'}),
                (404, {'errMsge': message.replace('Index/NIC', 'Transaction')}),
                (404, {'errMsge': message.replace('Index/NIC', 'Session')}),
                (404, {'errMsge': message.replace('Index/NIC', '[redacted]')})]:
            with self.subTest(status=status, extra=extra):
                raw = json.dumps(dict({'errMsge': message}, **extra)).encode()
                self.assertEqual(classify(status, raw, NIC, '2025'), ('unavailable', None))
        raw = json.dumps(dict(errMsge=message, error='CAPTCHA verification failed')).encode()
        self.assertEqual(classify(404, raw, NIC, '2025'), ('captcha', None))

    def test_float_zero_general_mark_and_malformed_subjects(self):
        data = dict(nic=NIC, year='2025', subjectResults=[dict(subjectName='Common General Test',
                                                              subjectResult=0.0)])
        kind, text = classify(200, json.dumps(data).encode(), NIC, '2025')
        self.assertEqual(parse_results(text, ('12',))['subject:12'], '0')
        data['subjectResults'] = 12
        self.assertEqual(classify(200, json.dumps(data).encode(), NIC, '2025'), ('unavailable', None))

    def test_unconfirmed_no_result_never_finishes_student_as_skipped(self):
        for status, payload in [(500, b'{"errMsge":"Invalid NIC"}'),
                                (200, b'{"message":"No records found"}')]:
            with self.subTest(status=status):
                owner = AutomaticCollector(lambda data: None)
                solver = types.SimpleNamespace(client=types.SimpleNamespace(), last_charge=0,
                                               solve=lambda *a, **k: 'offline')
                session = DirectSession(owner, core, solver, lambda e: None, 'W',
                                        get=lambda *args: (status, payload))
                config = types.SimpleNamespace(captcha_timeout=60, exam_year='2025')
                with self.assertRaises(core.StopRequested):
                    session.fetch(NIC, config, threading.Event(), threading.Event(), None)
                self.assertTrue(owner.pause.is_set())

    def test_binding_checked_before_found_or_no_result_decision(self):
        data = dict(nic=NIC, year=2025, subjectResults=[
            dict(subjectName='ICT', subjectResult='A')])
        for status, changes, year in [
                (200, dict(nic='200000000099'), '2025'),
                (200, dict(year='2024 (2025)'), '2025'),
                (200, {}, '25'),
                (200, dict(errMsge='Invalid NIC', year='2024'), '2025'),
                (200, dict(message='No records found', nic='200000000099'), '2025'),
                (503, dict(message='No results found'), '2025')]:
            with self.subTest(status=status, changes=changes, year=year):
                kind, text = classify(status, json.dumps(dict(data, **changes)).encode(), NIC, year)
                self.assertEqual((kind, text), ('unavailable', None))
        self.assertNotEqual(classify(200, b'{"message":"No results found"}', NIC, '2025')[0], 'invalid')
        self.assertEqual(classify(200, b'{"year":2025,"message":"No results found"}', NIC, '2025')[0],
                         'invalid')

    def test_missing_nic_is_not_silently_verified(self):
        data = dict(year='2025', name='Test', indexNo='0012345',
                    subjectResults=[dict(subjectName=s, subjectResult='A')
                                    for s in ('Physics', 'Chemistry', 'ICT')])
        kind, text = classify(200, json.dumps(data).encode(), NIC, '2025')
        self.assertEqual(kind, 'review')
        data['studentInfo'] = [dict(param='NIC Number', value=NIC)]
        kind, text = classify(200, json.dumps(data).encode(), NIC, '2025')
        self.assertEqual(kind, 'ok')
        data['studentInfo'][0]['value'] = '200000000099'
        self.assertEqual(classify(200, json.dumps(data).encode(), NIC, '2025')[0], 'unavailable')

    def test_requested_year_sent_to_service(self):
        from unittest.mock import patch
        from urllib.parse import parse_qs, urlsplit
        solver = types.SimpleNamespace(client=types.SimpleNamespace(), last_charge=0,
                                       solve=lambda *a, **k: 'offline')
        session = DirectSession(AutomaticCollector(lambda data: None), core, solver, lambda e: None, 'W')
        config = types.SimpleNamespace(captcha_timeout=60, exam_year='2024')
        with patch('urllib.request.build_opener') as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"year":2024,"message":"No records found"}'
            with self.assertRaises(core.SiteNoResults):
                session.fetch(NIC, config, threading.Event(), threading.Event(), None)
            url = opener.return_value.open.call_args.args[0].full_url
        self.assertEqual(parse_qs(urlsplit(url).query).get('year'), ['2024'])

    def test_numeric_zero_and_student_info_aliases_survive_conversion(self):
        data = dict(nic=NIC, year=2025, zScore=0.0,
                    studentInfo=[dict(param=' District Rank ', value=10),
                                 dict(param='Z Score', value='1.2345'), dict(param='Stream', value='ARTS')],
                    subjectResults=[dict(subjectName='Common General Test', subjectResult=0)])
        kind, text = classify(200, json.dumps(data).encode(), NIC, '2025')
        self.assertEqual(kind, 'ok')
        result = parse_results(text, ('12',), ('Z-Score', 'District Rank', 'Subject Stream'))
        self.assertEqual(result, {'subject:12': '0', 'Z-Score': '0.0', 'District Rank': '10',
                                  'Subject Stream': 'ARTS'})
        del data['zScore']
        data['studentInfo'][1]['value'] = 0
        _, text = classify(200, json.dumps(data).encode(), NIC, '2025')
        self.assertEqual(parse_results(text, (), ('Z-Score',))['Z-Score'], '0')

    def test_result_is_readable_by_existing_parser(self):
        data = dict(nic=NIC, year='2025', name='A B', zScore='1.2345',
                    subjectResults=[dict(subjectName='INFORMATION & COMMUNICATION TECHNOLOGY', subjectResult='A')])
        kind, text = classify(200, json.dumps(data).encode(), NIC, '2025')
        self.assertEqual(kind, 'ok')
        values = parse_results(text, ('20',), ('Candidate Name', 'Z-Score'))
        self.assertEqual(values, {'subject:20': 'A', 'Candidate Name': 'A B', 'Z-Score': '1.2345'})

    def test_errors(self):
        self.assertEqual(classify(400, b'{"year":2025,"errMsge":"Invalid NIC"}', NIC, '2025')[0], 'invalid')
        for body, expected in ((b'{"errMsge":"Invalid NIC"}', 'unavailable'),
                               (b'{"error":"captcha failed"}', 'captcha'), (b'<html>', 'unavailable')):
            self.assertEqual(classify(500, body, NIC, '2025')[0], expected)

    def test_api_timeout_pauses_and_keeps_student_pending(self):
        def timeout(nic, token, year):
            raise TimeoutError()
        solver = types.SimpleNamespace(client=types.SimpleNamespace(), last_charge=11,
                                       solve=lambda *a, **k: 'token')
        owner = AutomaticCollector(lambda data: None)
        session = DirectSession(owner, core, solver, lambda event: None, 'Worker 1', get=timeout)
        config = types.SimpleNamespace(captcha_timeout=60, exam_year='2025')
        with self.assertRaises(core.StopRequested):
            session.fetch(NIC, config, threading.Event(), threading.Event(), None)
        self.assertEqual(owner.pause_kind, 'submission_timeout')


if __name__ == '__main__':
    unittest.main()
