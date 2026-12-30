"""Tancament d'un compromís de pagament cobrat: liquida els rebuts originals de les factures.

Es tanca sol quan s'acaba de cobrar, però només si cap cobrament de quota es pot retornar (sense SEPA)
i els imports quadren. En cas contrari no es toca res i es deixa un avís per revisar-ho.
"""
import logging
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from rest_framework.exceptions import ValidationError

from billing.models import (
    CommitmentDeposit, Invoice, InvoiceStatus, Payment, PaymentCommitment, PaymentMovement, PaymentStatus,
)
from billing.utils.invoice_service import log_invoice_data_change
from billing.utils.payment_service import (
    get_unreturned_direct_debit_movement, log_invoice_status, log_payment_status,
)
from contract.models import PaymentType
from coredata.models import ConfigProject
from logger.models import LogPaymentStatusChange
from notification.models import Notification

logger = logging.getLogger(__name__)

# Els noms identifiquen els avisos (per trobar-los i esborrar-los): fixos, sense traduir
# El que es crea en cobrar una quota quan ja hi ha saldo per liquidar algun rebut
LIQUIDABLE_NOTIFICATION_NAME = "Pagament liquidable"
# El que queda quan un compromís cobrat no es pot tancar sol
REVIEW_NOTIFICATION_NAME = "Compromís de pagament pendent de revisar"

DIRECT_DEBIT_TOKEN = 'DIRECT_DEBIT'
BANK_TRANSFER_TOKEN = 'BANK_TRANSFER'
BALANCE_TOKEN = 'BALANCE'


def _config(token):
    from billing.utils.commitment_deposit_service import get_configured_token
    return get_configured_token(token)


def _notifications(deposit, name):
    return Notification.objects.filter(
        module='billing', entity='commitment-deposits', object_id=str(deposit.id), name=name)


def _original_payments(deposit):
    """Rebuts actius de les factures del compromís que encara són en estat «compromís»."""
    payments = Payment.objects.filter(invoice__in=deposit.invoices.all(), is_active=True)
    if not payments.exists():
        return payments
    return payments.filter(status__token=_config('payment_status_commitment_token')).order_by('id')


def commitment_to_liquidate(payment):
    """El compromís del rebut original que encara hi és, o `None` si no n'és cap."""
    if not payment.invoice_id or not payment.is_active:
        return None
    deposits = CommitmentDeposit.objects.filter(invoices=payment.invoice_id)
    if not deposits.exists() or not payment.status or payment.status.token != _config('payment_status_commitment_token'):
        return None
    return deposits.exclude(status__token=_config('commitment_deposit_status_cancelled_token')).first()


def settled_by_commitment():
    """Rebuts originals liquidats des d'un compromís: pagats sense cap moviment de cobrament propi.

    Els diners d'aquests rebuts són els dels rebuts de quota. Si el darrer moviment d'un original és un
    cobrament, s'ha cobrat pel seu compte i no compta com a liquidat."""
    paid_token = ConfigProject.objects.filter(
        token='payment_status_paid_token').values_list('value', flat=True).first()
    last_status = PaymentMovement.objects.filter(payment=OuterRef('pk'), is_active=True).order_by(
        '-timestamp', '-id').values('current_status__token')[:1]
    return Payment.objects.filter(
        status__token=paid_token, is_active=True,
        invoice_id__in=CommitmentDeposit.invoices.through.objects.values('invoice_id'),
    ).annotate(last_movement_status=Subquery(last_status)).filter(
        Q(last_movement_status__isnull=True) | ~Q(last_movement_status=paid_token))


