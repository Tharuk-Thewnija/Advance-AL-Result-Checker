"""Direct API mode: NoneCAP token, then one GET to the results service. No Chrome."""
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from http.client import HTTPException

from al_results.api_results import classify, inspect_result
from al_results.errors import SKIP_NOTES, network_outcome
from al_results.failure_report import failure_summary, record_failure, record_result_error
from al_results.models import WorkerEvent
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


class DirectSession:
    def __init__(self, owner, core, solver, emit, label, get=None):
        self.owner, self.core, self.solver, self.emit, self.label = owner, core, solver, emit, label
        self.get = get or http_get
        solver.client.page_url = PAGE_URL

    def log(self, text):
        self.emit(WorkerEvent('log', {'text': f'{self.label}: {text}'}))

    def pause(self, reason, kind='service_connection'):
        self.owner.pause_collection(reason, kind, self.emit)
        raise self.core.StopRequested()

    def fetch(self, nic, config, stop, skip):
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
                record_failure('billing', 'billing_unconfirmed')
                self.owner.pause_at_limit(ChargeUnconfirmed(str(exc) + ' The final charge is unknown.'), self.emit)
                raise self.core.StopRequested()
            detail = failure_summary(f"NoneCAP {exc.operation or 'verification'}", exc.cause,
                                     exc.http_status, exc.elapsed_ms, exc.credits_charged)
            self.pause(detail, 'automatic_timeout' if exc.code == 'solve_timeout' else 'service_connection')
        solved = time.monotonic()
        self.core.check_controls(stop, skip)
        try:
            status, raw = self.get(nic, token, config.exam_year)
        except (OSError, HTTPException) as exc:
            self.core.check_controls(skip_event=skip)
            code = network_outcome(exc)
            elapsed_ms = round((time.monotonic() - solved) * 1000)
            timeout = code == 'timeout'
            record_failure('result wait', 'result_timeout' if timeout else code, code=code,
                           elapsed_ms=elapsed_ms, wait_limit_s=TIMEOUT if timeout else None,
                           credits_charged=self.solver.last_charge)
            detail = failure_summary('Results API', code, elapsed_ms=elapsed_ms,
                                     credits_charged=self.solver.last_charge)
            self.pause(detail, 'submission_timeout' if timeout else 'result_response')
        elapsed = time.monotonic() - solved
        self.log(f'solve {solved - started:.1f}s, results API {elapsed:.1f}s '
                 f'(HTTP {status}), charge {self.solver.last_charge} credits.')
        # A skip can arrive while the blocking request is in progress.
        self.core.check_controls(skip_event=skip)
        code, card, details = inspect_result(status, raw, nic, config.exam_year)
        if card is not None:
            return card
        if code in SKIP_NOTES:
            raise self.core.SiteNoResults(SKIP_NOTES[code])
        detail = record_result_error(code, http_status=status, elapsed_ms=round(elapsed * 1000),
                                     credits_charged=self.solver.last_charge, details=details)
        self.pause(detail, 'result_response')
