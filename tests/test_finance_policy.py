"""Business contracts, decisions and reconciliation without a server or model key."""
import json
import time

import pytest

from env.seed import build, invoice_lines
from worker import config
from worker.asking import file_ask, scripted_ask, write_json
from worker.context import CTX
from worker.errors import ToolInputError
from worker.gate import check_gate, consume
from worker.memory import Memory
from worker.policies import ledger
from worker.policies.finance import FinancePolicy, PAYABLE, cents
from worker.tools import REGISTRY
from worker.tools.files import invoice_fields
from worker.tools.guard import check_url
from worker.verifier import display_verdict, verify

FORM = dict(vendor='Acme Supplies', invoice_no='INV-0412', amount='4,250.00', due_date='2026-11-19')
ARGS = dict(url=config.FINANCEDESK_URL + '/api/payables', body=json.dumps(FORM))
ROW = dict(id=19, vendor='Acme Supplies', invoice_no='INV-0412', amount_cents=425000,
           due_date='2026-11-19', status='pending')


@pytest.fixture
def invoice(monkeypatch):
    mem = Memory('Find the latest invoice from Acme Supplies and enter it in FinanceDesk.')
    CTX.memory = mem
    mem.plan = ['inspect', 'enter']
    catalog = build()['vendors']
    mem.policy.select(catalog, scripted_ask({}))
    inv = catalog[0]['invoices'][-1]
    page = '\n'.join(invoice_lines('Acme Supplies', inv))
    fields = invoice_fields([page], '8.pdf', 'text', {})
    mem.policy.downloads['8.pdf'] = inv['id']
    mem.policy.bind_pdf('8.pdf', fields)
    monkeypatch.setattr(ledger, 'read_rows', lambda policy: [])
    return mem


def test_trusted_check_survives_replan_and_outage(invoice, monkeypatch):
    class Unavailable:
        def judge(self, payload):
            raise RuntimeError('offline')

    invoice.remember('amount_due', '5000', 'pretend.pdf', 1.0)
    REGISTRY['set_plan'].fn(['change'], [{'description': 'health', 'tool': 'http_get',
                                         'args_json': json.dumps({'url': config.FINANCEDESK_URL + '/health'})}])
    monkeypatch.setattr(ledger, 'read_rows', lambda policy: [dict(ROW)])
    result = verify(invoice, Unavailable())
    assert result['pass'] and result['required_checks'] == result['completed_checks'] == 7
    assert invoice.policy.record_id == 19
    assert invoice.policy.evidence['amount_due']['value'] == 425000
    REGISTRY['set_plan'].fn(['change'], [])
    monkeypatch.setattr(ledger, 'read_rows', lambda policy: [dict(ROW, amount_cents=500000)])
    failed = verify(invoice)
    assert failed['status'] == 'FAILED' and 'mismatch_amount_cents' in failed['reason_codes']
    assert check_gate(REGISTRY['http_post'], ARGS, invoice, scripted_ask({}))['error_class'] == 'review_required'


@pytest.mark.parametrize('changes', [
    {'vendor': 'Other'}, {'invoice_no': 'INV-0411'}, {'status': 'paid'}, {'due_date': '2026-11-20'},
    {'amount_cents': 425000.0}, {'id': 0},
])
def test_exact_fields_required(invoice, monkeypatch, changes):
    monkeypatch.setattr(ledger, 'read_rows', lambda policy: [dict(ROW, **changes)])
    assert verify(invoice)['status'] == 'FAILED'


def test_duplicate_fails_but_unreadable_ledger_is_inconclusive(invoice, monkeypatch):
    def offline(policy):
        raise TimeoutError

    monkeypatch.setattr(ledger, 'read_rows', offline)
    assert verify(invoice)['status'] == 'INCONCLUSIVE'
    assert check_gate(REGISTRY['http_post'], ARGS, invoice, scripted_ask({}))['error_class'] == 'review_required'
    monkeypatch.setattr(ledger, 'read_rows', lambda policy: [ROW, ROW])
    assert verify(invoice)['status'] == 'FAILED'


def test_remember_and_unregistered_file_are_not_proof(invoice):
    policy = invoice.policy
    with pytest.raises(ToolInputError):
        policy.bind_pdf('different.pdf', policy.evidence)
    policy.evidence = {}
    invoice.remember('invoice', 'INV-0412', '8.pdf', 1)
    assert verify(invoice)['status'] == 'INCONCLUSIVE'
    assert check_gate(REGISTRY['http_post'], ARGS, invoice, scripted_ask({}))['error_class'] == 'ungrounded_args'


