"""Small NoneCAP HTTPS client. No key in URLs, redirects, logs or error messages."""
import json
from http.client import HTTPException
import re
import time
import urllib.error
import urllib.request
from uuid import UUID

from al_results.errors import MESSAGES, network_outcome, provider_cause
from al_results.failure_report import record_failure, record_step

BASE = 'https://api.nonecap.com'
FORM_URL = 'https://www.doenets.lk/examresults'
REQUEST_TIMEOUT = 30


class ServiceError(Exception):
    def __init__(self, code, *, uncertain=False, operation=None, outcome=None, http_status=None,
                 credits_charged=None):
        self.operation = operation
        self.outcome = outcome
        self.http_status = http_status
        self.code = code if isinstance(code, str) else 'service_error'
        self.uncertain = uncertain
        self.credits_charged = credits_charged
        self._reported = False
        self.cause = provider_cause(self.code, outcome, http_status)
        self.elapsed_ms = None
        super().__init__(MESSAGES[self.cause])

    def report(self, *, elapsed_ms=None, wait_limit_s=None):
        # The same exception can cross the client, solver and collector.
        if not self._reported or elapsed_ms is not None:
            self.elapsed_ms = elapsed_ms
            record_failure(self.operation or 'verification', self.outcome or self.code, code=self.cause,
                           http_status=self.http_status, elapsed_ms=elapsed_ms, wait_limit_s=wait_limit_s,
                           credits_charged=self.credits_charged)
            self._reported = True


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    page_url = FORM_URL

    def __init__(self, key, *, transport=None):
        key = key.strip()
        if not re.fullmatch(r'nc_live_[A-Za-z0-9_-]{32}', key):
            raise ServiceError('unauthorized')
        self._key = key
        self._transport = transport or self._http

    def _http(self, method, path, headers, body):
        request = urllib.request.Request(BASE + path, method=method, headers=headers,
                                        data=json.dumps(body).encode() if body is not None else None)
        status = None
        try:
            with urllib.request.build_opener(NoRedirects()).open(request, timeout=REQUEST_TIMEOUT) as response:
                status = response.status
                raw = response.read(1048577)
                try:
                    data = json.loads(raw)
                except (ValueError, RecursionError):
                    outcome = 'response_read_limit' if len(raw) == 1048577 else 'invalid_json'
                    raise ServiceError('network_error', uncertain=method == 'POST', outcome=outcome, http_status=status) from None
                if not isinstance(data, dict):
                    raise ServiceError('network_error', uncertain=method == 'POST', outcome='invalid_shape', http_status=status)
                return data
        except urllib.error.HTTPError as exc:
            code = 'service_error'
            try:
                code = json.loads(exc.read(65536)).get('error', {}).get('code', code)
            except (ValueError, RecursionError, AttributeError, OSError, HTTPException):
                pass
            finally:
                exc.close()
            # Never surface the service's raw message: it could echo a key/token.
            raise ServiceError(code, outcome='http_error', http_status=exc.code, uncertain=method == 'POST' and exc.code not in
                               (400, 401, 402, 403, 404, 413, 415, 422, 429)) from None
        except (OSError, ValueError, HTTPException) as exc:
            raise ServiceError('network_error', uncertain=method == 'POST',
                               outcome=network_outcome(exc), http_status=status) from None

    def _request(self, method, path, body=None, *, operation):
        started = time.monotonic()
        try:
            reply = self._transport(method, path, {'Authorization': 'Bearer ' + self._key,
                                                   'Content-Type': 'application/json'}, body)
        except ServiceError as exc:
            exc.operation = operation
            exc.report(elapsed_ms=round((time.monotonic() - started) * 1000), wait_limit_s=REQUEST_TIMEOUT)
            raise
        record_step(operation, 'ok', elapsed_ms=round((time.monotonic() - started) * 1000))
        return reply

    def balance(self):
        data = self._request('GET', '/v1/me', operation='balance check')
        value = data.get('credits_balance')
        if type(value) is not int or value < 0: raise ServiceError('invalid_response', operation='balance check')
        plan = data.get('plan')
        remaining = plan.get('remaining_today', 0) if isinstance(plan, dict) else 0
        return {'balance': value, 'plan_remaining': remaining if type(remaining) is int and remaining >= 0 else 0}

    def create(self, sitekey, *, rqdata='', enterprise=False, user_agent=''):
        try:
            UUID(sitekey)
        except (ValueError, TypeError, AttributeError):
            raise ServiceError('validation_error') from None
        body = dict(type='hcaptcha_enterprise' if rqdata or enterprise else 'hcaptcha', sitekey=sitekey, url=self.page_url)
        if rqdata: body['rqdata'] = rqdata
        if user_agent: body['user_agent'] = user_agent
        return self._request('POST', '/v1/solves', body, operation='solve creation')

    def _job_path(self, job):
        if not isinstance(job, str) or not re.fullmatch(r'solve_[A-Za-z0-9_-]{1,96}', job):
            raise ServiceError('invalid_response', uncertain=True)
        return '/v1/solves/' + job

    def get(self, job):
        return self._request('GET', self._job_path(job), operation='solve status check')

    def cancel(self, job):
        return self._request('DELETE', self._job_path(job), operation='cancellation')
