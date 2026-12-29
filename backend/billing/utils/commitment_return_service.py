"""Retorn d'un pagament d'un compromís de pagament (manual i bancari).

Servei únic perquè els dos camins reobrin les quotes igual i amb les mateixes guardes:
- es bloqueja el pagament i el compromís i es rellegeix l'estat després del bloqueig;
- es rebutja el retorn d'un compromís cancel·lat i el d'un pagament ja retornat;
- les quotes es reobren a partir de les repartiments (PaymentCommitmentAllocation) del pagament, i
  mai es creen quotes guia noves (abans, si l'import no coincidia amb cap quota, se'n creava una de
  més i les quotes sumaven més que el total del compromís).
"""
from decimal import Decimal

from django.db.models import F, Sum
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework import status as http_status
from rest_framework.exceptions import APIException

from billing.models import (
    CommitmentDeposit, CommitmentDepositStatus, Payment, PaymentCommitment, PaymentCommitmentAllocation,
    PaymentCommitmentStatus, PaymentMovement, PaymentStatus,
)
from billing.utils.commitment_close_service import (
    LIQUIDABLE_NOTIFICATION_NAME, REVIEW_NOTIFICATION_NAME, reopen_settled_originals,
)
from contract.models import PaymentType
from coredata.models import ConfigProject
from logger.models import LogCommitmentDepositMovement
from notification.models import Notification

import logging

logger = logging.getLogger(__name__)

# Estats obligatoris per retornar un pagament (token de configuració, model).
RETURN_PAYMENT_STATUSES = (
    ('payment_status_returned_token', PaymentStatus),
    ('commitment_deposit_status_paid_token', CommitmentDepositStatus),
    ('commitment_deposit_status_partially_paid_token', CommitmentDepositStatus),
    ('payment_commitment_status_paid_token', PaymentCommitmentStatus),
    ('payment_commitment_status_pending_token', PaymentCommitmentStatus),
)
# Només cal si una quota queda parcialment pagada després de reobrir-la.
PARTIALLY_PAID_QUOTA_TOKEN = 'payment_commitment_status_partially_paid_token'


class CommitmentReturnConflict(APIException):
    """Conflicte de domini en retornar un pagament de compromís (HTTP 409)."""
    status_code = http_status.HTTP_409_CONFLICT
    default_code = 'conflict'

    def __init__(self, detail):
        super().__init__({'detail': detail})


class CommitmentCancelledError(CommitmentReturnConflict):
    """El compromís està cancel·lat: les quotes són anul·lades i no es poden reobrir."""

    def __init__(self):
        super().__init__(_(
            "The payment cannot be returned because the payment commitment is cancelled. When a commitment "
            "is cancelled its installments are voided and cannot be reopened; the payment is not modified."))


class PaymentAlreadyReturnedError(CommitmentReturnConflict):
    """El pagament ja consta com a retornat."""


def _configured_status(model, config_token):
    value = ConfigProject.objects.filter(token=config_token).values_list('value', flat=True).first()
    candidates = list(model.objects.filter(token=value)[:2]) if value else []
    return candidates[0] if len(candidates) == 1 else None


def resolve_return_statuses():
    """Resol els estats que necessita el retorn d'un pagament de compromís.

    Retorna `(estats, no_trobats)`: un diccionari token de configuració -> estat i la llista de tokens
    de configuració que falten o no identifiquen exactament una fila d'estat (cap o més d'una).
    L'estat de quota parcialment pagada és opcional: es resol però no es considera mai «no trobat».
    """
    statuses = {}
    missing = []
    for config_token, model in RETURN_PAYMENT_STATUSES:
        status = _configured_status(model, config_token)
        if status is None:
            missing.append(config_token)
        else:
            statuses[config_token] = status
    partially_paid = _configured_status(PaymentCommitmentStatus, PARTIALLY_PAID_QUOTA_TOKEN)
    if partially_paid is not None:
        statuses[PARTIALLY_PAID_QUOTA_TOKEN] = partially_paid
    return statuses, missing


