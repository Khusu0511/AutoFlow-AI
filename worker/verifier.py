"""Verify against application-owned checks. Model-selected observations never count as proof."""
from .memory import same_value
from .policies import ledger


def dig(obj, path):
    cur = obj
    for part in str(path).split('.'):
        if isinstance(cur, list):
            cur = cur[int(part)]
        elif isinstance(cur, dict):
            cur = cur[part]
        else:
            raise KeyError(part)
    return cur


def deterministic_match(observed, expect):
    """Compatibility helper for optional plan observations, never used for financial equality."""
    if not expect or 'equals' not in expect:
        return None
    try:
        got = dig(observed, expect['path']) if expect.get('path') else observed
    except (KeyError, IndexError, ValueError, TypeError):
        return False
    return same_value(got, expect['equals'])


def verify(mem, llm=None, trace=None):
    policy = mem.policy
    evidence, reasons = [], []
    required = len(policy.fields) + 2 if policy.fields else 0
    if policy.submitted:
        required += 1

    def check(name, expected, actual, match):
        evidence.append(dict(criterion=name, expected=expected, observed=actual, match=match))
        if match is not True:
            reasons.append(('missing_' if match is None else 'mismatch_') + name)

    if not required:
        reasons.append('unsupported_goal')
    elif not policy.evidence or set(policy.expected) != set(policy.fields):
        reasons.append('missing_source')
    else:
        for _ in range(2):
            try:
                rows = ledger.read_rows(policy)
                break
            except Exception:
                rows = None
        if rows is None:
            reasons.append('ledger_unavailable')
        else:
            check('record_count', 1, len(rows), len(rows) == 1)
            if len(rows) == 1:
                row = rows[0]
                rid = row.get('id')
                valid = type(rid) is int and rid > 0 and policy.record_id in (None, rid)
                check('id', policy.record_id or 'positive record ID', rid, valid if rid is not None else None)
                if policy.submitted:
                    key = row.get('idempotency_key')
                    check('operation_id', policy.operation_id, key,
                          None if key is None else key == policy.operation_id)
                for name in policy.fields:
                    actual, expected = row.get(name), policy.expected[name]
                    check(name, expected, actual, None if actual is None else
                          type(actual) is type(expected) and actual == expected)
                if not reasons:
                    policy.record_id = rid
                    if not policy.outcome:
                        policy.outcome = 'reconciled' if policy.submitted else 'already_present'

    completed = sum(e['match'] is not None for e in evidence)
    if any(e['match'] is False for e in evidence):
        status = 'FAILED'
        policy.stopped = True
    elif reasons or not required or completed != required or policy.stopped:
        status = 'INCONCLUSIVE'
    else:
        status = 'VERIFIED'
    if policy.stopped and not reasons:
        reasons.append('review_required')
    result = {'status': status, 'pass': status == 'VERIFIED', 'failures': reasons,
              'reason_codes': reasons, 'evidence': evidence, 'required_checks': required,
              'completed_checks': completed, 'live_checks': len(evidence), 'exact_checks': completed,
              'weak_verification': status == 'INCONCLUSIVE', 'judge_note': None}
    if trace:
        trace.log('verify', result={k: v for k, v in result.items() if k != 'evidence'})
    return result


def display_verdict(report):
    """Do not upgrade a historical boolean flag into a trusted verdict."""
    status = report.get('verification_status')
    if status == 'VERIFIED' and (report.get('weak_verification') or not report.get('verification_passed')):
        return 'INCONCLUSIVE'
    return status if status in ('VERIFIED', 'FAILED', 'INCONCLUSIVE') else 'UNCONFIRMED'
