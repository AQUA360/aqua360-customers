"""Codi de verificació d'una factura, per detectar-ne falsificacions.

És una signatura HMAC-SHA256 feta amb una clau secreta del servidor (INVOICE_VERIFICATION_KEY)
sobre les dades que no s'haurien de poder canviar: id, número complet, total i data d'emissió.
No es pot deduir ni calcular sense la clau, i qualsevol canvi en aquestes dades en canvia el codi.
Es calcula en el moment (no es guarda): el PDF i la pantalla sempre en mostren el mateix.
"""
import base64
import hashlib
import hmac
from decimal import Decimal

from django.conf import settings

CODE_LENGTH = 16
GROUP_SIZE = 4


def invoice_verification_message(invoice):
    """Text signat; None si la factura encara no té les dades definitives."""
    if not getattr(invoice, 'pk', None) or not invoice.serie_final or invoice.total_final is None:
        return None
    total = Decimal(invoice.total_final).quantize(Decimal('0.01'))
    issue_date = invoice.issue_date.isoformat() if invoice.issue_date else ''
    return '|'.join([str(invoice.pk), invoice.serie_final, str(total), issue_date])


def invoice_verification_code(invoice):
    """Codi tipus «7K2F-9QXM-4D8P-WB3H», o None si no es pot calcular (sense clau o sense dades)."""
    key = getattr(settings, 'INVOICE_VERIFICATION_KEY', '')
    message = invoice_verification_message(invoice)
    if not key or message is None:
        return None
    digest = hmac.new(key.encode(), message.encode(), hashlib.sha256).digest()
    code = base64.b32encode(digest).decode()[:CODE_LENGTH]
    return '-'.join(code[i:i + GROUP_SIZE] for i in range(0, CODE_LENGTH, GROUP_SIZE))


def is_valid_verification_code(invoice, code):
    """Compara un codi donat (amb o sense guions, en majúscules o minúscules) amb el real."""
    expected = invoice_verification_code(invoice)
    if not expected or not code:
        return False
    normalized = str(code).strip().upper().replace('-', '').replace(' ', '')
    return hmac.compare_digest(normalized, expected.replace('-', ''))