def lock_payment_for_return(payment):
    """Bloqueja el pagament i el seu compromís i en valida el retorn. Cal cridar-lo dins `transaction.atomic`.

    Rellegeix l'estat del pagament després del bloqueig (un altre retorn concurrent ja pot haver acabat).
    Retorna `(compromís bloquejat, estats)` o llança un `CommitmentReturnConflict` (409) sense escriure res.
    """
    statuses, missing = resolve_return_statuses()
    if missing:
        logger.warning("return_payment: missing configuration or status for %s", ", ".join(missing))
        raise CommitmentReturnConflict(
            _("The payment cannot be returned: the status configuration is incomplete."))
    if payment.commitment_deposit_id is None:
        raise CommitmentReturnConflict(
            _("The payment cannot be returned because it is not linked to a commitment deposit."))

    current_status_id = Payment.objects.select_for_update().values_list('status_id', flat=True).get(pk=payment.pk)
    deposit = CommitmentDeposit.objects.select_for_update().get(pk=payment.commitment_deposit_id)

    if current_status_id == statuses['payment_status_returned_token'].id:
        raise PaymentAlreadyReturnedError(_("This payment has already been returned; it cannot be returned twice."))
    cancelled_token = ConfigProject.objects.filter(
        token='commitment_deposit_status_cancelled_token').values_list('value', flat=True).first()
    if cancelled_token and deposit.status and deposit.status.token == cancelled_token:
        raise CommitmentCancelledError()
    # L'instància del cridant pot estar desfasada respecte a la base de dades.
    payment.status_id = current_status_id
    return deposit, statuses


def _release_quota(quota, amount, statuses, cancelled_token):
    """Resta `amount` del que té pagat la quota i en reobre l'estat (pendent o parcialment pagada)."""
    new_paid = max(Decimal(quota.currently_paid or 0) - Decimal(amount), Decimal('0'))
    quota.currently_paid = new_paid
    if not (cancelled_token and quota.status and quota.status.token == cancelled_token):
        if new_paid > 0:
            partially_paid = statuses.get(PARTIALLY_PAID_QUOTA_TOKEN)
            if partially_paid is None:
                raise CommitmentReturnConflict(
                    _("The payment cannot be returned: the status configuration is incomplete."))
            quota.status = partially_paid
        else:
            quota.status = statuses['payment_commitment_status_pending_token']
    quota.save()


def reopen_quotas(payment, deposit, statuses):
    """Reobre les quotes guia que havia pagat el pagament, sense crear-ne de noves.

    Amb repartiments registrades, es desfà exactament el que es va aplicar (i s'esborren, perquè si el
    pagament es torna a cobrar se'n creen de noves). Sense repartiments (pagaments anteriors a aquest
    registre) es reparteix a l'inrevés: de les quotes pagades més recents a les més antigues, fins a l'import
    del pagament."""
    cancelled_token = ConfigProject.objects.filter(
        token='payment_commitment_status_cancelled_token').values_list('value', flat=True).first()
    allocations = list(PaymentCommitmentAllocation.objects.filter(payment=payment).order_by('-id'))
    # Un rebut enllaçat sense repartiments no va arribar a pagar cap quota: no se n'ha de reobrir cap
    if allocations or payment.payment_commitment_id:
        for allocation in allocations:
            quota = PaymentCommitment.objects.select_for_update().get(pk=allocation.payment_commitment_id)
            _release_quota(quota, allocation.amount, statuses, cancelled_token)
        PaymentCommitmentAllocation.objects.filter(pk__in=[a.pk for a in allocations]).delete()
        return [allocation.payment_commitment_id for allocation in allocations]

    to_release = Decimal(payment.amount or 0)
    quotas = PaymentCommitment.objects.select_for_update().filter(
        commitment_deposit=deposit, is_guide=True, currently_paid__gt=0,
    ).order_by(F('due_date').desc(nulls_last=True), '-id')
    released = []
    for quota in quotas:
        if to_release <= 0:
            break
        # No es desfà el que ja pertany a repartiments vigents d'altres pagaments.
        reserved = PaymentCommitmentAllocation.objects.filter(payment_commitment=quota).aggregate(
            total=Sum('amount'))['total'] or Decimal('0')
        available = Decimal(quota.currently_paid) - Decimal(reserved)
        if available <= 0:
            continue
        take = min(available, to_release)
        _release_quota(quota, take, statuses, cancelled_token)
        released.append(quota.id)
        to_release -= take
    return released