@pytest.mark.parametrize('mode', ['auto', 'writes', 'all'])
@pytest.mark.parametrize('channel', ['api', 'browser'])
def test_exact_approval_required_then_consumed_once(invoice, mode, channel):
    prompts = []
    CTX.last_snapshot = dict(url=config.FINANCEDESK_URL + '/new', elements=[
        dict(id=2, label='Different label', type='submit', form='/new', fields=FORM)])
    tool, args = ('http_post', ARGS) if channel == 'api' else ('browser_click', {'id': 2})

    def approve(q, options):
        prompts.append(q)
        return 'approve'

    assert check_gate(REGISTRY[tool], args, invoice, approve, mode) is None
    assert len(prompts) == 1 and all(k in prompts[0] for k in ('INV-0412', '4250.00', '2026-11-19', '8.pdf'))
    assert invoice.decisions[0]['decision'] == 'approved'
    assert consume(invoice, PAYABLE, invoice.policy.expected, channel) == invoice.policy.operation_id
    with pytest.raises(ToolInputError):
        consume(invoice, PAYABLE, invoice.policy.expected, channel)


@pytest.mark.parametrize('change', ['amount', 'expiry', 'run_id', 'channel', 'action_id', 'policy_version'])
def test_changed_or_expired_decision_cannot_submit(invoice, change):
    assert check_gate(REGISTRY['http_post'], ARGS, invoice, lambda *_: 'approve') is None
    fields = dict(invoice.policy.expected)
    if change == 'amount':
        fields['amount_cents'] += 1
    elif change == 'expiry':
        invoice.pending_action['expires_at'] = time.time() - 1
    else:
        invoice.pending_action[change] = 'another'
    with pytest.raises(ToolInputError):
        consume(invoice, PAYABLE, fields, 'api')
    assert not invoice.policy.submitted


def test_wrong_amount_or_client_supplied_key_never_reaches_reviewer(invoice):
    for fields in (dict(FORM, amount='5000.00'), dict(FORM, idempotency_key='arbitrary')):
        args = dict(ARGS, body=json.dumps(fields))
        assert check_gate(REGISTRY['http_post'], args, invoice, lambda *_: pytest.fail('unexpected approval'))
        assert not REGISTRY['http_post'].is_idempotent(args)
    assert not invoice.policy.submitted


def test_file_ask_rejects_stale_answer(tmp_path):
    write_json(tmp_path / 'answer.json', dict(answer='approve', question_id='old', run_id='run'))
    request = dict(run_id='run', question_id='new', expires_at=time.time() + 1)
    decision = file_ask(tmp_path, poll=0.01, timeout=0.05).request('Review', ['approve', 'deny'], request)
    assert decision == 'deny'


def test_login_is_scoped_and_never_returns_credentials(tmp_path, monkeypatch):
    import httpx
    from worker.agent import run
    from worker.llm import ScriptedLLM
    from worker.tools import api, browser

    password = 'fake-credential-for-this-test'
    session = 'fake-session-value'
    monkeypatch.setitem(config.CREDENTIALS, 'financedesk', ('test-clerk', password))

    def login(request):
        assert str(request.url) == config.FINANCEDESK_URL + '/api/login'
        assert json.loads(request.content)['password'] == password
        return httpx.Response(200, headers={'set-cookie': 'fd_session=' + session})

    class Browser:
        def session(self, system, token):
            assert system == 'financedesk' and token == session

    class Inspect(ScriptedLLM):
        def create(self, system, tools, messages):
            for secret in (password, session):
                assert secret not in str((system, tools, messages))
            return super().create(system, tools, messages)

    def policy():
        result = yield ('login', {'system': 'financedesk'})
        assert result[0]['data'] == {'authenticated': 'financedesk'}
        yield ('finish', {'status': 'blocked', 'summary': 'Login only'})

    with httpx.Client(transport=httpx.MockTransport(login)) as client:
        monkeypatch.setattr(api, 'client', lambda: client)
        monkeypatch.setattr(browser, 'get_browser', Browser)
        result = run('Log in', llm=Inspect(policy), run_dir=tmp_path)
    assert result['summary'] == 'Login only'
    for path in tmp_path.glob('*.json*'):
        assert password not in path.read_text() and session not in path.read_text()


