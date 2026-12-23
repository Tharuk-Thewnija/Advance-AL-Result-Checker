"""Local, allowlisted timelines for automatic rows that encounter a failure."""
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import os
from threading import Lock
import time
from uuid import uuid4

from .checkpoints import app_data_dir
from .models import WorkerEvent
from .result_error import format_result_error, result_error_details


_current = ContextVar('failure_report_row', default=None)
_operations = {'balance check', 'solve creation', 'solve status check', 'cancellation',
               'verification', 'result wait', 'results API', 'billing'}
_outcomes = {'timeout', 'dns_error', 'tls_error', 'connection_reset', 'connection_refused',
             'incomplete_response', 'network_error', 'http_error', 'invalid_json', 'invalid_shape',
             'response_read_limit', 'invalid_response', 'solve_timeout', 'solve_failed', 'expired',
             'failed', 'cancelled', 'result_timeout', 'billing_unconfirmed', 'browser_error',
             'unauthorized', 'rate_limited', 'insufficient_credits', 'key_credit_limit_exceeded',
             'validation_error', 'widget_unavailable', 'token_not_applied', 'submit_unavailable',
             'unavailable', 'captcha'}
_steps = {'ok', 'retry', 'recovered', 'solve_received', 'result_visible',
          'cancelled', 'solved', 'expired', 'failed'}
_reasons = {'', 'automatic_limit', 'automatic_timeout', 'submission_timeout', 'result_response',
            'service_connection', 'billing_unconfirmed', 'browser_closed'}


def _cpu_times():
    """Return system idle and total ticks. Windows includes idle in kernel ticks."""
    if os.name == 'nt':
        import ctypes
        idle, kernel, user = (ctypes.c_uint64() for _ in range(3))
        if ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return idle.value, kernel.value + user.value


def _system_load(start):
    if os.name != 'nt':
        return {}
    import ctypes
    class MemoryStatus(ctypes.Structure):
        _fields_ = [('length', ctypes.c_uint32), ('load', ctypes.c_uint32),
                    ('sizes', ctypes.c_uint64 * 7)]
    usage = {}
    memory = MemoryStatus(ctypes.sizeof(MemoryStatus))
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
        usage['system_ram_percent'] = memory.load
    end = _cpu_times()
    if start and end and end[1] > start[1]:
        busy = 1 - (end[0] - start[0]) / (end[1] - start[1])
        usage['system_cpu_percent'] = max(0, min(100, round(100 * busy)))
    return usage


class _Row:
    def __init__(self, report, payload):
        self.report = report
        self.number = payload['position'] + 1
        self.worker = payload.get('worker', 1)
        self.started = time.monotonic()
        self.cpu = _cpu_times()
        self.recent = deque(maxlen=6)
        self.affected = False

    def record(self, failure, operation, outcome, *, result_details=None, **numbers):
        operation = operation if operation in _operations else 'unknown'
        if outcome not in (_outcomes if failure else _steps):
            outcome = 'unclassified'
        record = dict(operation=operation, outcome=outcome,
                      row_elapsed_ms=round((time.monotonic() - self.started) * 1000))
        for key in ('elapsed_ms', 'http_status', 'wait_limit_s'):
            if type(numbers.get(key)) is int:
                record[key] = numbers[key]
        if result_details is not None:
            record['response_type'], record['api_messages'] = result_details
        if not failure and (not self.affected or outcome == 'ok'):
            self.recent.append(record)
            return
        record.update(row=self.number, worker=self.worker, event='failure' if failure else 'step')
        if self.recent:
            record['recent'] = list(self.recent)
            self.recent.clear()
        if failure:
            self.affected = True
            record.update(_system_load(self.cpu))
        self.report.write(record)


class _BatchReport:
    def __init__(self, emit):
        self.emit = emit
        self.path = app_data_dir() / 'diagnostics' / f'failure-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}.jsonl'
        self.lock = Lock()
        self.has_failure = False

    def observe(self, event):
        # Both collectors emit current on the thread that will process that row.
        if event.kind == 'current':
            _current.set(_Row(self, event.payload))
        elif event.kind in ('finished', 'stopped', 'fatal') and self.has_failure:
            # The coordinator emits this after all workers finish, including any
            # priority change from an initial timeout to an uncertain charge.
            reason = event.payload.get('reason', '')
            self.write(dict(event='batch_end', outcome=event.kind,
                            reason=reason if reason in _reasons else 'unknown'))
        self.emit(event)

    def write(self, record):
        record.update(schema=2, utc=datetime.now(timezone.utc).isoformat(timespec='milliseconds'))
        with self.lock:
            self.has_failure = True
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open('a', encoding='utf-8') as target:
                    target.write(json.dumps(record) + '\n')
                location = f'Failure report: {self.path}'
            except OSError:
                location = 'The diagnostic file could not be saved.'
        if record['event'] == 'failure' or record['outcome'] == 'recovered':
            summary = (f"Worker {record['worker']}, row {record['row']}: "
                       f"{record['operation']} — {record['outcome']}")
            if 'http_status' in record:
                summary += f" (HTTP {record['http_status']})"
            if 'response_type' in record:
                summary += ' · ' + format_result_error(record['response_type'], record['api_messages'])
            self.emit(WorkerEvent('log', {'text': f'{summary}. {location}'}))
        elif record['event'] == 'batch_end':
            self.emit(WorkerEvent('log', {'text': location}))


@contextmanager
def capture_failures(emit):
    report = _BatchReport(emit)
    token = _current.set(None)
    try:
        yield report.observe
    finally:
        _current.reset(token)


def record_failure(operation, outcome, *, elapsed_ms=None, http_status=None, wait_limit_s=None):
    current = _current.get()
    if current is not None:
        current.record(True, operation, outcome, elapsed_ms=elapsed_ms,
                       http_status=http_status, wait_limit_s=wait_limit_s)


def record_result_error(outcome, raw, *, http_status, elapsed_ms):
    """Report every affected worker, even if another worker already paused the batch."""
    details = result_error_details(raw)
    current = _current.get()
    if current is not None:
        current.record(True, 'results API', outcome, http_status=http_status,
                       elapsed_ms=elapsed_ms, result_details=details)
    row = f'Row {current.number} · ' if current else ''
    return f'{row}Results API (HTTP {http_status}) · {format_result_error(*details)}'


def record_step(operation, outcome, *, elapsed_ms=None):
    current = _current.get()
    if current is not None:
        current.record(False, operation, outcome, elapsed_ms=elapsed_ms)
