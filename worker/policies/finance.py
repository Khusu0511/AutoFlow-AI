"""Trusted finance expectations, derived from the selected portal source, never model memory."""
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from ..errors import ToolInputError

VERSION = 'finance-v1.1'
PAYABLE = 'payables'
PURCHASE = 'purchase_requests'
FIELDS = {
    PAYABLE: ('vendor', 'invoice_no', 'amount_cents', 'due_date', 'status'),
    PURCHASE: ('vendor', 'item', 'unit_price_cents', 'quantity'),
}


def cents(value):
    try:
        raw = str(value).strip()
        if not re.fullmatch(r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?', raw):
            raise ValueError
        amount = Decimal(raw.replace(',', '')) * 100
        if 0 < amount <= 2**63 - 1:
            return int(amount)
    except (ValueError, InvalidOperation):
        pass
    raise ToolInputError('Expected a positive amount with at most two decimal places.')


def normalize(operation, body):
    """Canonicalize exactly the values the destination will receive."""
    if not isinstance(body, dict):
        raise ToolInputError('Expected a JSON object.')
    if operation == PAYABLE and set(body) == {'vendor', 'invoice_no', 'amount', 'due_date'}:
        return dict(vendor=body['vendor'], invoice_no=body['invoice_no'],
                    amount_cents=cents(body['amount']), due_date=date.fromisoformat(body['due_date']).isoformat(),
                    status='pending')
    if operation == PURCHASE and set(body) == {'vendor', 'item', 'unit_price', 'quantity'}:
        if type(body['quantity']) is int and body['quantity'] > 0:
            return dict(vendor=body['vendor'], item=body['item'],
                        unit_price_cents=cents(body['unit_price']), quantity=body['quantity'])
    raise ToolInputError('Invalid transaction fields. Request IDs are assigned by the worker.')


def choose(options, question, ask):
    if len(options) == 1:
        return options[0]
    if not options:
        raise ToolInputError('No matching source record. Stop and report blocked.')
    selected = ask(question, options)
    if selected not in options:
        raise ToolInputError('Selection required before proceeding.', 'user_denied')
    return selected


@dataclass
class FinancePolicy:
    goal: str
    operation: str = field(init=False, default='')
    operation_id: str = field(default_factory=lambda: uuid4().hex)
    selection: dict = field(default_factory=dict)
    expected: dict = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)
    downloads: dict = field(default_factory=dict)
    record_id: int | None = None
    outcome: str | None = None
    stopped: bool = False
    submitted: bool = False

    def __post_init__(self):
        text = self.goal.lower()
        if re.search(r"\b(pay|paid|delete|cancel|update|remove|transfer|refund|all invoices|send|email|"
                     r"not|never|don't|without|preview|simulate)\b", text):
            return
        if re.search(r'\binvoices?\b', text) and re.search(r'\b(enter|record|add|create|save|post)\b', text):
            if 'purchase request' not in text:
                self.operation = PAYABLE
        elif ('purchase request' in text and re.search(r'\b(create|submit|enter|raise)\b', text)
              and re.search(r'\b(cheapest|lowest)\b', text)):
            self.operation = PURCHASE

    @property
    def fields(self):
        return FIELDS.get(self.operation, ())

    def select(self, catalog, ask):
        if self.selection:
            return self.selection
        if self.operation == PURCHASE:
            return self._select_quote(catalog, ask)
        if self.operation != PAYABLE:
            return {}
        match = re.search(r'\b(?:from|for)\s+(?:the\s+)?(.+?)(?=\s+(?:and|to|into|in)\s|[,?.!]|$)',
                          self.goal, re.I)
        # Resolve exact names before prefixes (Globex Corp and Globex Corporation).
        requested = match[1].strip() if match else ''
        names = [v['name'] for v in catalog]
        exact = [name for name in names if name.casefold() == requested.casefold()]
        candidates = [name for name in names if name.casefold().startswith(requested.casefold())]
        vendor = choose(exact or candidates, 'Which vendor should be used?', ask)
        invoices = next(v['invoices'] for v in catalog if v['name'] == vendor)
        # The authenticated index spans every portal page. It contains no invoice amounts.
        number = re.search(r'\bINV-[\w-]+', self.goal, re.I)
        if number:
            candidates = [r for r in invoices if r['no'].casefold() == number[0].casefold()]
        elif invoices and re.search(r'\b(latest|newest|most recent)\b', self.goal, re.I):
            latest = max(r['date'] for r in invoices)
            candidates = [r for r in invoices if r['date'] == latest]
        else:
            candidates = invoices
        question = (f'{vendor} invoices share the latest date. Which one?'
                    if len({r['date'] for r in candidates}) == 1 else 'Which invoice?')
        selected = choose([r['no'] for r in candidates], question, ask)
        invoice = next(r for r in candidates if r['no'] == selected)
        self.selection = dict(vendor=vendor, invoice_no=selected, invoice_date=invoice['date'],
                              document_id=invoice['id'])
        return self.selection

    def _select_quote(self, catalog, ask):
        item = re.search(r'\bitem\s+([\w-]+)', self.goal, re.I)
        qty = re.search(r'\b(\d+)\s+units?\b', self.goal, re.I)
        if not item or not qty or int(qty[1]) <= 0:
            raise ToolInputError('Specify an item and quantity in units.')
        quantity = int(qty[1])
        offers = [(cents(q['unit_price']), v['name'], q['item']) for v in catalog for q in v['quotes']
                  if q['item'].casefold() == item[1].casefold() and q['min_qty'] <= quantity]
        if not offers:
            raise ToolInputError('No qualifying offers.')
        price, _, code = min(offers)
        vendor = choose([v for p, v, _ in offers if p == price], 'Which tied supplier?', ask)
        self.expected = dict(vendor=vendor, item=code, quantity=quantity, unit_price_cents=price)
        self.selection = dict(self.expected)
        self.evidence = {'source': 'Vendor Portal quotes', 'eligible_offers': offers}
        return self.selection

    def bind_pdf(self, path, fields):
        if self.operation != PAYABLE or not self.selection:
            return
        if self.downloads.get(str(path)) != self.selection['document_id']:
            raise ToolInputError('Document does not belong to the selected invoice.')
        values = {k: f['value'] for k, f in fields.items()}
        if any(values.get(k) != self.selection[k] for k in ('vendor', 'invoice_no', 'invoice_date')):
            raise ToolInputError('Invoice identity conflicts with the portal. Review the source.')
        if values.get('currency') != 'USD' or not {'amount_due', 'due_date'} <= values.keys():
            raise ToolInputError('Missing fields or unsupported currency. Review the source.')
        expected = dict(vendor=values['vendor'], invoice_no=values['invoice_no'],
                        amount_cents=values['amount_due'], due_date=values['due_date'], status='pending')
        if self.expected and self.expected != expected:
            self.stopped = True
            raise ToolInputError('Source changed. Manual review required.')
        self.expected, self.evidence = expected, fields