def apply_commitment_return(payment, deposit, statuses, now=None, user=None):
    """Efectes del retorn sobre el compromís: saldo, estat, quotes i registre del moviment.

    `deposit` ha de ser el compromís bloquejat de `lock_payment_for_return`."""
    amount = Decimal(payment.amount or 0)
    previous_remaining = Decimal(deposit.remaining or 0)
    LogCommitmentDepositMovement.objects.create(
        timestamp=now or timezone.now(),
        object=deposit,
        previous_remaining=previous_remaining,
        current_remaining=previous_remaining + amount,
    )

    if deposit.status == statuses['commitment_deposit_status_paid_token']:
        deposit.status = statuses['commitment_deposit_status_partially_paid_token']
    deposit.remaining = previous_remaining + amount
    # Les factures liquidades amb aquests diners tornen a quedar pendents, i el seu import al saldo per repartir
    reopened = reopen_settled_originals(deposit, user)
    deposit.remaining_to_share = max(
        Decimal(deposit.remaining_to_share or 0) + reopened - amount, Decimal('0'))

    reopen_quotas(payment, deposit, statuses)

    # Registre del moviment (quota no guia negativa), com sempre ha fet el retorn.
    payment_type_obj = None
    if payment.payment_type_token:
        payment_type_obj = PaymentType.objects.filter(token=payment.payment_type_token).first()
    PaymentCommitment.objects.create(
        commitment_deposit=deposit,
        payment_type=payment_type_obj,
        is_guide=False,
        currently_paid=amount * -1,
        payment_date=payment.payment_date,
    )
    deposit.save()


def remittance_rollback_blockers(remittance):
    """Rebuts d'una remesa que no es poden tornar a pendent, amb el motiu. Si n'hi ha cap, no es desfà res."""
    tokens = dict(ConfigProject.objects.filter(token__in=[
        'payment_status_returned_token', 'payment_status_cancelled_token',
        'commitment_deposit_status_cancelled_token',
    ]).values_list('token', 'value'))
    returned_token = tokens.get('payment_status_returned_token')
    blockers = []
    payments = remittance.payments.select_related('status', 'commitment_deposit__status').order_by('token')
    for payment in payments:
        status_token = payment.status.token if payment.status else None
        returned_after_sending = PaymentMovement.objects.filter(
            payment=payment, current_status__token=returned_token, is_active=True,
            timestamp__gte=remittance.sent_at).exists()
        deposit = payment.commitment_deposit
        if status_token == returned_token or returned_after_sending:
            blockers.append((payment, 'retornat'))
        elif status_token == tokens.get('payment_status_cancelled_token'):
            blockers.append((payment, 'anul·lat'))
        elif (deposit and not payment.invoice_id and deposit.status
              and deposit.status.token == tokens.get('commitment_deposit_status_cancelled_token')):
            blockers.append((payment, 'compromís cancel·lat'))
    return blockers