def exclude_commitment_settlement_logs(queryset):
    """Treu dels canvis d'estat de rebut els de liquidar i reobrir des d'un compromís: no són diners que
    entrin ni surtin (els cobraments són els dels rebuts de quota)."""
    tokens = dict(ConfigProject.objects.filter(
        token__in=['payment_status_paid_token', 'payment_status_commitment_token'],
    ).values_list('token', 'value'))
    paid_token = tokens.get('payment_status_paid_token')
    commitment_token = tokens.get('payment_status_commitment_token')
    if not paid_token or not commitment_token:
        return queryset
    # Un cobrament amb diners d'un rebut en compromís deixa aquest moviment; liquidar-lo, no
    collected = PaymentMovement.objects.filter(
        payment=OuterRef('object_id'), previous_status__token=commitment_token,
        current_status__token=paid_token, is_active=True)
    reopened_later = LogPaymentStatusChange.objects.filter(
        object_id=OuterRef('object_id'), id__gt=OuterRef('id'),
        previous_status__token=paid_token, current_status__token=commitment_token)
    liquidation = Q(previous_status__token=commitment_token, current_status__token=paid_token) & (
        Q(object_id__in=settled_by_commitment().values('id'))
        | Q(has_collection=False) | Q(was_reopened=True))
    reopening = Q(previous_status__token=paid_token, current_status__token=commitment_token)
    return queryset.annotate(
        has_collection=Exists(collected), was_reopened=Exists(reopened_later),
    ).exclude(liquidation | reopening)


def reopen_settled_originals(deposit, user=None):
    """Torna a «compromís» els rebuts originals liquidats i les seves factures. Retorna l'import reobert.

    Es crida quan deixa de ser cobrat un diner que els havia liquidat (retorn d'una quota). No passa pels
    signals: en liquidar tampoc es va crear cap moviment.
    """
    from billing.utils.commitment_deposit_service import get_configured_status

    payments = list(Payment.objects.filter(
        id__in=settled_by_commitment().filter(invoice__in=deposit.invoices.all()).values('id'),
    ).select_related('status'))
    if not payments:
        return Decimal('0')

    payment_status = get_configured_status(PaymentStatus, 'payment_status_commitment_token')
    invoice_status = get_configured_status(InvoiceStatus, 'invoice_status_commitment_token')
    paid_invoice_token = _config('invoice_status_paid_token')
    total = Decimal('0')
    for payment in payments:
        log_payment_status(payment, payment_status, user)
        Payment.objects.filter(pk=payment.pk).update(status=payment_status, payment_date=None, paid_at=None)
        invoice = Invoice.objects.select_related('status').get(pk=payment.invoice_id)
        if invoice.status and invoice.status.token == paid_invoice_token:
            log_invoice_status(invoice, invoice_status, user)
            Invoice.objects.filter(pk=invoice.pk).update(status=invoice_status)
        total += Decimal(payment.amount or 0)
    return total


def has_liquidable_payments(deposit):
    """Hi ha algun rebut original que la liquidació liquidaria i que el saldo per repartir cobreix?"""
    available = deposit.remaining_to_share
    return any(
        payment.amount and 0 < payment.amount <= available for payment in _original_payments(deposit))


def clear_notifications_if_settled(deposit):
    """Sense cap rebut original per liquidar, els avisos de liquidació ja no tenen sentit."""
    if not _original_payments(deposit).exists():
        for name in (LIQUIDABLE_NOTIFICATION_NAME, REVIEW_NOTIFICATION_NAME):
            _notifications(deposit, name).delete()


def _quota_payments(deposit):
    """Rebuts de quota (sense factura) actius i no anul·lats."""
    return Payment.objects.filter(
        commitment_deposit=deposit, invoice__isnull=True, is_active=True,
    ).exclude(status__token=_config('payment_status_cancelled_token')).select_related('status')


def _replacement_payment_type(deposit):
    """Mètode amb què consta liquidat un rebut original domiciliat: el del darrer cobrament de quota que no
    sigui domiciliació ni saldo. El rebut no s'ha cobrat pel banc: si continués domiciliat se'n podria generar
    el retorn (el botó o el fitxer de devolucions); amb saldo constaria com a descomptat del moneder."""
    token = _quota_payments(deposit).filter(
        status__token=_config('payment_status_paid_token'),
    ).exclude(
        payment_type_token__in=[DIRECT_DEBIT_TOKEN, BALANCE_TOKEN]).order_by(
        '-payment_date', '-id').values_list('payment_type_token', flat=True).first()
    return (PaymentType.objects.filter(token=token).first()
            or PaymentType.objects.filter(token=BANK_TRANSFER_TOKEN).first())


