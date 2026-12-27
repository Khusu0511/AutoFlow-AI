"""The verifier has two fixed SELECTs and a separate read-only transaction."""
from .. import config
from .finance import PAYABLE, PURCHASE


def read_rows(policy):
    import mysql.connector

    if policy.operation == PAYABLE:
        sql = ('SELECT id, vendor, invoice_no, amount_cents, due_date, status, idempotency_key '
               'FROM payables WHERE vendor = %s AND invoice_no = %s LIMIT 2')
        args = (policy.expected['vendor'], policy.expected['invoice_no'])
    elif policy.operation == PURCHASE:
        sql = ('SELECT id, vendor, item, unit_price_cents, quantity, idempotency_key '
               'FROM purchase_requests WHERE idempotency_key = %s LIMIT 2')
        args = (policy.operation_id,)
    else:
        raise ValueError('Unsupported record type')
    with mysql.connector.connect(**config.VERIFIER_DB, connection_timeout=5) as connection:
        connection.start_transaction(readonly=True)
        with connection.cursor(dictionary=True) as cur:
            cur.execute(sql, args)
            rows = cur.fetchall()
    for row in rows:
        if 'due_date' in row:
            row['due_date'] = row['due_date'].isoformat()
    return rows
