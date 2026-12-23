"""Direct API mode: NoneCAP token, then one GET to the results service. No Chrome."""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from http.client import HTTPException

from al_results.failure_report import record_failure, record_result_error
from al_results.models import WorkerEvent
from al_results.parsing import matches_year, normalize_nic, normalize_spaces, normalize_subject_key
from al_results.result_error import has_other_error, invalid_number_notice
from .budget import LimitReached, ChargeUnconfirmed
from .client import ServiceError, NoRedirects
from .solver import Interrupted

PAGE_URL = 'https://result.doenets.lk/'
API_URL = 'https://result.doenets.lk/result/service/AlResult'
SITEKEY = '883479e0-e276-482c-915f-00b65eaa4356'
TIMEOUT = 30


def http_get(nic, token, year):
    query = urllib.parse.urlencode({'index': '', 'nic': nic, 'year': year, 'h-captcha-response': token})
    request = urllib.request.Request(API_URL + '?' + query, headers={'Accept': 'application/json'})
    try:
        with urllib.request.build_opener(NoRedirects()).open(request, timeout=TIMEOUT) as response:
            return response.status, response.read(1048576)
    except urllib.error.HTTPError as exc:
        # An invalid NIC can arrive with an error status, so keep the body.
        with exc:
            return exc.code, exc.read(65536)


