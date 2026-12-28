"""Retorns SEPA acumulats d'un contracte: canvi forçat de la forma de pagament.

Quan els retorns d'un contracte sobre un mateix compte (IBAN), sumant totes les seves factures i
rebuts de compromís, arriben a `sepa_accumulated_returns_limit` (buit o 0: desactivat):

1. El contracte, si encara es domicilia a aquell IBAN, passa a una forma de pagament nova sense
   IBAN del tipus `sepa_accumulated_returns_payment_type` (buit: `bank_payment_token`); queda
   registrat a `ContractDataChange`.
2. Les factures emeses d'aquest contracte que es domiciliaven a aquell IBAN, amb rebuts pendents
   o retornats i sense cap rebut en una remesa pendent d'enviar, passen al mateix tipus.

A diferència del retorn per compte invàlid (`sepa_invalid_account_service`), no es desactiva el
compte del titular ni cap forma de pagament: només canvia el contracte afectat.
El tipus destí no pot ser `DIRECT_DEBIT` ni `BANK_TRANSFER`; si ho és, no es fa res.
`sepa_accumulated_returns_months` limita els mesos enrere que es compten (buit: tot l'historial).
"""
import logging

from dateutil.relativedelta import relativedelta
from django.db import transaction
from django.db.models import Q, Value
from django.db.models.functions import Coalesce, NullIf
from django.utils import timezone

from billing.models import GeneralPayment, PaymentMovement
from billing.utils.invoice_service import apply_invoice_payment_method
from billing.utils.payment_service import disconnect_payment_signals, reconnect_payment_signals
from billing.utils.sepa_invalid_account_service import (
    DIRECT_DEBIT_TOKEN, _bank_payment_type, _config_value, _eligible_invoices, _normalized,
    normalize_iban, resolve_payment_contract,
)
from contract.models import Contract, ContractDataChange, PaymentType
from logger.models import LogInvoiceDataChange

logger = logging.getLogger(__name__)

LIMIT_CONFIG_TOKEN = 'sepa_accumulated_returns_limit'
PAYMENT_TYPE_CONFIG_TOKEN = 'sepa_accumulated_returns_payment_type'
MONTHS_CONFIG_TOKEN = 'sepa_accumulated_returns_months'
# La domiciliació no serveix de destí, i la transferència demana el compte de l'empresa on cobrar
EXCLUDED_PAYMENT_TYPE_TOKENS = (DIRECT_DEBIT_TOKEN, 'BANK_TRANSFER')


def _positive_int(value):
    """L'enter positiu del text, o None si no ho és."""
    try:
        number = int(value)
    except ValueError:
        return None
    return number if number > 0 else None


def get_accumulated_returns_config():
    """(límit, tipus de pagament destí, mesos o None), o None si no s'ha de fer res."""
    raw_limit = (_config_value(LIMIT_CONFIG_TOKEN) or '').strip()
    if raw_limit in ('', '0'):
        return None
    limit = _positive_int(raw_limit)
    if not limit:
        logger.warning("Retorns acumulats: %s no és un nombre vàlid", LIMIT_CONFIG_TOKEN)
        return None

    months = None
    raw_months = (_config_value(MONTHS_CONFIG_TOKEN) or '').strip()
    if raw_months:
        months = _positive_int(raw_months)
        if not months:
            logger.warning("Retorns acumulats: %s no és un nombre vàlid", MONTHS_CONFIG_TOKEN)
            return None

    type_token = (_config_value(PAYMENT_TYPE_CONFIG_TOKEN) or '').strip()
    payment_type = (
        PaymentType.objects.filter(token=type_token).first() if type_token else _bank_payment_type()
    )
    if not payment_type or payment_type.token in EXCLUDED_PAYMENT_TYPE_TOKENS:
        logger.warning("Retorns acumulats: la forma de pagament destí no existeix o no s'admet")
        return None
    return limit, payment_type, months


def _account_returns(contract, iban):
    """Moviments de retorn de domiciliació del contracte sobre l'IBAN."""
    returned_token = _config_value('payment_status_returned_token')
    return (
        PaymentMovement.objects.filter(
            Q(payment__invoice__contract=contract)
            | Q(payment__invoice__contract_request__contract=contract)
            | Q(payment__invoice__contract_termination__contract=contract)
            | Q(payment__commitment_deposit__contract=contract),
            is_active=True,
            current_status__token=returned_token,
            payment_type__token=DIRECT_DEBIT_TOKEN,
        )
        # Sense IBAN al moviment, el del rebut
        .annotate(account=_normalized(Coalesce(NullIf('payment_bank', Value('')), 'payment__payment_bank')))
        .filter(account=iban)
        # L'abonament d'una factura cobrada genera un moviment retornat que no és cap retorn del banc
        .exclude(
            reject_motive__isnull=True,
            payment_remittance__isnull=True,
            payment__invoice__suppressed_at__isnull=False,
        )
    )


def count_account_returns(contract, iban, months=None):
    """Nombre de retorns de domiciliació del contracte sobre l'IBAN."""
    movements = _account_returns(contract, iban)
    if months:
        movements = movements.filter(movement_date__gte=timezone.localdate() - relativedelta(months=months))
    return movements.values('id').distinct().count()


