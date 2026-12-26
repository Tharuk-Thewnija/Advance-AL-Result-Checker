import json
import threading
import types
import unittest
from pathlib import Path

from al_results import collector as core
from al_results.models import RunConfig
from al_results.nonecap.collector import AutomaticCollector
from al_results.nonecap.direct import classify, DirectSession
from al_results.subjects import FIELDS

NIC = '200000000000'
REJECTION = 'Invalid Index/NIC Number. Please check your index/NIC number and try again.'


class DirectTests(unittest.TestCase):
    def test_api_pairs_and_metadata_reach_row_without_reading_browser_text(self):
        from unittest.mock import patch
        data = dict(year='2026', nic=NIC, name='Example Student', indexNo='0012345',
                    districtRank='-', islandRank='-', zScore='-.1234', stream='NON',
                    studentInfo=[dict(param='Year', value=2026), dict(param='NIC Number', value=NIC),
                                 dict(param='Name', value='Fallback Name')],
                    subjectResults=[dict(subjectName=name, subjectResult=grade) for name, grade in (
                        ('PHYSICS', 'A'), ('COMMON GENERAL TEST', '037'), ('COMBINED MATHEMATICS', 'B'),
                        ('INFORMATION & COMMUNICATION TECHNOLOGY', 'S'), ('GENERAL ENGLISH', 'F'))])
        with patch('al_results.parsing._read_card', side_effect=AssertionError('Unexpected text parsing')):
            kind, card = classify(200, json.dumps(data).encode(), NIC, '2026')
            self.assertEqual(kind, 'ok')
            self.assertNotIsInstance(card, str)
            auto = RunConfig(Path('in.xlsx'), (), FIELDS, '2026', 60, Path('.'), auto_subjects=True)
            row = card.to_row(7, auto)
            self.assertEqual((row.position, row.status, row.note), (7, 'Completed', ''))
            self.assertEqual(row.values, {
                'Candidate Name': 'Example Student', 'Index Number': '0012345', 'Z-Score': '-.1234',
                'Subject Stream': 'NON', 'District Rank': '-', 'Island Rank': '-',
                'Subject 1': 'Physics', 'Grade 1': 'A', 'Subject 2': 'Combined Mathematics', 'Grade 2': 'B',
                'Subject 3': 'Information & Communication Technology', 'Grade 3': 'S'})
            selected = RunConfig(Path('in.xlsx'), ('12', '13', '02'), (), '2026', 60, Path('.'))
            self.assertEqual(card.to_row(7, selected).values,
                             {'subject:12': '037', 'subject:13': 'F', 'subject:02': None})

    def test_api_subjects_cannot_borrow_grades_or_overwrite_conflicting_aliases(self):
        data = dict(year='2025', subjectResults=[
            dict(subjectName='ICT', subjectResult='S'), dict(subjectName='Unlisted', subjectResult='B'),
            dict(subjectName='Physics', subjectResult='A'), dict(subjectName='Chemistry', subjectResult='105'),
            dict(subjectName='Information and Communication Technology', subjectResult='A'),
            dict(subjectName='Biology', subjectResult=None)])
        kind, card = classify(200, json.dumps(data).encode(), NIC, '2025')
        self.assertEqual(kind, 'review')
        self.assertNotIsInstance(card, str)
        config = RunConfig(Path('in.xlsx'), ('01', '02', '20'), (), '2025', 60, Path('.'))
        row = card.to_row(1, config)
        self.assertEqual(row.status, 'Review')
        self.assertIn('NIC not returned', row.note)
        self.assertIn('Conflicting grades', row.note)
        self.assertEqual(row.values, {'subject:01': 'A', 'subject:02': None, 'subject:20': None})

    def test_unknown_paper_does_not_pause_the_entire_batch(self):
        data = dict(nic=NIC, year=2025, subjectResults=[dict(subjectName='Unlisted', subjectResult='S')])
        _, card = classify(200, json.dumps(data).encode(), NIC, '2025')
        self.assertIsNotNone(card)
        config = RunConfig(Path('in.xlsx'), ('20',), (), '2025', 60, Path('.'))
        row = card.to_row(0, config)
        self.assertEqual(row.status, 'Error')
        self.assertIsNone(row.values['subject:20'])
        self.assertIn('Unrecognized', row.note)

    def test_service_errors_and_grades_in_one_response_are_ambiguous(self):
        data = dict(nic=NIC, year=2025, subjectResults=[dict(subjectName='Physics', subjectResult='B')])
        for error in (dict(errorMsg='Service unavailable'), dict(message='No records found'),
                      dict(errMsge='Invalid NIC')):
            with self.subTest(error=error):
                raw = json.dumps(dict(data, **error)).encode()
                self.assertEqual(classify(200, raw, NIC, '2025'), ('unavailable', None))

    def test_404_rejection_with_null_fields_and_empty_arrays(self):
        for field in ('errMsge', 'errorMsg'):
            with self.subTest(field=field):
                data = dict(examination=None, year=None, name=None, indexNo=None, nic=None,
                            districtRank=None, islandRank=None, marks=None, status=None, zScore=None,
                            stream=None, subjectResults=[], studentInfo=[])
                data[field] = REJECTION
                self.assertEqual(classify(404, json.dumps(data).encode(), NIC, '2026'), ('invalid_number', None))

    def test_404_with_candidate_data_or_conflicting_errors_cannot_skip(self):
        for message in (REJECTION, 'No records found'):
            for extra in (dict(name='Test Student'), dict(indexNo='0012345'), dict(marks=0),
                          dict(zScore='-.1234'), dict(studentInfo=[dict(param='Name', value='Test')]),
                          dict(subjectResults=[dict(subjectName='Physics', subjectResult='S')]),
                          dict(subjectResults={}), dict(studentInfo={}),
                          dict(errorMsg='Service unavailable'), dict(error=dict(message='Server busy')),
                          dict(status='Service unavailable'), dict(error=['Server busy'])):
                with self.subTest(message=message, extra=extra):
                    raw = json.dumps(dict(year='2026', errMsge=message, **extra)).encode()
                    self.assertEqual(classify(404, raw, NIC, '2026'), ('unavailable', None))

    def test_matching_year_does_not_turn_a_partial_404_message_into_a_skip(self):
        for message in ('Invalid Index/NIC Number.', 'Invalid NIC', 'No records found. Service unavailable.',
                        'Unable to check for invalid index', 'Not Found'):
            with self.subTest(message=message):
                raw = json.dumps(dict(year='2026', message=message)).encode()
                self.assertEqual(classify(404, raw, NIC, '2026'), ('unavailable', None))

    def test_404_no_result_requires_a_service_message_and_verified_year(self):
        for data, expected in [
                (dict(year='2026', message='No records found.'), 'invalid'),
                (dict(year='2026', title='No records found.'), 'unavailable'),
                (dict(year='2026', errMsge=REJECTION, errorMsg='CAPTCHA expired'), 'captcha'),
                (dict(year='2026', errMsge=REJECTION, error='Not Found'), 'invalid_number')]:
            with self.subTest(data=data):
                self.assertEqual(classify(404, json.dumps(data).encode(), NIC, '2026'), (expected, None))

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
        kind, card = classify(200, json.dumps(data).encode(), NIC, '2025')
        self.assertNotIsInstance(card, str)
        self.assertEqual(card.grades['12'], '0')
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
                    session.fetch(NIC, config, threading.Event(), threading.Event())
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
                kind, card = classify(status, json.dumps(dict(data, **changes)).encode(), NIC, year)
                self.assertEqual((kind, card), ('unavailable', None))
        self.assertNotEqual(classify(200, b'{"message":"No results found"}', NIC, '2025')[0], 'invalid')
        self.assertEqual(classify(200, b'{"year":2025,"message":"No results found"}', NIC, '2025')[0],
                         'invalid')

    def test_missing_nic_is_not_silently_verified(self):
        data = dict(year='2025', name='Test', indexNo='0012345',
                    subjectResults=[dict(subjectName=s, subjectResult='A')
                                    for s in ('Physics', 'Chemistry', 'ICT')])
        kind, card = classify(200, json.dumps(data).encode(), NIC, '2025')
        self.assertEqual(kind, 'review')
        data['studentInfo'] = [dict(param='NIC Number', value=NIC)]
        kind, card = classify(200, json.dumps(data).encode(), NIC, '2025')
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
                session.fetch(NIC, config, threading.Event(), threading.Event())
            url = opener.return_value.open.call_args.args[0].full_url
        self.assertEqual(parse_qs(urlsplit(url).query).get('year'), ['2024'])

    def test_numeric_zero_and_student_info_aliases_survive_json_parsing(self):
        data = dict(nic=NIC, year=2025, zScore=0.0,
                    studentInfo=[dict(param=' District Rank ', value=10),
                                 dict(param='Z Score', value='1.2345'), dict(param='Stream', value='ARTS')],
                    subjectResults=[dict(subjectName='Common General Test', subjectResult=0)])
        kind, card = classify(200, json.dumps(data).encode(), NIC, '2025')
        self.assertEqual(kind, 'ok')
        self.assertNotIsInstance(card, str)
        config = RunConfig(Path('in.xlsx'), ('12',), ('Z-Score', 'District Rank', 'Subject Stream'),
                           '2025', 60, Path('.'))
        result = card.to_row(0, config).values
        self.assertEqual(result, {'subject:12': '0', 'Z-Score': '0.0', 'District Rank': '10',
                                  'Subject Stream': 'ARTS'})
        del data['zScore']
        data['studentInfo'][1]['value'] = 0
        _, card = classify(200, json.dumps(data).encode(), NIC, '2025')
        self.assertEqual(card.fields['Z-Score'], '0')

    def test_student_info_supplies_missing_fields_without_becoming_subjects(self):
        data = dict(studentInfo=[dict(param='Year', value='2025'), dict(param='NIC Number', value=NIC),
                                 dict(param='Name', value='A B'), dict(param='Subject Stream', value='Physics'),
                                 dict(param='Index Number', value='0012345')], zScore='1.2345',
                    subjectResults=[dict(subjectName='INFORMATION & COMMUNICATION TECHNOLOGY', subjectResult='A')])
        kind, card = classify(200, json.dumps(data).encode(), NIC, '2025')
        self.assertEqual(kind, 'ok')
        self.assertNotIsInstance(card, str)
        self.assertEqual(card.grades, {'20': 'A'})
        self.assertEqual(card.fields['Candidate Name'], 'A B')
        self.assertEqual(card.fields['Index Number'], '0012345')
        self.assertEqual(card.fields['Z-Score'], '1.2345')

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
            session.fetch(NIC, config, threading.Event(), threading.Event())
        self.assertEqual(owner.pause_kind, 'submission_timeout')


if __name__ == '__main__':
    unittest.main()