def classify(status, raw, nic, year):
    """Check the response identity before interpreting any result or absence."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        data = raw.decode('utf-8', 'replace')[:4000]
    message = data if isinstance(data, str) else ''
    if isinstance(data, dict):
        message = ' '.join(str(data[k]) for k in ('errMsge', 'errMsg', 'error', 'message') if data.get(k))
    low = message.lower()
    if re.search(r'captcha|verification|token', low):
        return 'captcha', None
    if not isinstance(data, dict):
        return 'unavailable', None
    info = data.get('studentInfo') or []
    if not isinstance(info, list):
        return 'unavailable', None
    fields = [(normalize_subject_key(str(i.get('param', ''))), i.get('value'))
              for i in info if isinstance(i, dict)]
    extras = dict(fields)
    nics = [data.get('nic'), data.get('nicNo'), data.get('nicNumber')]
    years = [data.get('year'), data.get('examYear')]
    for label, value in fields:
        if label in ('NIC', 'NIC NO', 'NIC NUMBER'):
            nics.append(value)
        if label in ('YEAR', 'EXAM YEAR', 'EXAMINATION YEAR'):
            years.append(value)
    returned = [str(v).strip() for v in nics if v is not None and str(v).strip()]
    years = [v for v in years if v is not None and str(v).strip()]
    if (any(normalize_nic(v) != normalize_nic(nic) for v in returned)
            or any(not matches_year(v, year) for v in years)):
        return 'unavailable', None

    # A rejected lookup number can have no result year. Any returned identity
    # must still match, and contradictory grades must never be discarded as a skip.
    if status == 404 and invalid_number_notice(data.get('errMsge')):
        if data.get('subjectResults') or has_other_error(data):
            return 'unavailable', None
        return 'invalid_number', None

    # Other no-result messages require a verified year.
    if not years or status not in (200, 400, 404, 422):
        return 'unavailable', None
    if re.search(r'(invalid|incorrect) (nic|index)|no (results?|records?) (were )?found|(nic|record|result) not found', low):
        return 'invalid', None
    if status != 200 or message:
        return 'unavailable', None
    lines = [f'Year: {year}']
    if returned:
        lines.append(f'NIC Number: {normalize_nic(nic)}')
    for label, key in (('Name', 'name'), ('Index Number', 'indexNo'), ('District', 'district'),
                       ('District Rank', 'districtRank'), ('Island Rank', 'islandRank'),
                       ('Z-Score', 'zScore'), ('Subject Stream', 'stream')):
        value = data.get(key)
        if value is None or not str(value).strip():
            value = extras.get(normalize_subject_key(label), extras.get(key.upper()))
        if value is not None and str(value).strip():
            lines.append(f'{label}: {normalize_spaces(str(value))}')
    lines.append('Subject Results')
    if not isinstance(data.get('subjectResults'), list):
        return 'unavailable', None
    subjects = [i for i in data['subjectResults']
                if isinstance(i, dict) and i.get('subjectName') and i.get('subjectResult') is not None
                and str(i['subjectResult']).strip()]
    if not subjects:
        return 'unavailable', None
    for item in subjects:
        # Keep each API pair on one line so unknown names cannot shift other grades.
        grade = item['subjectResult']
        if isinstance(grade, float) and grade.is_integer():
            grade = int(grade)
        lines.append(normalize_spaces(str(item['subjectName'])) + ' ' + normalize_spaces(str(grade)))
    return ('ok' if returned else 'review'), '\n'.join(lines)


class DirectSession:
    def __init__(self, owner, core, solver, emit, label, get=http_get):
        self.owner, self.core, self.solver, self.emit, self.label, self.get = owner, core, solver, emit, label, get
        solver.client.page_url = PAGE_URL

    def log(self, text):
        self.emit(WorkerEvent('log', {'text': f'{self.label}: {text}'}))

    def pause(self, reason, kind='service_connection'):
        self.owner.pause_collection(reason, kind, self.emit)
        raise self.core.StopRequested()

    def fetch(self, nic, config, stop, skip, captcha_ready):
        if self.owner.pause.is_set():
            raise self.core.StopRequested()
        started = time.monotonic()
        try:
            token = self.solver.solve({'sitekey': os.environ.get('HCAPTCHA_SITEKEY') or SITEKEY},
                                      stop, skip, timeout=min(120, config.captcha_timeout))
        except Interrupted as exc:
            if exc.kind == 'stop':
                raise self.core.StopRequested()
            raise self.core.SkipCurrentRow('Skipped from the GUI.')
        except LimitReached as exc:
            if isinstance(exc, ChargeUnconfirmed):
                record_failure('billing', 'billing_unconfirmed')
            self.owner.pause_at_limit(exc, self.emit)
            raise self.core.StopRequested()
        except ServiceError as exc:
            exc.report()
            if self.solver.budget.snapshot()['blocked']:
                self.owner.pause_at_limit(ChargeUnconfirmed(str(exc) + ' The final charge is unknown.'), self.emit)
                raise self.core.StopRequested()
            self.pause(str(exc), 'automatic_timeout' if exc.code == 'solve_timeout' else 'service_connection')
        solved = time.monotonic()
        self.core.check_controls(stop, skip)
        try:
            status, raw = self.get(nic, token, config.exam_year)
        except (OSError, HTTPException):
            self.core.check_controls(skip_event=skip)
            record_failure('result wait', 'result_timeout', wait_limit_s=TIMEOUT)
            self.pause('The results API did not respond. The student remains pending.', 'submission_timeout')
        elapsed = time.monotonic() - solved
        self.log(f'solve {solved - started:.1f}s, results API {elapsed:.1f}s '
                 f'(HTTP {status}), charge {self.solver.last_charge} credits.')
        # A skip can arrive while the blocking request is in progress.
        self.core.check_controls(skip_event=skip)
        kind, text = classify(status, raw, nic, config.exam_year)
        if kind in ('ok', 'review'):
            return text
        # Expected skips already have a saved row note and an activity entry.
        if kind == 'invalid_number':
            raise self.core.SiteNoResults('Results service rejected the lookup number (HTTP 404). Check the NIC and exam year.')
        if kind == 'invalid':
            raise self.core.SiteNoResults('The results service has no result for this NIC.')
        detail = record_result_error(kind, raw, http_status=status, elapsed_ms=round(elapsed * 1000))
        self.pause(detail, 'result_response')

    def close(self):
        pass
