"""Senyal que el nucli emet amb els apunts comptables d'un document diari.

El nucli no coneix cap plugin: qui hi estigui interessat (p. ex. un plugin que
envia els assentaments a un ERP) connecta un receptor a ``accounting_lines_ready``.
La càrrega útil és JSON pur, de manera que es pot passar tal qual a una tasca Celery.
"""
import logging
from decimal import Decimal

from django.dispatch import Signal

logger = logging.getLogger(__name__)

# Origen que marca `generate_daily_document`. Un informe manual no emet el senyal.
SOURCE_DAILY_DOCUMENT = 'daily_document'

# Arguments: payload (dict, vegeu build_accounting_payload).
accounting_lines_ready = Signal()


def _money(value):
    return str(Decimal(str(value or 0)).quantize(Decimal('0.01')))


def _iso(value):
    return value.isoformat()[:10] if value else None


def _iva_breakdown(line):
    """Desglossament per tipus d'IVA, només de la línia de la compta d'IVA.

    Així el plugin pot repartir-la en una línia per tipus, amb la seva base.
    """
    if not line.get('iva_accounting'):
        return None
    breakdown = [
        {'percent': _money(percent), 'base': _money(amounts.get('base')), 'tax': _money(amounts.get('tax'))}
        for percent, amounts in (line.get('iva') or {}).items()
        if Decimal(str(amounts.get('base') or 0)) != 0 or Decimal(str(amounts.get('tax') or 0)) != 0
    ]
    return breakdown or None


def _register_id(register_key, index):
    if register_key is None:
        return f'line-{index}'
    if isinstance(register_key, (tuple, list)):
        return '|'.join(str(part) for part in register_key)
    return str(register_key)


def build_accounting_payload(lines, line_debt_have, *, start_date, end_date,
                             exploitation_id=None, daily_document_token=None,
                             daily_document_name=None):
    """Agrupa les línies per ``register_key`` (un assentament cadascun).

    ``line_debt_have`` és la funció que resol deure/haver, la mateixa que fan servir
    l'exportació XML i CSV, perquè l'import enviat coincideixi amb el fitxer.
    """
    entries = {}
    for index, line in enumerate(lines):
        register_id = _register_id(line.get('register_key'), index)
        debt, have = line_debt_have(line)
        entry = entries.setdefault(register_id, {
            'register_key': register_id,
            'movement_date': _iso(line.get('movement_date')) or _iso(end_date),
            'lines': [],
        })
        new_line = {
            'account_concept': line.get('accounting_concept'),
            'account_pricing': line.get('accounting_pricing'),
            'title': line.get('accounting_pricing_name') or '',
            'debt': _money(debt),
            'have': _money(have),
            'cost_center_code': line.get('cost_center_code') or None,
        }
        if line.get('is_invoice'):
            new_line['is_invoice'] = True
        iva = _iva_breakdown(line)
        if iva:
            new_line['iva'] = iva
        entry['lines'].append(new_line)
    return {
        'source': SOURCE_DAILY_DOCUMENT,
        'daily_document_token': daily_document_token,
        'daily_document_name': daily_document_name,
        'start_date': _iso(start_date),
        'end_date': _iso(end_date),
        'exploitation_id': exploitation_id,
        'entries': list(entries.values()),
    }


def emit_accounting_lines(lines, line_debt_have, **context):
    """Emet el senyal. Un receptor que falla es registra i no afecta l'exportació."""
    if not accounting_lines_ready.receivers:
        return
    try:
        payload = build_accounting_payload(lines, line_debt_have, **context)
        for receiver, result in accounting_lines_ready.send_robust(
            sender=None, payload=payload,
        ):
            if isinstance(result, Exception):
                logger.error('Receptor %r de accounting_lines_ready ha fallat: %s', receiver, result)
    except Exception:
        logger.exception('No s\'ha pogut emetre accounting_lines_ready')