@transaction.atomic
def liquidate_original_payments(deposit, payment_ids=None):
    """Marca com a pagats els rebuts originals del compromís (o només `payment_ids`). Retorna quants n'ha liquidat.

    No es crea cap `PaymentMovement`: els diners ja han entrat amb els rebuts de quota, que són els que en tenen.
    """
    from billing.utils.commitment_deposit_service import get_configured_status
    from billing.models import PaymentStatus

    paid_status = get_configured_status(PaymentStatus, 'payment_status_paid_token')
    # Bloqueig abans de llegir els originals: dues liquidacions alhora (doble clic, o el botó mentre es tanca
    # sol) descomptarien dues vegades els mateixos rebuts del saldo del compromís
    locked = CommitmentDeposit.objects.select_for_update().get(pk=deposit.pk)
    # Sense carregar la factura: el signal de cada rebut l'ha de llegir amb els canvis dels anteriors
    payments = _original_payments(deposit)
    if payment_ids is not None:
        payments = payments.filter(id__in=payment_ids)
    payments = list(payments)
    if not payments:
        return 0
    # Triats a mà: el saldo que va carregar la pantalla pot ser d'abans d'una altra liquidació
    if payment_ids is not None and (
            sum((Decimal(p.amount or 0) for p in payments), Decimal('0')) > Decimal(locked.remaining_to_share or 0)):
        raise ValidationError({'detail': _("The pending invoices exceed the balance available to share.")})

    last_collection = _quota_payments(deposit).filter(
        status=paid_status, payment_date__isnull=False,
    ).order_by('-payment_date').values_list('payment_date', flat=True).first()
    payment_date = last_collection or timezone.localdate()

    for payment in payments:
        new_type = None
        if payment.payment_type_token == DIRECT_DEBIT_TOKEN:
            new_type = _replacement_payment_type(deposit)
        if new_type:
            payment.payment_type = new_type.name
            payment.payment_type_token = new_type.token
        payment.status = paid_status
        payment.payment_date = payment_date
        payment.paid_at = payment_date
        payment._without_movement = True
        payment.save()
        del payment._without_movement
        if new_type and payment.invoice_id:
            invoice = Invoice.objects.get(pk=payment.invoice_id)
            log_invoice_data_change(None, invoice, None, new_type.name)
            Invoice.objects.filter(pk=invoice.pk).update(
                payment_type_final=new_type.name, payment_type_token_final=new_type.token)

    clear_notifications_if_settled(deposit)
    return len(payments)


def _direct_debit_risk(quota_payments):
    """Rebuts de quota amb un cobrament que encara es pot retornar: (domiciliats, de mètode desconegut)."""
    known_tokens = set(PaymentType.objects.values_list('token', flat=True))
    paid_token = _config('payment_status_paid_token')
    direct_debit, unknown = [], []
    for payment in quota_payments:
        if get_unreturned_direct_debit_movement(payment):
            direct_debit.append(payment.token)
            continue
        # El darrer cobrament només prova que no és per domiciliació si té un altre mètode: sense mètode, o
        # domiciliat i ja retornat, mana el del rebut
        last_collection = payment.movements.filter(
            is_active=True, current_status__token=paid_token).order_by('-timestamp', '-id').select_related(
            'payment_type').first()
        proven = (last_collection and last_collection.payment_type
                  and last_collection.payment_type.token != DIRECT_DEBIT_TOKEN)
        if not proven and payment.payment_type_token == DIRECT_DEBIT_TOKEN:
            direct_debit.append(payment.token)
        elif payment.payment_type_token not in known_tokens:
            unknown.append(payment.token)
    return direct_debit, unknown


