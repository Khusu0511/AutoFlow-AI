"""Bind a single human decision to the transaction about to leave the worker."""
import time
from uuid import uuid4

from . import config
from .context import CTX
from .errors import HINTS, ToolInputError
from .policies import ledger
from .policies.finance import PAYABLE, VERSION, normalize

LOW_CONFIDENCE = 0.8
APPROVE = {'approve', 'approved', 'yes', 'y', 'ok'}
APPROVAL_SECONDS = 300


def _err(cls, hint, **extra):
    return {'ok': False, 'error_class': cls, 'hint': hint, **extra}


def form_fields(snapshot, element_id):
    for element in (snapshot or {}).get('elements', []):
        if str(element.get('id')) == str(element_id):
            if element.get('type') == 'submit' or element.get('form'):
                if (snapshot.get('url') != config.FINANCEDESK_URL + '/new' or
                        element.get('form') != '/new' or not element.get('fields')):
                    raise ToolInputError('Unrecognized form submission.', 'blocked_url')
                return element['fields']
            break
    return None


def transaction(name, args):
    if name == 'http_post':
        from .tools.guard import check_url
        from .tools.base import json_arg
        check_url(args.get('url'), 'POST')
        op = args['url'].rsplit('/', 1)[1]
        return op, normalize(op, json_arg(args.get('body'))), 'api'
    if name == 'browser_click':
        fields = form_fields(CTX.last_snapshot, args.get('id'))
        if fields is not None:
            return PAYABLE, normalize(PAYABLE, fields), 'browser'
    return None


def authorize(mem, ask, op, fields, channel):
    policy = mem.policy
    if policy.stopped or policy.submitted:
        return _err('review_required', 'No further transactions permitted in this run.')
    if not policy.evidence or op != policy.operation or fields != policy.expected:
        return _err('ungrounded_args', 'Transaction differs from selected source. Check the document or quote.')
    try:
        existing = ledger.read_rows(policy)
    except Exception:
        return _err('review_required', 'Unable to check prior transactions. Do not submit.')
    if existing:
        if len(existing) != 1 or any(existing[0].get(k) != v for k, v in fields.items()):
            policy.stopped = True
            return _err('review_required', 'A conflicting record exists. Stop for review.')
        policy.record_id = existing[0]['id']
        policy.outcome = 'already_present'
        return _err('duplicate', 'Matching record already present. Call finish without another write.')
    source = policy.evidence.get('amount_due', {}).get('artifact_id', 'Vendor Portal quotes')
    uncertain = [k for k, v in policy.evidence.items() if isinstance(v, dict)
                 and v.get('method') == 'ocr' and (v.get('confidence') or 0) < LOW_CONFIDENCE]
    request = dict(run_id=mem.run_id, question_id=uuid4().hex, action_id=policy.operation_id,
                   operation=op, arguments=fields.copy(), channel=channel, policy_version=VERSION,
                   destination=config.FINANCEDESK_URL, source=source, review_fields=uncertain,
                   expires_at=time.time() + APPROVAL_SECONDS)
    detail = (f"{fields['invoice_no']}, USD {fields['amount_cents'] // 100}.{fields['amount_cents'] % 100:02d}, "
              f"due {fields['due_date']}, pending" if op == PAYABLE else
              f"{fields['quantity']} x {fields['item']} at {fields['unit_price_cents']} cents each")
    prompt = f"Approve FinanceDesk {op} via {channel} for {fields['vendor']}, {detail}? Source: {source}."
    if uncertain:
        prompt += ' Review low-confidence fields: ' + ', '.join(uncertain)
    if hasattr(ask, 'request'):
        answer = ask.request(prompt, ['approve', 'deny'], request)
    else:
        answer = ask(prompt, ['approve', 'deny'])
    decision = 'expired' if time.time() >= request['expires_at'] else (
        'approved' if answer == 'approve' else 'denied')
    mem.decisions.append({**request, 'decision': decision, 'decided_at': time.time()})
    if decision != 'approved':
        policy.stopped = True
        return _err('user_denied', HINTS['user_denied'])
    mem.pending_action = request


def consume(mem, op, fields, channel):
    action, mem.pending_action = mem.pending_action, None
    policy = mem.policy
    if (not action or policy.stopped or policy.submitted or time.time() >= action['expires_at']
            or action['run_id'] != mem.run_id or action['action_id'] != policy.operation_id
            or action['operation'] != op or action['channel'] != channel or action['policy_version'] != VERSION
            or action['destination'] != config.FINANCEDESK_URL
            or action['arguments'] != fields or fields != policy.expected):
        policy.stopped = True
        raise ToolInputError('Missing, expired or changed approval.', 'review_required')
    policy.submitted = True
    return policy.operation_id


def check_gate(tool, args, mem, ask, approval_mode='auto'):
    risk = tool.risk_for(args)
    if risk == 'read':
        return None
    if not mem.plan:
        return _err('no_plan', HINTS['no_plan'])
    try:
        action = transaction(tool.name, args)
    except (ToolInputError, ValueError, TypeError, KeyError) as exc:
        return _err(getattr(exc, 'cls', 'bad_input'), 'Invalid or forbidden transaction.')
    if tool.name == 'browser_type':
        from .tools.browser import _is_password_field
        if _is_password_field(args.get('id')):
            return _err('blocked_url', 'Use scoped login.')
    if action:
        return authorize(mem, ask, *action)
    values = tool.values_to_ground(args)
    if any(not mem.grounded(v) for v in values):
        return _err('ungrounded_args', HINTS['ungrounded_args'])
    low = any(f.confidence < LOW_CONFIDENCE for v in values for _, f in mem.matching_facts(v))
    if risk == 'irreversible' or low or approval_mode == 'all':
        reason = 'low-confidence value' if low else 'write policy'
        answer = ask(f'Approve {tool.name} ({reason})?', ['approve', 'deny'])
        if str(answer).lower() not in APPROVE:
            return _err('user_denied', HINTS['user_denied'])
