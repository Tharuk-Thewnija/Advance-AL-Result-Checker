"""Shared, allowlisted causes for automatic collection. Never render raw exceptions."""
from http.client import IncompleteRead
import socket
import ssl
from urllib.error import URLError


SKIP_NOTES = {
    'invalid_number': 'Results service reported Invalid Index/NIC Number (HTTP 404)',
    'rejected_number': 'Results service rejected the lookup number.',
    'invalid': 'The results service has no result for this NIC.',
}

MESSAGES = {
    'timeout': 'Request timed out. Check the connection.',
    'dns_error': 'Could not resolve the server address. Check DNS and connectivity.',
    'tls_error': 'Secure connection failed. Check the system clock and network.',
    'connection_reset': 'Connection reset. Check the connection.',
    'connection_refused': 'Connection refused. Check service availability.',
    'incomplete_response': 'The response ended early. Check the connection.',
    'network_error': 'Network request failed. Check the connection.',
    'rate_limited': 'Rate limit reached. Wait before resuming.',
    'server_error': 'Server error. Wait before resuming.',
    'http_error': 'Unexpected HTTP response. Check the service.',
    'access_denied': 'Access denied. Check service access.',
    'unauthorized': 'NoneCAP rejected the API key. Check the key.',
    'insufficient_credits': 'NoneCAP credits or daily allowance exhausted. Check the balance.',
    'key_credit_limit_exceeded': 'NoneCAP key credit cap reached. Check the key limit.',
    'validation_error': 'NoneCAP rejected the challenge details. Check the service.',
    'solve_failed': 'NoneCAP did not return a usable token. Check solve history.',
    'solve_timeout': 'NoneCAP solve timed out. Check solve history.',
    'expired': 'NoneCAP reported an expired solve. Check solve history.',
    'cancelled': 'NoneCAP reported a cancelled solve. Check solve history.',
    'billing_unconfirmed': 'Charge unconfirmed. Check NoneCAP history or use Manual mode.',
    'captcha': 'Results service rejected verification. Check the lookup before resuming.',
    'nic_mismatch': 'Returned NIC differs. Grades discarded. Check the input.',
    'year_mismatch': 'Returned year differs. Grades discarded. Check the selected exam year.',
    'missing_year': 'Exam year missing. Check the selected year and service.',
    'conflicting_response': 'Conflicting results and error details. Check the service.',
    'unconfirmed_lookup': 'Lookup unconfirmed. Check the service and exam year.',
    'empty_response': 'Empty response. Check service availability.',
    'html_response': 'Received a web page instead of results. Check the service.',
    'invalid_json': 'Malformed JSON response. Check the service.',
    'invalid_shape': 'Unexpected response format. Check the service.',
    'response_read_limit': 'Response exceeded the size limit. Check the service.',
    'invalid_response': 'Unexpected response. Check the service.',
    'unknown': 'Unrecognized failure. Check the activity log.',
}


def network_outcome(error):
    reason = error.reason if isinstance(error, URLError) else error
    for error_type, name in ((TimeoutError, 'timeout'), (socket.gaierror, 'dns_error'),
                             (ssl.SSLError, 'tls_error'), (ConnectionResetError, 'connection_reset'),
                             (ConnectionRefusedError, 'connection_refused'), (IncompleteRead, 'incomplete_response')):
        if isinstance(reason, error_type):
            return name
    return 'network_error'


def http_cause(status):
    if status == 429:
        return 'rate_limited'
    if 500 <= status < 600:
        return 'server_error'
    if status in (401, 403):
        return 'access_denied'
    return 'http_error'


def provider_cause(code, outcome, status):
    # Provider strings are untrusted. Never accept a results-only code here.
    if code in ('unauthorized', 'insufficient_credits', 'key_credit_limit_exceeded',
                'rate_limited', 'validation_error', 'solve_timeout', 'solve_failed',
                'invalid_response', 'expired', 'cancelled'):
        return code
    if outcome == 'http_error' and status is not None:
        return 'unauthorized' if status == 401 else http_cause(status)
    if outcome in MESSAGES:
        return outcome
    return 'network_error' if code == 'network_error' else 'unknown'
