"""Read an AlResult response without rendering or scanning a browser card."""
from .errors import SKIP_NOTES, http_cause
from .parsing import (MISSING_NIC, ParsedCard, matches_year, merge_grades, normalize_nic,
                      normalize_spaces, normalize_subject_key, strip_subject_code, subject_aliases, valid_grade)
from .result_error import classify_notice, decode_reply, json_details


# Prefer top-level fields and fall back to the corresponding studentInfo label.
_FIELDS = {
    'Candidate Name': ('name', 'NAME', 'CANDIDATE NAME'),
    'Index Number': ('indexNo', 'INDEX NUMBER', 'INDEX NO', 'INDEXNO'),
    'District Rank': ('districtRank', 'DISTRICT RANK', 'DISTRICTRANK'),
    'Island Rank': ('islandRank', 'ISLAND RANK', 'ISLANDRANK'),
    'Z-Score': ('zScore', 'Z SCORE', 'ZSCORE'),
    'Subject Stream': ('stream', 'SUBJECT STREAM', 'STREAM'),
}


def _value(value):
    if type(value) in (str, int, float):
        return normalize_spaces(str(value)) or None
    return None


def _read_fields(data, extras):
    fields = {}
    for field, (key, *aliases) in _FIELDS.items():
        value = _value(data.get(key))
        for alias in aliases:
            if value is not None:
                break
            value = _value(extras.get(alias))
        fields[field] = value
    return fields


def _read_grades(subjects, issues):
    if not isinstance(subjects, list):
        return None
    aliases = subject_aliases()
    pairs = []
    has_result = False
    for item in subjects:
        if not isinstance(item, dict):
            continue
        name = _value(item.get('subjectName'))
        grade = item.get('subjectResult')
        if isinstance(grade, float) and grade.is_integer():
            grade = int(grade)
        grade = _value(grade)
        if not name or not grade:
            continue
        has_result = True
        sid = aliases.get(normalize_subject_key(strip_subject_code(name)))
        if sid and valid_grade(sid, grade):
            pairs.append((sid, grade))
    if not has_result:
        return None
    if len(pairs) != len(subjects):
        issues.append('Unrecognized or incomplete subject results. Check the result card.')
    return merge_grades(pairs, issues)


def _classify_data(status, data, nic, year):
    if status == 429:
        return 'rate_limited', None
    if not isinstance(data, dict):
        return ('invalid_shape' if status == 200 else http_cause(status)), None
    if status not in (200, 400, 404, 422):
        return classify_notice(data, status, year_verified=False), None
    info = data.get('studentInfo')
    if info is None:
        info = []
    if not isinstance(info, list) or any(not isinstance(item, dict) for item in info):
        return 'invalid_shape', None
    fields = [(normalize_subject_key(str(i.get('param', ''))), i.get('value')) for i in info]
    nics = [data.get('nic'), data.get('nicNo'), data.get('nicNumber')]
    years = [data.get('year'), data.get('examYear')]
    for label, value in fields:
        if label in ('NIC', 'NIC NO', 'NIC NUMBER'):
            nics.append(value)
        if label in ('YEAR', 'EXAM YEAR', 'EXAMINATION YEAR'):
            years.append(value)
    if any(type(v) not in (str, int, float) for v in nics + years if v is not None):
        return 'invalid_shape', None
    returned = [str(v).strip() for v in nics if v is not None and str(v).strip()]
    years = [v for v in years if v is not None and str(v).strip()]
    if any(normalize_nic(v) != normalize_nic(nic) for v in returned):
        return 'nic_mismatch', None
    if any(not matches_year(v, year) for v in years):
        return 'year_mismatch', None

    notice = classify_notice(data, status, year_verified=bool(years))
    if notice:
        return notice, None
    if not years:
        return 'missing_year', None
    issues = [] if returned else [MISSING_NIC]
    grades = _read_grades(data.get('subjectResults'), issues)
    if grades is None:
        return 'invalid_shape', None
    card = ParsedCard(_read_fields(data, dict(fields)), grades, issues)
    return ('ok' if returned else 'review'), card


def inspect_result(status, raw, nic, year):
    """Decode once. Only unexpected failures need a sanitized diagnostic preview."""
    data, details = decode_reply(raw)
    if details:
        code = http_cause(status) if status not in (200, 400, 404, 422) else {
            'empty': 'empty_response', 'html': 'html_response', 'invalid_json': 'invalid_json',
        }.get(details[0], 'invalid_response')
        return code, None, details
    code, card = _classify_data(status, data, nic, year)
    if card is None and code not in SKIP_NOTES:
        details = json_details(data)
    return code, card, details


def classify(status: int, raw: bytes, nic: str, year: str) -> tuple[str, ParsedCard | None]:
    """Keep the original card/skip/pause interface for existing callers."""
    code, card, details = inspect_result(status, raw, nic, year)
    if details and code != 'captcha':
        return 'unavailable', None
    return ('invalid' if code == 'rejected_number' else code), card