def test_approval_timeout_never_submits(invoice, monkeypatch):
    monkeypatch.setattr('worker.gate.APPROVAL_SECONDS', -1)
    result = check_gate(REGISTRY['http_post'], ARGS, invoice, lambda *_: 'approve')
    assert result['error_class'] == 'user_denied'
    assert invoice.decisions[0]['decision'] == 'expired'
    assert not invoice.pending_action and not invoice.policy.submitted


def test_tie_and_ambiguous_vendor_are_distinct_from_approval():
    answers = []

    def choose(q, options):
        answers.append(options)
        return options[0]

    policy = FinancePolicy('Find invoices for Globex and enter the latest one into FinanceDesk.')
    selection = policy.select(build()['vendors'], choose)
    assert answers == [['Globex Corp', 'Globex Corporation'], ['INV-G-201', 'INV-G-202']]
    assert selection['invoice_no'] == 'INV-G-201' and not policy.submitted


def test_quote_minimum_quantity():
    policy = FinancePolicy('Create a purchase request for 10 units of item A-100 with the cheapest supplier.')
    selection = policy.select(build()['vendors'], scripted_ask({}))
    assert selection['vendor'] == 'Globex Corporation' and selection['unit_price_cents'] == 1210


def test_prompt_only_criteria_cannot_execute_control_tools(invoice):
    for name in ('login', 'set_plan', 'remember', 'ask_user', 'browser_download'):
        with pytest.raises(ToolInputError):
            REGISTRY['set_plan'].fn(['change'], [dict(tool=name, args_json='{}')])
    assert 'get_credentials' not in REGISTRY


@pytest.mark.parametrize('path', ['/_admin/reset', '/_admin/faults', '/api/login', '/api/payables/1/mark_paid'])
def test_unauthorized_operations_blocked(path):
    for method in ('GET', 'POST'):
        with pytest.raises(ToolInputError):
            check_url(config.FINANCEDESK_URL + path, method)


def test_legacy_result_not_promoted():
    assert display_verdict({'verification_passed': True, 'weak_verification': True}) == 'UNCONFIRMED'
    assert display_verdict({'verification_status': 'VERIFIED', 'verification_passed': False}) == 'INCONCLUSIVE'


def test_another_operations_row_cannot_confirm_a_write(invoice, monkeypatch):
    invoice.policy.submitted = True
    monkeypatch.setattr(ledger, 'read_rows', lambda _: [dict(ROW, idempotency_key='different')])
    assert verify(invoice)['reason_codes'] == ['mismatch_operation_id']


def test_existing_record_id_must_be_stable(invoice, monkeypatch):
    invoice.policy.record_id = 3
    monkeypatch.setattr(ledger, 'read_rows', lambda _: [ROW])
    assert verify(invoice)['reason_codes'] == ['mismatch_id']


def test_api_submits_normalized_amount_only_after_approval(invoice, monkeypatch):
    import httpx
    from worker.tools import api

    requests = []

    def capture(request):
        requests.append(json.loads(request.content))
        return httpx.Response(201, json={'id': 12})

    with httpx.Client(transport=httpx.MockTransport(capture)) as client:
        monkeypatch.setattr(api, 'client', lambda: client)
        assert check_gate(REGISTRY['http_post'], ARGS, invoice, lambda *_: 'approve') is None
        api.http_post(**ARGS)
        assert requests == [dict(FORM, amount='4250.00', idempotency_key=invoice.policy.operation_id)]
        with pytest.raises(ToolInputError):
            api.http_post(**ARGS)
        assert len(requests) == 1


@pytest.mark.parametrize('goal', ['Do not enter the Acme invoice', 'Enter an invoice and email the receipt',
                                  'Show the cheapest purchase request', 'Enter and pay an invoice'])
def test_unsupported_goal_cannot_authorize_a_payment(goal):
    assert not FinancePolicy(goal).operation


def test_invalid_amounts_and_conflicting_extraction():
    for value in ('1.009', '-0.01', '0', 'Infinity', '2,1.00', 'NaN'):
        with pytest.raises(ToolInputError):
            cents(value)
    with pytest.raises(ToolInputError):
        invoice_fields(['Amount Due: 4,250.00', 'Amount Due: 5,000.00'], 'invoice.pdf', 'text', {})
