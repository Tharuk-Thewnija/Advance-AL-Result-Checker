from __future__ import annotations
import re
import pandas as pd

from .models import RowResult, RunConfig
from .subjects import AUTO_SUBJECT_COLUMNS, FIELDS, GENERAL_PAPER_IDS, load_subjects

def normalize_spaces(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def normalize_subject_key(value: str) -> str:
    cleaned = normalize_spaces(value).upper().replace("&", " AND ")
    cleaned = re.sub(r"[^A-Z0-9]+", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def normalize_nic(value: object) -> str:
    if pd.isna(value):
        return ""

    if isinstance(value, float) and value.is_integer():
        return str(int(value))

    if isinstance(value, int):
        return str(value)

    cleaned = re.sub(r"[\s-]+", "", str(value or "")).upper()

    if re.fullmatch(r"\d+\.0+", cleaned):
        return cleaned.split(".", 1)[0]

    return cleaned


def is_valid_nic(nic: str) -> bool:
    return bool(re.fullmatch(r"(?:\d{9}[VX]|\d{12})", nic))


def matches_year(value, expected: str) -> bool:
    """Allow labels such as '2025 (After Rescrutiny)' but never an ambiguous year."""
    return re.findall(r'(?<!\d)[0-9]{4}(?!\d)', str(value)) == [expected]


def normalize_lines(text: str) -> list[str]:
    return [normalize_spaces(line) for line in text.splitlines() if normalize_spaces(line)]


def find_labeled_value(lines: list[str], *labels: str, subject_rows=()) -> str | None:
    boundaries = ('Examination', 'Year', 'Candidate Name', 'Name', 'Index Number',
                  'NIC Number', 'NIC', 'School Name', 'School', 'District Rank',
                  'Island Rank', 'District', 'Z-Score', 'Z Score', 'Subject Stream',
                  'Stream', 'Medium', 'Subject Results', 'Subject', 'Results', 'Result')

    def is_label(value):
        return any(re.match(rf"^{re.escape(label)}(?=$|[\s:\-])", value, re.I)
                   for label in boundaries)

    for label in labels:
        for index, line in enumerate(lines):
            match = re.match(rf"^{re.escape(label)}(?=$|[\s:\-])(.*)$", line, re.I)
            if not match:
                continue
            suffix = match.group(1).strip()
            if suffix.startswith(':'):
                suffix = suffix[1:].lstrip()
            elif suffix.startswith('-') and not (label in ('Z-Score', 'Z Score') and re.match(r'^-(?:\d|\.\d)', suffix)):
                suffix = suffix[1:].lstrip()
            if label.upper() == 'DISTRICT' and suffix.upper().startswith('RANK'):
                continue
            if suffix:
                return suffix
            if index + 1 < len(lines) and index + 1 not in subject_rows and not is_label(lines[index + 1]):
                return lines[index + 1]
    return None


def _subject_aliases(subjects):
    return {normalize_subject_key(label): subject.id
            for subject in subjects for label in (subject.name, *subject.aliases)}


def extract_subject_results(lines: list[str]) -> dict[str, str]:
    subjects = load_subjects()
    _, found, _, _ = _read_card('\n'.join(lines), subjects)
    return {normalize_subject_key(s.name): found[s.id] for s in subjects if s.id in found}


def find_subject_grade(lines: list[str], subject_name: str) -> str | None:
    subjects = load_subjects()
    _, found, _, _ = _read_card('\n'.join(lines), subjects)
    return found.get(_subject_aliases(subjects).get(normalize_subject_key(subject_name)))


def parse_legacy_results(text: str, subject_name: str) -> dict[str, str | None]:
    subjects = load_subjects()
    lines, found, subject_rows, _ = _read_card(text, subjects)

    def field(*labels):
        return find_labeled_value(lines, *labels, subject_rows=subject_rows)

    return {
        "Candidate Name": field("Candidate Name", "Name"),
        "School": field("School Name", "School"),
        "District": field("District"),
        "Medium": field("Medium"),
        "Index Number": field("Index Number"),
        "District Rank": field("District Rank"),
        "Island Rank": field("Island Rank"),
        "Z-Score": field("Z-Score", "Z Score"),
        "Subject Stream": field("Subject Stream", "Stream"),
        "Selected Subject Result": found.get(_subject_aliases(subjects).get(normalize_subject_key(subject_name))),
        "Raw Results Block": text.strip(),
    }


def _read_card(text, subjects):
    aliases = _subject_aliases(subjects)
    issues = []
    # A text field can legitimately contain a subject name (e.g. Medium / English).
    text_labels = {'CANDIDATE NAME', 'NAME', 'SCHOOL NAME', 'SCHOOL', 'DISTRICT', 'MEDIUM',
                   'SUBJECT STREAM', 'STREAM', 'EXAMINATION'}
    metadata_candidates = set()
    lines = []
    previous = ''
    for raw in text.splitlines():
        line = normalize_spaces(raw)
        if not line:
            if previous not in ('MEDIUM', 'SUBJECT STREAM', 'STREAM'):
                previous = ''
            continue
        if previous in text_labels:
            metadata_candidates.add(len(lines))
        lines.append(line)
        previous = normalize_subject_key(line.strip(' :-'))
    matches = []
    graded_rows = {}
    subject_rows = set()

    def valid_grade(subject_id, value):
        if re.fullmatch(r'A|B|C|S|F|W|AB|ABS|ABSENT|WITHHELD', value, re.I):
            return True
        return subject_id == '12' and bool(re.fullmatch(r'\d{1,3}', value)) and int(value) <= 100

    def group_grades(group, start):
        # An extra grade means a label was lost, e.g. an unknown paper
        # between two known ones. Never assign the head of a longer grade run.
        after = start + len(group)
        if after < len(lines) and (valid_grade('12', lines[after]) or
                                   re.fullmatch(r'[A-Z]|[-*?–—]+|N/?A', lines[after], re.I)):
            return None
        grades = lines[start:after]
        if len(grades) == len(group) and all(valid_grade(sid, grade) for (_, sid), grade in zip(group, grades)):
            return grades
        return None

    for index, line in enumerate(lines):
        clean = re.sub(r'^\(?\d{1,2}[ABC]?\)?[.\s:-]+', '', line)
        subject_id = aliases.get(normalize_subject_key(clean))
        if subject_id:
            matches.append((index, subject_id))
            continue
        parts = clean.rsplit(' ', 1)
        if len(parts) == 2:
            subject_id = aliases.get(normalize_subject_key(parts[0]))
            if subject_id and valid_grade(subject_id, parts[1]):
                graded_rows[index] = (subject_id, parts[1])
                subject_rows.add(index)
    # Handle each contiguous label group independently. Never attach the first
    # grade of an incomplete group to its last subject.
    cursor = 0
    unresolved_start = None
    while cursor < len(matches):
        end = cursor + 1
        while end < len(matches) and matches[end][0] == matches[end - 1][0] + 1:
            end += 1
        group = matches[cursor:end]
        grade_start = group[-1][0] + 1
        if group[0][0] in metadata_candidates:
            group = group[1:]
        if not group:
            cursor = end
            continue
        # A broken chain of names may be a single list with an unfamiliar
        # label in the middle. Its trailing names cannot claim the first marks.
        if unresolved_start is not None and any(
                i in graded_rows or valid_grade('12', lines[i])
                for i in range(unresolved_start, group[0][0])):
            unresolved_start = None
        grades = group_grades(group, grade_start) if unresolved_start is None else None
        subject_rows.update(index for index, _ in group)
        if grades is not None:
            for (index, sid), grade in zip(group, grades):
                graded_rows[index] = (sid, grade)
        else:
            issues.append('Ambiguous or missing grades for ' + ', '.join(sid for _, sid in group) + '.')
            unresolved_start = grade_start
        cursor = end
    # Inline grades and grouped grades are read in different passes.
    found = {}
    conflicts = set()
    for index in sorted(graded_rows):
        sid, grade = graded_rows[index]
        if sid in found and found[sid].upper() != grade.upper():
            conflicts.add(sid)
        else:
            found[sid] = grade
    for sid in sorted(conflicts):
        del found[sid]
        issues.append(f'Conflicting grades for subject {sid}. Grade omitted.')
    return lines, found, subject_rows, issues


def _field_values(lines, subject_rows, fields):
    labels = {'Candidate Name': ('Candidate Name', 'Name'), 'School': ('School Name', 'School'),
              'Z-Score': ('Z-Score', 'Z Score'), 'Subject Stream': ('Subject Stream', 'Stream')}
    return {field: find_labeled_value(lines, *labels.get(field, (field,)), subject_rows=subject_rows)
            for field in fields}


def parse_results(text: str, subject_ids: tuple[str, ...] | str,
                  fields: tuple[str, ...] = ()) -> dict[str, str | None]:
    if isinstance(subject_ids, str):
        return parse_legacy_results(text, subject_ids)
    subjects = load_subjects()
    if set(subject_ids) - {s.id for s in subjects} or set(fields) - set(FIELDS):
        raise ValueError('Unknown subject or output field')
    lines, found, subject_rows, _ = _read_card(text, subjects)
    result = {f'subject:{sid}': found.get(sid) for sid in subject_ids}
    result.update(_field_values(lines, subject_rows, fields))
    return result


def parse_card_result(position: int, text: str, config: RunConfig, *, expected_nic=None) -> RowResult:
    """Read one student's card without changing the selections for other rows."""
    subjects = load_subjects()
    lines, found, subject_rows, issues = _read_card(text, subjects)
    if expected_nic is not None:
        nic = find_labeled_value(lines, 'NIC Number', 'NIC No.', 'NIC No', 'NIC', subject_rows=subject_rows)
        year = find_labeled_value(lines, 'Year', 'Exam Year', 'Examination Year', subject_rows=subject_rows)
        if nic and normalize_nic(nic) != normalize_nic(expected_nic):
            return RowResult(position, 'Error', {}, 'Result NIC does not match the requested NIC.')
        if year and not matches_year(year, config.exam_year):
            return RowResult(position, 'Error', {}, 'Result year does not match the requested year.')
        if not nic:
            issues.append('NIC not returned. Verify the student before using these results.')
        if not year:
            issues.append('Exam year not returned. Verify the result card.')
    names = {subject.id: subject.name for subject in subjects}
    main = [(names[sid], grade) for sid, grade in found.items() if sid not in GENERAL_PAPER_IDS]
    values = _field_values(lines, subject_rows, config.fields)
    notes = []
    absent_fields = [key for key, value in values.items() if not value]
    if absent_fields:
        notes.append('Fields not provided: ' + ', '.join(absent_fields) + '.')

    if config.auto_subjects:
        for (subject_key, grade_key), (name, grade) in zip(AUTO_SUBJECT_COLUMNS, main):
            values[subject_key] = name
            values[grade_key] = grade
    else:
        values.update({f'subject:{sid}': found.get(sid) for sid in config.subject_ids})
        missing = [sid for sid in config.subject_ids if sid not in found]
        if missing:
            notes.append('Selected subject result not present: ' + ', '.join(missing) + '.')

    if len(main) < len(AUTO_SUBJECT_COLUMNS):
        issues.append(f'Detected {len(main)} of 3 main subject results. Check the result card.')
    elif len(main) > len(AUTO_SUBJECT_COLUMNS):
        detail = ' Saved the first 3 in card order.' if config.auto_subjects else ''
        issues.append(f'Detected {len(main)} main subject results.' + detail)
    status = 'Error' if not found else 'Review' if issues else 'Completed'
    return RowResult(position, status, values, ' '.join(issues + notes))


