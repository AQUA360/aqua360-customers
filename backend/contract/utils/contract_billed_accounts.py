"""Comptes bancaris amb què s'han facturat les factures d'un contracte.

Cada factura guarda el compte i el pagador del moment en què es va emetre
(`payment_bank_final`, `payer_final`, `payer_token_final`). Agrupant-los es veu
l'historial de comptes encara que el contracte hagi canviat de titular o de compte
(canvi de llogater, subrogació, canvi de compte...).
"""
from django.db.models import Count, Max, Min, Q, Value
from django.db.models.functions import Coalesce

from billing.models import Invoice
from billing.utils.sepa_invalid_account_service import _normalized, normalize_iban
from coredata.models import ConfigProject, PersonBank


def _config_value(token):
    return ConfigProject.objects.filter(token=token).values_list('value', flat=True).first()


def _holders_by_iban(ibans):
    """Nom i NIF del titular de cada IBAN, només si tots els comptes amb aquell IBAN
    són de la mateixa persona (per a les factures sense pagador, p. ex. migrades)."""
    if not ibans:
        return {}
    found = {}
    rows = (
        PersonBank.objects.annotate(iban_normalized=_normalized('iban'))
        .filter(iban_normalized__in=ibans)
        .values('iban_normalized', 'name', 'dni', 'person__name', 'person__surname', 'person__token')
    )
    for row in rows:
        token = (row['dni'] or row['person__token'] or '').strip().upper()
        name = row['name'] or ' '.join(filter(None, [row['person__name'], row['person__surname']]))
        found.setdefault(row['iban_normalized'], set()).add((name or '', token))
    return {iban: next(iter(holders)) for iban, holders in found.items() if len(holders) == 1}


def contract_billed_accounts(contract):
    """Llista dels comptes (IBAN + pagador) als quals s'ha facturat el contracte, del
    més recent al més antic, amb la primera i la darrera data de factura i quantes n'hi ha.

    No compta els pressupostos ni les prefactures, ni les factures sense compte
    (no domiciliades o liquidades amb saldo)."""
    invoices = Invoice.objects.filter(contract=contract).exclude(
        Q(payment_bank_final__isnull=True) | Q(payment_bank_final='')
    )
    budget_type = _config_value('invoice_type_budget_token')
    if budget_type:
        invoices = invoices.exclude(type__token=budget_type)
    pending_status = _config_value('invoice_status_pending_token')
    if pending_status:
        invoices = invoices.exclude(status__token=pending_status)

    rows = (
        invoices.annotate(iban=_normalized('payment_bank_final'), payer_token=Coalesce(_normalized('payer_token_final'), Value('')))
        .exclude(iban='')
        .order_by()
        .values('iban', 'payer_token')
        .annotate(
            first_date=Min('issue_date'),
            last_date=Max('issue_date'),
            invoice_count=Count('id'),
            payer_name=Max('payer_final'),
        )
    )

    current_iban = None
    payment = getattr(contract, 'payment', None)
    if payment and payment.IBAN_id:
        current_iban = normalize_iban(payment.IBAN.iban)

    rows = list(rows)
    holders = _holders_by_iban({row['iban'] for row in rows if not row['payer_token'] and not row['payer_name']})
    # Un grup sense pagador completat amb el titular del compte pot coincidir amb un
    # grup que ja tenia aquell pagador: és el mateix compte i pagador, i s'ajunten.
    merged = {}
    for row in rows:
        payer_name = row['payer_name']
        payer_token = row['payer_token'] or None
        if not payer_name and not payer_token and row['iban'] in holders:
            payer_name, payer_token = holders[row['iban']]
        payer_token = payer_token or None
        key = (row['iban'], payer_token)
        item = merged.get(key)
        if item is None:
            merged[key] = {
                'iban': row['iban'],
                'payer_name': payer_name or None,
                'payer_token': payer_token,
                'first_date': row['first_date'],
                'last_date': row['last_date'],
                'invoices': row['invoice_count'],
                'is_current': bool(current_iban) and row['iban'] == current_iban,
            }
            continue
        item['payer_name'] = item['payer_name'] or payer_name or None
        item['invoices'] += row['invoice_count']
        item['first_date'] = min(filter(None, [item['first_date'], row['first_date']]), default=None)
        item['last_date'] = max(filter(None, [item['last_date'], row['last_date']]), default=None)
    result = list(merged.values())
    result.sort(key=lambda r: (r['last_date'] is not None, r['last_date'], r['first_date'] is not None, r['first_date']),
                reverse=True)
    return result
