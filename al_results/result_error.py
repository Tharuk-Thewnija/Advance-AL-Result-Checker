"""Interpret results service errors and extract safe wording for diagnostics."""
import json
import re

from .errors import http_cause


# Even an error field can echo a name, an identifier or a whole request URL.
# Preserve the site's spelling and punctuation for safe words. Never log a
# response dump, arbitrary field names or stringified objects.
_WORDS = frozenset("""
    a about access again al already an and any api are as at attempted attempts
    available bad be been busy by candidate cannot captcha check code complete
    connection contact could currently data database date department denied did
    do does down due during eligible encountered enter entered error exam examination
    examinations exist exists expired failed failure fetch find for forbidden form
    found from gateway given has have http if in inconvenience inconveniece
    inconvinience incorrect index information internal invalid is issued it later
    level limit limited lookup maintenance many match matched matching method
    missing network nic no not number occurred of on one only or our out page
    parameter parameters pending please process processed processing provide
    provided public published rate reached recheck record records rejected released
    request requested requests required resource response result results retrieve
    retrieving returned retry search selected server
    service session site some something sorry specified student submitted success
    system temporarily the this time timed timeout to token too try unable
    unavailable unauthorized unexpected valid validation verification verify was
    we website went were with withheld wrong year yet you your
""".split())
_FIELDS = ('errMsge', 'errMsg', 'errMessage', 'errorMessage', 'errorMsg', 'message', 'msg', 'detail',
           'error_description', 'description', 'error', 'title')


def _lookup_label(value):
    # Recognize public labels such as Index/NIC and N.I.C. without accepting
    # values, arbitrary slash-separated words or identifiers from other services.
    label = re.sub(r'[\s./\\()_-]+', '', value.casefold())
    return label in {'nic', 'index', 'indexnic', 'nicindex', 'indexornic', 'nicorindex',
                     'id', 'identity', 'identitycard', 'nationalidentitycard', 'idcard',
                     'indexid', 'idindex', 'nicpassport', 'passportnic'}


def invalid_number_notice(notice):
    """Match the complete lookup rejection before diagnostics hide any words."""
    if not isinstance(notice, str):
        return False
    match = re.fullmatch(
        r'invalid (.{1,48}?) number\.\s*please check your (.{1,48}?) number and try again\.?',
        ' '.join(notice.split()), re.IGNORECASE)
    return match is not None and all(_lookup_label(label) for label in match.groups())


_CAPTCHA_FAILURE = re.compile(
    r'\b(?:(?:h[- ]?)?captcha|verification|token)(?: verification| token)?(?: (?:has|is|was))? '
    r'(?:failed|expired|invalid|rejected|required|missing)\b|'
    r'\b(?:invalid|expired|missing|failed) (?:(?:h[- ]?)?captcha|verification token|captcha token)\b')
_NO_RECORD = re.compile(r'(?:no (?:results?|records?) (?:were )?found|(?:nic|record|result) not found)\.?')


def classify_notice(data, status, *, year_verified):
    """Only an explicit, uncontradicted service notice may finalize a lookup."""
    if status == 200 and not any(map(data.get, _FIELDS)):
        return None
    messages = [(key, ' '.join(text.casefold().split())) for key, text in _raw_messages(data)]
    if any(_CAPTCHA_FAILURE.search(text) for _, text in messages):
        return 'captcha'
    if status not in (200, 400, 404, 422):
        return http_cause(status)

    if any(data.get(key) not in (None, []) for key in ('studentInfo', 'subjectResults')):
        return 'conflicting_response'
    if any(data.get(key) not in (None, '') for key in
           ('name', 'indexNo', 'marks', 'zScore', 'stream', 'district', 'districtRank', 'islandRank')):
        return 'conflicting_response'
    if data.get('status') not in (None, '', status, str(status)):
        return 'unconfirmed_lookup'
    for key in _FIELDS:
        value = data.get(key)
        if value is None or isinstance(value, str):
            continue
        if key != 'error' or not isinstance(value, dict) or not any(_raw_messages(value, 'error.')):
            return 'invalid_shape'

    notices = {text for _, text in messages if text != 'not found'}
    if len(notices) != 1:
        return 'conflicting_response' if notices else 'unconfirmed_lookup'
    notice, = notices
    sources = {key for key, text in messages if text == notice}
    if status == 404 and sources & {'errMsge', 'errorMsg'} and invalid_number_notice(notice):
        return 'invalid_number'
    if year_verified and sources & {'errMsge', 'errMsg', 'errorMsg', 'error', 'message'}:
        if _NO_RECORD.fullmatch(notice):
            return 'invalid'
        if status != 404 and re.fullmatch(r'(?:invalid|incorrect) (?:nic|index)(?: number)?\.?', notice):
            return 'rejected_number'
    return 'unconfirmed_lookup'


def _preview(value):
    parts = []
    for word in value.split():
        # Some replies omit the space after a comma or use NO_RESULTS_FOUND.
        terms = re.split(r'[.,!?:;()_-]+', word.strip('.,!?():;').lower())
        if all(term in _WORDS for term in terms) or _lookup_label(word.strip('.,!?():;')):
            parts.append(word)
        elif not parts or parts[-1] != '[redacted]':
            parts.append('[redacted]')
    message = ' '.join(parts)
    return message if len(message) <= 200 else message[:199] + '…'


def _raw_messages(data, prefix=''):
    for field in _FIELDS:
        value = data.get(field)
        if isinstance(value, str) and value.strip():
            yield prefix + field, value
        elif field == 'error' and not prefix and isinstance(value, dict):
            yield from _raw_messages(value, 'error.')


def decode_reply(raw):
    """Decode once. Return safe details immediately for non-JSON bodies."""
    if not raw.strip():
        return None, ('empty', {})
    try:
        return json.loads(raw), None
    except (ValueError, RecursionError):
        text = raw.decode('utf-8-sig', 'replace').strip()
        if text.startswith('<'):
            return None, ('html', {})
        if text.startswith(('{', '[', '"')):
            return None, ('invalid_json', {})
        if '\ufffd' in text or '\x00' in text:
            return None, ('unreadable', {})
        return None, ('text', {'text': _preview(text)})


def result_error_details(raw):
    data, details = decode_reply(raw)
    return details or json_details(data)


def json_details(data):
    if isinstance(data, dict):
        messages = {}
        for key, text in _raw_messages(data):
            value = _preview(text)
            if value not in messages.values():
                messages[key] = value
            if len(messages) == 3:
                break
        return 'json', messages
    if isinstance(data, str) and data.strip():
        return 'json', {'text': _preview(data)}
    return 'json', {}


def format_result_error(response_type, messages):
    if messages:
        return ' · '.join(f'{field} “{message}”' for field, message in messages.items())
    return {
        'empty': 'Empty response body',
        'html': 'HTML or markup response, no API message',
        'invalid_json': 'Malformed or incomplete JSON',
        'unreadable': 'Unreadable response body',
        'json': 'No error message in the JSON response',
    }[response_type]