def _keep_movement_accounts(contract, iban):
    """Desa l'IBAN als retorns que no en tenen i es compten pel del rebut.

    En canviar de forma de pagament l'IBAN del rebut es buida i deixarien de comptar.
    """
    PaymentMovement.objects.filter(
        Q(payment_bank__isnull=True) | Q(payment_bank=''),
        id__in=_account_returns(contract, iban).values('id'),
    ).update(payment_bank=iban)


def add_return_candidate(candidates, payment, iban, motive):
    """Recull el parell (contracte, IBAN) d'un rebut retornat per avaluar-lo un sol cop."""
    iban = normalize_iban(iban)
    contract = resolve_payment_contract(payment)
    if not iban or not contract:
        return
    candidate = candidates.setdefault((contract.id, iban), {'invoice_ids': set(), 'motive': None})
    candidate['motive'] = motive or candidate['motive']
    if payment.invoice_id:
        candidate['invoice_ids'].add(payment.invoice_id)


def _switch_contract_payment(contract, payment_type, user, motive):
    """Forma de pagament nova sense IBAN només per a aquest contracte: l'anterior es pot compartir."""
    previous = contract.payment
    new_payment = GeneralPayment.objects.create(
        token=f"{previous.token or contract.token}_{payment_type.token}",
        type=payment_type,
        # Les dades de facturació electrònica no depenen del compte bancari
        dir3=previous.dir3,
        accounting_office=previous.accounting_office,
        managing_body=previous.managing_body,
        processing_unit=previous.processing_unit,
        command=previous.command,
        record=previous.record,
    )
    ContractDataChange.objects.create(
        contract=contract,
        previous_payment=previous.IBAN,
        new_payment=None,
        previous_payment_type=previous.type,
        new_payment_type=payment_type,
        new_general_payment=new_payment,
        reject_motive=motive,
        origin=ContractDataChange.ORIGIN_ACCUMULATED_RETURNS,
        user=user,
        approved_at=timezone.now(),
    )
    contract.payment = new_payment
    contract.save(update_fields=['payment', 'updated_at'])


def _apply_candidate(contract_id, iban, candidate, config, user):
    """Canvia el contracte i les seves factures si arriba al límit. Retorna un resum o None."""
    limit, payment_type, months = config
    # Es rellegeix (i es bloqueja): la cascada de compte invàlid pot haver-lo canviat
    contract = Contract.objects.select_for_update().get(pk=contract_id)
    returns = count_account_returns(contract, iban, months)
    if returns < limit:
        return None

    # Abans de canviar factures i contracte, que buiden l'IBAN dels rebuts
    _keep_movement_accounts(contract, iban)
    payment = contract.payment
    contract_changed = bool(
        payment and payment.type and payment.type.token == DIRECT_DEBIT_TOKEN
        and payment.IBAN and normalize_iban(payment.IBAN.iban) == iban
    )
    if contract_changed:
        _switch_contract_payment(contract, payment_type, user, candidate['motive'])

    invoices = list(_eligible_invoices([contract], list(candidate['invoice_ids']), iban))
    disconnect_payment_signals()
    try:
        for invoice in invoices:
            apply_invoice_payment_method(
                user, invoice, payment_type, None, None,
                auto_reason=LogInvoiceDataChange.AUTO_REASON_ACCUMULATED_RETURNS,
                reject_motive=candidate['motive'])
    finally:
        reconnect_payment_signals()

    if not contract_changed and not invoices:
        return None
    return {
        'contract_id': contract.id,
        'contract': contract.token,
        'contract_changed': contract_changed,
        'returns': returns,
        'payment_type': payment_type.name,
        'invoices': [i.serie_final or i.token for i in invoices],
    }


def apply_accumulated_returns(candidates, user=None):
    """Avalua els parells (contracte, IBAN) recollits. Retorna els resums dels canvis fets.

    Els retorns ja estan aplicats: un error aquí es registra i no els desfà.
    """
    if not candidates:
        return []
    changes = []
    try:
        config = get_accumulated_returns_config()
    except Exception:
        logger.exception("Error en llegir la configuració de retorns acumulats")
        return changes
    if not config:
        return changes
    for (contract_id, iban), candidate in candidates.items():
        try:
            with transaction.atomic():
                change = _apply_candidate(contract_id, iban, candidate, config, user)
        except Exception:
            logger.exception("Error en aplicar els retorns acumulats d'un contracte")
            continue
        if change:
            changes.append(change)
    return changes


def accumulated_returns_payment_alert(contract):
    """Avís per a la fitxa del contracte: domiciliació anul·lada per acumulació de retorns.

    Només surt mentre el contracte continua amb la forma de pagament que va crear el canvi, amb el
    mateix tipus i sense IBAN. Només s'ha de fer servir en serialitzadors d'un sol contracte.
    """
    payment = contract.payment if contract.payment_id else None
    if not payment or payment.IBAN_id or not payment.type_id:
        return None
    data_change = (
        ContractDataChange.objects.filter(
            contract_id=contract.id, new_general_payment_id=payment.id, new_payment_type_id=payment.type_id,
            origin=ContractDataChange.ORIGIN_ACCUMULATED_RETURNS)
        .select_related('reject_motive', 'previous_payment', 'new_payment_type')
        .order_by('-created_at')
        .first()
    )
    if not data_change:
        return None
    motive = data_change.reject_motive
    return {
        'date': data_change.created_at,
        'payment_type': data_change.new_payment_type.name,
        'motive_token': motive.token if motive else None,
        'motive_name': motive.name if motive else None,
        'previous_iban': data_change.previous_payment.iban if data_change.previous_payment else None,
    }
