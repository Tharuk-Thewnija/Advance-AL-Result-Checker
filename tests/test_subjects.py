import unittest
from pathlib import Path
from al_results.models import RunConfig
from al_results.subjects import load_subjects, search_subjects
from al_results.parsing import parse_card_result, parse_results
from tests.test_parsing import CARD


class SubjectTests(unittest.TestCase):
    def test_unknown_first_subject_and_placeholder_grade_do_not_shift_results(self):
        text = 'Unlisted paper\nPhysics\nChemistry\nA\nB\n-'
        self.assertEqual(parse_results(text, ('01', '02')), {'subject:01': None, 'subject:02': None})

    def test_partial_group_cannot_borrow_a_grade_across_an_unknown_label(self):
        for grades in ('A\n-\nC', 'A', 'A\nX\nC'):
            with self.subTest(grades=grades):
                result = parse_results('Physics\nUnlisted\nChemistry\n' + grades, ('02',))
                self.assertIsNone(result['subject:02'])

    def test_subject_named_stream_cannot_absorb_an_extra_grade(self):
        result = self.auto_result('Subject Stream\nEngineering Technology\nPhysics\nChemistry\nA\nB\nC')
        self.assertNotEqual(result.status, 'Completed')
        self.assertEqual(result.values['Subject Stream'], 'Engineering Technology')
        self.assertNotIn('Grade 1', result.values)

    def test_unknown_label_in_a_group_cannot_shift_grades(self):
        config = RunConfig(Path('in.xlsx'), ('02',), (), '2025', 60, Path('.'))
        text = 'Physics\nUnlisted paper\nChemistry\nA\nB\nC'
        row = parse_card_result(0, text, config)
        self.assertIsNone(row.values['subject:02'])
        self.assertNotEqual(row.status, 'Completed')
        self.assertIsNone(parse_results(text, 'Chemistry')['Selected Subject Result'])
        known = self.auto_result('Physics\nCombined Maths\nChemistry\nA\nB\nC')
        self.assertEqual(known.status, 'Completed')
        self.assertEqual([known.values[f'Grade {i}'] for i in (1, 2, 3)], ['A', 'B', 'C'])

    def test_conflicting_aliases_never_overwrite_grades(self):
        text = 'ICT A\nChemistry C\nInformation and Communication Technology F\nPhysics S'
        self.assertIsNone(parse_results(text, ('20',))['subject:20'])
        row = self.auto_result(text)
        self.assertEqual(row.status, 'Review')
        self.assertIn('conflict', row.note.lower())
        self.assertNotIn('F', row.values.values())
        self.assertNotIn('A', row.values.values())
        self.assertEqual(self.auto_result(text.replace('Technology F', 'Technology A')).status,
                         'Completed')

    def test_empty_partial_and_genuinely_unselected_cards_are_distinct(self):
        self.assertEqual(self.auto_result('Name: Loading').status, 'Error')
        self.assertEqual(self.auto_result('Physics A\nChemistry B').status, 'Review')
        self.assertEqual(self.auto_result('Physics A\nChemistry B\nBiology C\nICT A').status, 'Review')
        config = RunConfig(Path('in.xlsx'), ('20',), ('Z-Score',), '2025', 60, Path('.'))
        self.assertEqual(parse_card_result(0, 'ICT A', config).status, 'Review')
        absent = parse_card_result(0, 'Physics A\nChemistry B\nBiology S', config)
        self.assertEqual(absent.status, 'Completed')
        self.assertIsNone(absent.values['subject:20'])
        self.assertIn('20', absent.note)
        self.assertIn('Z-Score', absent.note)

    def auto_result(self, text):
        config = RunConfig(Path('students.xlsx'), (), ('Subject Stream',), '2025', 180,
                           Path('.'), auto_subjects=True)
        return parse_card_result(0, text, config)

    def test_auto_uses_card_order_across_layouts_and_skips_general_papers(self):
        result = self.auto_result('Medium\nEnglish\nSubject Stream\nEngineering Technology\n'
                                  '13 General English A\n(20) ICT\n01 Physics\nC\nAB\n'
                                  '12 Common General Test 70\n02 Chemistry B')
        self.assertEqual(result.values, {
            'Subject Stream': 'Engineering Technology',
            'Subject 1': 'Information & Communication Technology', 'Grade 1': 'C',
            'Subject 2': 'Physics', 'Grade 2': 'AB',
            'Subject 3': 'Chemistry', 'Grade 3': 'B',
        })
        self.assertEqual(result.note, '')

    def test_auto_reports_missing_and_extra_results_without_guessing_grades(self):
        incomplete = self.auto_result('Physics\nChemistry\nA\nGeneral English B\nEnglish C')
        self.assertIn('1 of 3', incomplete.note)
        self.assertEqual(incomplete.values['Subject 1'], 'English')
        self.assertEqual(incomplete.values['Grade 1'], 'C')
        self.assertIsNone(incomplete.values.get('Subject 2'))
        extra = self.auto_result('ICT A\nPhysics B\nChemistry S\nBiology C')
        self.assertIn('first 3', extra.note)
        self.assertNotIn('Biology', extra.values.values())

    def test_selection_and_exact_matching(self):
        self.assertEqual(parse_results(CARD, ('20',), ()), {'subject:20': 'A'})
        result = parse_results(CARD, ('20', '32'), ())
        self.assertEqual(result, {'subject:20': 'A', 'subject:32': 'C'})
        self.assertEqual(parse_results(CARD, ('07',), ()), {'subject:07': None})
        self.assertEqual(parse_results('Subject Stream\nSCIENCE\nCOMBINED MATHEMATICS\nB', ('07', '10'), ()),
                         {'subject:07': None, 'subject:10': 'B'})

    def test_optional_fields(self):
        self.assertEqual(parse_results(CARD, (), ('District Rank',)), {'District Rank': None})

    def test_blank_metadata_does_not_consume_next_label(self):
        text = 'District Rank\n\nIsland Rank\n12\nZ-Score\n\nSubject Stream\nSCIENCE'
        self.assertEqual(parse_results(text, (), ('District Rank', 'Island Rank', 'Z-Score', 'Subject Stream')),
                         {'District Rank': None, 'Island Rank': '12', 'Z-Score': None, 'Subject Stream': 'SCIENCE'})
        self.assertEqual(parse_results('Nameplate: VALUE\nIndex Number\n1000001', (), ('Candidate Name', 'Index Number')),
                         {'Candidate Name': None, 'Index Number': '1000001'})

    def test_search_by_name_and_official_code(self):
        self.assertEqual([s.id for s in search_subjects('01')], ['01'])
        self.assertEqual([s.id for s in search_subjects('1')], ['01'])
        self.assertEqual([s.id for s in search_subjects('25a')], ['25A'])
        self.assertEqual([s.id for s in search_subjects('  information communication  ')], ['20'])

    def test_grouped_grades_ignore_metadata_matching_subject_names(self):
        text = 'Medium\nEnglish\nSubject Stream\nEngineering Technology\nPhysics\nChemistry\nGeneral English\nA\nB\nC'
        self.assertEqual(parse_results(text, ('01', '02', '13', '65', '73'), ()),
                         {'subject:01': 'A', 'subject:02': 'B', 'subject:13': 'C', 'subject:65': None, 'subject:73': None})

    def test_incomplete_group_does_not_assign_first_grade_to_last_subject(self):
        self.assertEqual(parse_results('Physics\nChemistry\nA', ('01', '02'), ()),
                         {'subject:01': None, 'subject:02': None})

    def test_catalogue_and_search(self):
        subjects = load_subjects()
        self.assertEqual(len({s.id for s in subjects}), len(subjects))
        self.assertEqual(search_subjects('ICT')[0].id, '20')
        self.assertEqual(search_subjects('20')[0].name, 'Information & Communication Technology')
        self.assertIn('12', {s.id for s in subjects})
        self.assertIn('13', {s.id for s in subjects})
        self.assertIn('88', {s.id for s in subjects})  # 2025 official statistics
        self.assertEqual(search_subjects('unlisted subject'), ())
