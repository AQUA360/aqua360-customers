"""Codi de verificació dels documents que s'envien al client (factures, documents de pagament...).

És una signatura HMAC-SHA256 feta amb una clau secreta del servidor (DOCUMENT_VERIFICATION_KEY, per
defecte derivada de SECRET_KEY) sobre les dades que no s'haurien de poder canviar del document, més
el tipus de document. No es pot deduir ni calcular sense la clau, i qualsevol canvi en aquestes dades
en canvia el codi. Es calcula en el moment (no es guarda): el PDF i la pantalla sempre en mostren el mateix.

Es passa a les plantilles dels PDF com a `verification_code`; les plantilles per defecte no el mostren,
només les que el client tingui personalitzades amb {{ verification_code }}.
"""
import base64
import hashlib
import hmac
import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.conf import settings

CODE_LENGTH = 16
GROUP_SIZE = 4


def _normalize_part(part):
    """Importes amb dos decimals (12.5 i Decimal('12.50') signen igual); la resta, text."""
    if part is None:
        return ''
    if isinstance(part, (Decimal, float, int)) and not isinstance(part, bool):
        try:
            return str(Decimal(str(part)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
        except InvalidOperation:
            return str(part)
    if isinstance(part, (datetime.date, datetime.datetime)):
        return part.isoformat()
    return str(part)


def document_verification_code(kind, *parts):
    """Codi tipus «7K2F-9QXM-4D8P-WB3H» d'un document, o None si falten dades o clau.

    `kind` distingeix els tipus de document (el mateix import a una factura i a un justificant
    no dona el mateix codi). `parts` són les dades que se signen, en ordre.
    """
    key = getattr(settings, 'DOCUMENT_VERIFICATION_KEY', '')
    if not key:
        return None
    normalized = [_normalize_part(part) for part in parts]
    if not normalized or not normalized[0]:
        return None
    message = '|'.join([kind, *normalized])
    digest = hmac.new(key.encode(), message.encode(), hashlib.sha256).digest()
    code = base64.b32encode(digest).decode()[:CODE_LENGTH]
    return '-'.join(code[i:i + GROUP_SIZE] for i in range(0, CODE_LENGTH, GROUP_SIZE))


def invoice_verification_code(invoice):
    """Codi d'una factura; None si encara no té les dades definitives (número i total)."""
    if not getattr(invoice, 'pk', None) or not invoice.serie_final or invoice.total_final is None:
        return None
    return document_verification_code('invoice', invoice.pk, invoice.serie_final, invoice.total_final, invoice.issue_date)


def is_valid_verification_code(expected, code):
    """Compara un codi donat (amb o sense guions, majúscules o minúscules) amb el real."""
    if not expected or not code:
        return False
    normalized = str(code).strip().upper().replace('-', '').replace(' ', '')
    return hmac.compare_digest(normalized, expected.replace('-', ''))