def _blocking_reasons(deposit, originals):
    """Motius pels quals el compromís no es pot tancar sol (llista buida si es pot)."""
    reasons = []
    paid_token = _config('payment_status_paid_token')
    total = Decimal(deposit.total or 0)

    unpaid_quotas = PaymentCommitment.objects.filter(commitment_deposit=deposit, is_guide=True).exclude(
        status__token__in=[
            _config('payment_commitment_status_paid_token'),
            _config('payment_commitment_status_cancelled_token'),
        ])
    if unpaid_quotas.exists():
        reasons.append(_("Not all the installments are paid."))

    quota_payments = list(_quota_payments(deposit))
    paid = [p for p in quota_payments if p.status and p.status.token == paid_token]
    if len(paid) != len(quota_payments):
        reasons.append(_("There are installment receipts returned or pending collection."))

    # Els cobraments registrats (els retorns hi resten) no poden sumar més que el total
    collected = sum((
        Decimal(c.currently_paid or 0)
        for c in PaymentCommitment.objects.filter(commitment_deposit=deposit, is_guide=False)), Decimal('0'))
    if Decimal(deposit.remaining or 0) < 0 or collected > total:
        reasons.append(_("The commitment has been collected in excess."))

    if sum((Decimal(p.amount or 0) for p in paid), Decimal('0')) != total:
        reasons.append(_("The collected installment receipts do not add up to the commitment total."))

    if sum((Decimal(p.amount or 0) for p in originals), Decimal('0')) > Decimal(deposit.remaining_to_share or 0):
        reasons.append(_("The pending invoices exceed the balance available to share."))

    direct_debit, unknown = _direct_debit_risk(paid)
    if direct_debit:
        reasons.append(_(
            "Installment receipts %(tokens)s are collected by direct debit (SEPA) and can still be returned: "
            "watch for a return before settling the invoices.") % {'tokens': ', '.join(direct_debit)})
    if unknown:
        reasons.append(_(
            "The payment method of installment receipts %(tokens)s is unknown: check that they cannot be "
            "returned before settling the invoices.") % {'tokens': ', '.join(unknown)})
    return reasons


def _notify_review(deposit, reasons):
    """Un sol avís per compromís; substitueix el de «Pagament liquidable», que convida a liquidar."""
    _notifications(deposit, LIQUIDABLE_NOTIFICATION_NAME).delete()
    name = REVIEW_NOTIFICATION_NAME
    header = _("Payment commitment %(token)s has not been settled automatically.") % {'token': deposit.token}
    description = ' '.join([header, *reasons])
    # Si ja hi és, se n'actualitzen els motius
    if _notifications(deposit, name).update(description=description):
        return
    Notification.objects.create(
        token=uuid.uuid4(), name=name, description=description,
        module='billing', entity='commitment-deposits', object_id=deposit.id, user=None, is_active=True)


def close_settled_commitment(deposit_id):
    """Tanca el compromís acabat de cobrar, si és segur fer-ho.

    S'executa en confirmar-se el cobrament (`transaction.on_commit`): cap error no s'ha de propagar, perquè el
    cobrament ja està desat i tallaria la remesa o el pagament agrupat que el processa.
    """
    try:
        with transaction.atomic(), translation.override(settings.LANGUAGE_CODE):
            deposit = CommitmentDeposit.objects.select_for_update().get(pk=deposit_id)
            if deposit.status and deposit.status.token == _config('commitment_deposit_status_cancelled_token'):
                return
            originals = list(_original_payments(deposit))
            # Res per liquidar (ja tancat): una segona execució no fa res
            if not originals:
                return
            reasons = _blocking_reasons(deposit, originals)
            if reasons:
                _notify_review(deposit, reasons)
                return
            liquidate_original_payments(deposit)
    except Exception:
        logger.exception("No s'ha pogut tancar automàticament el compromís %s", deposit_id)
