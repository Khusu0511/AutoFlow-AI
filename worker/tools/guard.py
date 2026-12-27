"""Restrict the operations available to the model, including on trusted hosts."""
import re
from urllib.parse import parse_qs, urlsplit

from .. import config
from ..errors import ToolInputError


def check_url(url, method='GET'):
    try:
        parts = urlsplit(url)
        origin = f'{parts.scheme}://{parts.netloc}'
        path = parts.path or '/'
        keys = set(parse_qs(parts.query, keep_blank_values=True))
        if parts.fragment or any(c.isspace() for c in url.split('?')[0]):
            raise ValueError
        if method == 'GET' and origin == config.VENDOR_URL:
            if (path in ('/', '/login', '/vendors', '/health') and not keys or
                    re.fullmatch(r'/vendors/\d+/invoices', path) and keys <= {'page'} or
                    re.fullmatch(r'/vendors/\d+/quotes', path) and keys <= {'item'}):
                return
        if origin == config.FINANCEDESK_URL:
            if method == 'POST' and path in ('/api/payables', '/api/purchase_requests') and not parts.query:
                return
            if method == 'GET' and (
                path in ('/', '/login', '/new', '/api/purchase_requests', '/health') and not keys or
                path == '/payables' and keys <= {'saved'} or
                path == '/api/payables' and keys <= {'invoice_no', 'vendor'} or
                re.fullmatch(r'/api/payables/\d+', path) and not keys
            ):
                return
    except (ValueError, TypeError, AttributeError):
        pass
    raise ToolInputError('Operation or destination not allowed.', 'blocked_url')
