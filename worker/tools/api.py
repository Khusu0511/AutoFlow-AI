"""Scoped sessions and approved FinanceDesk operations. Never blindly replay a POST."""
import httpx

from .. import config
from ..context import CTX
from ..errors import HttpError, ToolInputError
from ..gate import consume
from ..policies.finance import normalize
from .base import json_arg, obj, tool
from .guard import check_url


def client():
    if CTX.http is None:
        CTX.http = httpx.Client(timeout=15, follow_redirects=False, trust_env=False)
    return CTX.http


def _result(r):
    try:
        body = r.json()
    except ValueError:
        body = r.text[:3000]
    if r.status_code >= 400:
        raise HttpError(r.status_code, body)
    if r.is_redirect:
        raise ToolInputError('Unexpected redirect. Use login for this system.', 'session_expired')
    return {'status': r.status_code, 'body': body}


@tool('login', 'Authenticate to vendor_portal or financedesk in browser and API. '
      'Vendor login resolves the requested invoice or qualifying quote from the portal.',
      obj({'system': {'type': 'string', 'enum': ['vendor_portal', 'financedesk']}}))
def login(system):
    from .browser import get_browser
    if system not in config.CREDENTIALS:
        raise ToolInputError('Unknown login destination.')
    user, password = config.CREDENTIALS[system]
    vendor = system == 'vendor_portal'
    if vendor:
        r = client().post(config.VENDOR_URL + '/login', data={'email': user, 'password': password})
    else:
        r = client().post(config.FINANCEDESK_URL + '/api/login', json={'username': user, 'password': password})
    name = 'vp_session' if vendor else 'fd_session'
    token = r.cookies.get(name)
    if not token:
        raise HttpError(r.status_code, 'Login unsuccessful.')
    CTX.memory.secrets.add(token)
    get_browser().session(system, token)
    result = {'authenticated': system}
    if vendor:
        catalog = _result(client().get(config.VENDOR_URL + '/api/source-index'))['body']
        result['selection'] = CTX.memory.policy.select(catalog, CTX.ask)
    return result


@tool('http_get', 'Read an approved portal or FinanceDesk page or API.',
      obj({'url': {'type': 'string'}}))
def http_get(url):
    check_url(url)
    return _result(client().get(url))


def _post_risk(args):
    return 'irreversible' if '/mark_paid' in str(args.get('url')) else 'write'


@tool('http_post', 'Create a payable or purchase request. Supply the exact approved source fields. '
      'The worker manages transaction identifiers.',
      obj({'url': {'type': 'string'}, 'body': {'type': 'string', 'description': 'JSON object string'}}),
      risk=_post_risk, idempotent=False)
def http_post(url, body):
    check_url(url, 'POST')
    payload = json_arg(body, 'body')
    operation = url.rsplit('/', 1)[1]
    fields = normalize(operation, payload)
    key = consume(CTX.memory, operation, fields, 'api')
    # Submit exactly the canonical decimal that the operator saw.
    money = 'amount' if 'amount_cents' in fields else 'unit_price'
    value = fields[money + '_cents']
    body = {**payload, money: f'{value // 100}.{value % 100:02d}', 'idempotency_key': key}
    result = _result(client().post(url, json=body))
    CTX.memory.policy.record_id = result['body']['id']
    CTX.memory.policy.outcome = 'created'
    return result