def find_commitment_collections(payments):
    """Apunt de cobrament de cada rebut de quota que es vol desfer: `{id del rebut: PaymentCommitment}`.

    L'apunt no guarda de quin rebut ve: només es pot identificar per import i data. Si no n'hi ha exactament
    un per cada rebut cobrat amb aquest import i data, i tots dins del que es desfà, no es desfà res.
    """
    paid_token = ConfigProject.objects.filter(
        token='payment_status_paid_token').values_list('value', flat=True).first()
    ids = {payment.id for payment in payments}
    collections = {}
    for payment in payments:
        if payment.id in collections:
            continue
        twins = list(Payment.objects.filter(
            commitment_deposit_id=payment.commitment_deposit_id, invoice__isnull=True, is_active=True,
            status__token=paid_token, amount=payment.amount, payment_date=payment.payment_date,
        ).values_list('id', flat=True))
        records = list(PaymentCommitment.objects.filter(
            commitment_deposit_id=payment.commitment_deposit_id, is_guide=False,
            currently_paid=payment.amount, payment_date=payment.payment_date,
        ).order_by('id'))
        if len(records) != len(twins) or not set(twins) <= ids:
            raise CommitmentReturnConflict(
                _("The collection of receipt %(token)s cannot be identified.") % {'token': payment.token})
        collections.update(zip(sorted(twins), records))
    return collections


def revert_commitment_collection(payment, collection, user=None):
    """Desfà el cobrament d'una quota com si no s'hagués fet: sense retorn ni apunt negatiu.

    Cal cridar-lo dins `transaction.atomic`, amb el pagament encara pagat (abans de tornar-lo a pendent).
    """
    statuses, missing = resolve_return_statuses()
    if missing:
        raise CommitmentReturnConflict(
            _("The payment cannot be returned: the status configuration is incomplete."))
    deposit = CommitmentDeposit.objects.select_for_update().get(pk=payment.commitment_deposit_id)
    # Amb el compromís bloquejat: s'ha pogut cancel·lar des de la comprovació de la remesa
    cancelled_token = ConfigProject.objects.filter(
        token='commitment_deposit_status_cancelled_token').values_list('value', flat=True).first()
    if cancelled_token and deposit.status and deposit.status.token == cancelled_token:
        raise CommitmentCancelledError()
    amount = Decimal(payment.amount or 0)

    reopened = reopen_settled_originals(deposit, user)
    deposit.remaining = Decimal(deposit.remaining or 0) + amount
    deposit.remaining_to_share = max(
        Decimal(deposit.remaining_to_share or 0) + reopened - amount, Decimal('0'))

    quota_ids = reopen_quotas(payment, deposit, statuses)
    # El rebut torna a estar sol·licitat: la seva quota torna a «confirmada»
    confirmed = _configured_status(PaymentCommitmentStatus, 'payment_commitment_status_confirmed_token')
    if confirmed is not None:
        quotas = PaymentCommitment.objects.filter(id__in=quota_ids)
        if payment.payment_commitment_id:
            # La quota enllaçada, encara que ja en tingués una part pagada
            quotas = quotas.filter(id=payment.payment_commitment_id)
        else:
            quotas = quotas.filter(currently_paid=0, amount=payment.amount, due_date=payment.due_date)
        cancelled_quota_token = ConfigProject.objects.filter(
            token='payment_commitment_status_cancelled_token').values_list('value', flat=True).first()
        if cancelled_quota_token:
            quotas = quotas.exclude(status__token=cancelled_quota_token)
        quotas.update(status=confirmed)

    LogCommitmentDepositMovement.objects.filter(new_payment=collection).delete()
    collection.delete()

    if deposit.remaining >= Decimal(deposit.total or 0):
        deposit.status = CommitmentDepositStatus.objects.filter(is_default=True).first() or deposit.status
    elif deposit.status == statuses['commitment_deposit_status_paid_token']:
        deposit.status = statuses['commitment_deposit_status_partially_paid_token']
    deposit.save()
    Notification.objects.filter(
        module='billing', entity='commitment-deposits', object_id=str(deposit.id),
        name__in=[LIQUIDABLE_NOTIFICATION_NAME, REVIEW_NOTIFICATION_NAME]).delete()
