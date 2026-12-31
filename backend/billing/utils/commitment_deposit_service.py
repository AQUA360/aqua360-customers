from billing.utils.commitment_deposit_resolvers import get_deposit_holder
from django.conf import settings
from django.db import transaction
from django.db.models import BooleanField, DecimalField, Exists, ExpressionWrapper, F, OuterRef, Value
from django.db.models.functions import Coalesce
from django.utils import translation
from django.utils.translation import gettext as _
from decimal import Decimal
from collections import Counter
from contextlib import contextmanager
from functools import partial
import logging
import uuid
from rest_framework.exceptions import ValidationError
from billing.models import (
    CommitmentDeposit, CommitmentDepositStatus, Payment, PaymentCommitment, PaymentCommitmentAllocation,
    PaymentCommitmentStatus, PaymentStatus,
)
from contract.models import PaymentType
from coredata.models import ConfigProject
from coredata.utils.name_utils import generate_token
from logger.models import LogCommitmentDepositMovement
from notification.models import Notification
from billing.utils.payment_service import log_payment_status, generate_payment_movement
from billing.utils.commitment_close_service import (
    LIQUIDABLE_NOTIFICATION_NAME, close_settled_commitment, has_liquidable_payments)
from billing.utils.payment_remittance_lock_service import (
    cancelled_quota_receipts, quota_receipt_collectable_reason)

logger = logging.getLogger(__name__)

def get_configured_token(config_token):
    """Valor (token d'estat) configurat al ConfigProject. Si falta, és buit o està duplicat, error de validació (400) en lloc d'un 500."""
    values = list(ConfigProject.objects.filter(token=config_token).values_list('value', flat=True)[:2])
    value = values[0] if len(values) == 1 else None
    if not value:
        raise ValidationError({'detail': _("A required status is not configured.")})
    return value


def get_configured_status(model, config_token):
    """Estat configurat al ConfigProject. Si falta la configuració o l'estat, error de validació (400) en lloc d'un 500."""
    return get_status_by_token(model, get_configured_token(config_token))


def get_status_by_token(model, token):
    """Estat amb aquest token. Si no existeix o n'hi ha mes d'un (ambigu), error de validacio (400) abans d'escriure res."""
    statuses = list(model.objects.filter(token=token)[:2])
    if len(statuses) != 1:
        raise ValidationError({'detail': _("A required status is not configured.")})
    return statuses[0]


def get_default_status(model):
    """Estat marcat com a per defecte. Si no n'hi ha cap (o n'hi ha mes d'un), error de validacio (400) en lloc d'un 500."""
    statuses = list(model.objects.filter(is_default=True)[:2])
    if len(statuses) != 1:
        raise ValidationError({'detail': _("A required status is not configured.")})
    return statuses[0]


def get_requested_payments(deposit):
    """Pagaments del compromís ja sol·licitats i encara pendents de cobrar (sense factura)."""
    pending_token = get_configured_token('payment_status_pending_token')
    return Payment.objects.filter(
        commitment_deposit=deposit, invoice__isnull=True, status__token=pending_token,
    ).order_by('due_date', 'id')


def _config_values(*config_tokens):
    # Sense validar: les lectures no han de fallar si falta algun estat
    return ConfigProject.objects.filter(token__in=config_tokens).values_list('value', flat=True)


def get_live_receipts():
    """Rebuts de compromís sol·licitats que encara es poden cobrar (també els vençuts)."""
    closed_tokens = _config_values(
        'payment_status_paid_token', 'payment_status_cancelled_token', 'payment_status_returned_token')
    return Payment.objects.filter(
        commitment_deposit__isnull=False, invoice__isnull=True,
    ).exclude(status__token__in=closed_tokens)


def get_unlinked_confirmed_quotas():
    """Quotes confirmades sense cap rebut viu enllaçat: un rebut antic és abans d'una d'aquestes."""
    return PaymentCommitment.objects.filter(
        ~Exists(get_live_receipts().filter(payment_commitment=OuterRef('pk'))),
        is_guide=True, status__token__in=_config_values('payment_commitment_status_confirmed_token'))


def annotate_live_receipt(quotas):
    """Afegeix `left_to_pay` i `has_live_receipt` a les quotes.

    Els rebuts antics no tenen la quota enllaçada: es reconeixen per venciment i import. Per a una quota no
    confirmada només compten si cap confirmada amb el mateix venciment i import n'és la propietària."""
    money = DecimalField(max_digits=10, decimal_places=2)
    linked = get_live_receipts().filter(payment_commitment=OuterRef('pk'))
    unlinked = get_live_receipts().filter(
        payment_commitment__isnull=True, commitment_deposit=OuterRef('commitment_deposit'),
        due_date=OuterRef('due_date'), amount=OuterRef('amount'))
    is_confirmed = PaymentCommitmentStatus.objects.filter(
        pk=OuterRef('status_id'), token__in=_config_values('payment_commitment_status_confirmed_token'))
    confirmed_owner = get_unlinked_confirmed_quotas().filter(
        commitment_deposit=OuterRef('commitment_deposit'), due_date=OuterRef('due_date'),
        amount=OuterRef('amount'))
    return quotas.annotate(
        left_to_pay=ExpressionWrapper(
            Coalesce(F('amount'), Value(Decimal('0'))) - Coalesce(F('currently_paid'), Value(Decimal('0'))),
            output_field=money),
        has_live_receipt=ExpressionWrapper(
            Exists(linked) | (Exists(unlinked) & (Exists(is_confirmed) | ~Exists(confirmed_owner))),
            output_field=BooleanField()),
    )


def get_requestable_quotas(quotas):
    """Quotes guia (pendents o parcials) amb import pendent i sense cap rebut viu."""
    free_tokens = _config_values(
        'payment_commitment_status_pending_token', 'payment_commitment_status_partially_paid_token')
    return annotate_live_receipt(quotas.filter(is_guide=True, status__token__in=free_tokens)).filter(
        has_live_receipt=False, left_to_pay__gt=0)


def lock_quotas(quota_ids):
    """Bloqueja els compromisos i després les quotes, en el mateix ordre que cobraments i retorns."""
    deposit_ids = PaymentCommitment.objects.filter(id__in=quota_ids).values('commitment_deposit_id')
    list(CommitmentDeposit.objects.select_for_update().filter(id__in=deposit_ids).order_by('id'))
    list(PaymentCommitment.objects.select_for_update(of=('self',)).filter(id__in=quota_ids).order_by('id'))


def lock_receipt_deposits(payment_ids):
    """Bloqueja els compromisos dels rebuts de quota. Cal cridar-ho abans de bloquejar els rebuts:
    Payment.save bloqueja primer el compromís i després el rebut.

    Retorna els ids dels compromisos bloquejats."""
    deposit_ids = Payment.objects.filter(id__in=payment_ids, invoice__isnull=True).values('commitment_deposit_id')
    return {deposit.id for deposit in
            CommitmentDeposit.objects.select_for_update().filter(id__in=deposit_ids).order_by('id')}


def _quota_receipts(payment_ids):
    return Payment.objects.filter(id__in=payment_ids, commitment_deposit__isnull=False, invoice__isnull=True)


def has_quota_receipts(payment_ids):
    return _quota_receipts(payment_ids).exists()


def lock_quota_receipts(payment_ids):
    """Bloqueja els compromisos i després els rebuts de quota, fins al final de la transacció oberta."""
    lock_receipt_deposits(payment_ids)
    list(_quota_receipts(payment_ids).select_for_update().order_by('id'))


@contextmanager
def locked_quota_receipts(payment_ids):
    """Si hi ha rebuts de quota, el bloc va en una transacció amb ells bloquejats: comprovar i escriure sense que
    s'anul·lin entremig. Sense cap, no canvia res (i el valor és False). Si és True, cal rellegir el que s'hagués
    llegit abans."""
    payment_ids = list(payment_ids)
    if not has_quota_receipts(payment_ids):
        yield False
        return
    with transaction.atomic():
        lock_quota_receipts(payment_ids)
        yield True


def _unlinked_cancelled_receipts(quota_id):
    """Rebuts antics anul·lats, sense quota enllaçada, que poden ser d'aquesta: mateix criteri que
    `annotate_live_receipt`."""
    quota = PaymentCommitment.objects.select_related('status').get(id=quota_id)
    same_quota = {'commitment_deposit': quota.commitment_deposit_id, 'due_date': quota.due_date, 'amount': quota.amount}
    is_confirmed = bool(quota.status and quota.status.token in _config_values(
        'payment_commitment_status_confirmed_token'))
    if not is_confirmed and get_unlinked_confirmed_quotas().filter(**same_quota).exists():
        return Payment.objects.none()
    return Payment.objects.filter(payment_commitment__isnull=True, **same_quota)


def check_quota_requestable(quota_id):
    """Rebutja sol·licitar una quota sense res pendent o que ja té un rebut viu. Cal una transacció oberta."""
    lock_quotas([quota_id])
    quota = annotate_live_receipt(PaymentCommitment.objects.filter(id=quota_id)).get()
    if quota.has_live_receipt:
        raise ValidationError({'detail': _(
            "The installment due on %(date)s already has a requested receipt pending collection.")
            % {'date': quota.due_date.strftime('%d/%m/%Y') if quota.due_date else '-'}})
    # Un rebut anul·lat d'abans que encara es pot cobrar: en demanar-ne un altre es cobraria dos cops
    receipts = [*cancelled_quota_receipts(Payment.objects.filter(payment_commitment_id=quota_id)),
                *cancelled_quota_receipts(_unlinked_cancelled_receipts(quota_id))]
    if any(quota_receipt_collectable_reason(receipt) for receipt in receipts):
        raise ValidationError({'detail': _(
            "The installment due on %(date)s has a cancelled receipt that can still be collected "
            "through a remittance or a joined payment.")
            % {'date': quota.due_date.strftime('%d/%m/%Y') if quota.due_date else '-'}})
    if quota.left_to_pay <= 0:
        raise ValidationError({'detail': _("The installment due on %(date)s has nothing left to pay.")
                               % {'date': quota.due_date.strftime('%d/%m/%Y') if quota.due_date else '-'}})
    return quota


def get_confirmed_quota_match(payment):
    """L'única quota confirmada amb el venciment i l'import del rebut, o None."""
    matches = list(PaymentCommitment.objects.filter(
        commitment_deposit_id=payment.commitment_deposit_id, is_guide=True,
        status__token__in=_config_values('payment_commitment_status_confirmed_token'),
        due_date=payment.due_date, amount=payment.amount)[:2])
    return matches[0] if len(matches) == 1 else None


def get_requested_payment_quota(payment):
    """Quota guia a la qual correspon un rebut sol·licitat.

    Els rebuts antics no la tenen enllaçada: es busca per venciment i import entre les confirmades sense
    rebut enllaçat i, si no en queda cap de propietària possible, entre les obertes. Torna None si hi ha
    qualsevol dubte: aleshores el cobrament es reparteix per venciment."""
    quotas = PaymentCommitment.objects.filter(
        commitment_deposit_id=payment.commitment_deposit_id, is_guide=True)
    if payment.payment_commitment_id:
        return quotas.filter(id=payment.payment_commitment_id).first()

    # Sense el mateix rebut: en introduir-lo a mà encara és viu, en el senyal ja consta cobrat
    others = get_live_receipts().filter(
        commitment_deposit_id=payment.commitment_deposit_id).exclude(id=payment.id)
    old_receipts = others.filter(payment_commitment__isnull=True)
    if old_receipts.filter(due_date=payment.due_date, amount=payment.amount).exists():
        return None

    same_quota = {'due_date': payment.due_date, 'amount': payment.amount}
    confirmed = get_unlinked_confirmed_quotas().filter(commitment_deposit_id=payment.commitment_deposit_id)
    matches = list(confirmed.filter(**same_quota)[:2])
    if not matches:
        # Una confirmada que es queda sense rebut propi (p. ex. se n'ha canviat el venciment) pot ser la seva
        if Counter(confirmed.values_list('due_date', 'amount')) - Counter(
                old_receipts.values_list('due_date', 'amount')):
            return None
        open_tokens = _config_values(
            'payment_commitment_status_pending_token', 'payment_commitment_status_partially_paid_token')
        matches = list(quotas.filter(status__token__in=open_tokens, **same_quota)[:2])
    if len(matches) != 1 or others.filter(payment_commitment=matches[0]).exists():
        return None
    return matches[0]


def prepare_quota_release(payment):
    """Quota que ha de tornar a quedar lliure en anul·lar o esborrar el rebut, amb l'estat que ha de tenir,
    o None. Cal cridar-ho amb el compromís bloquejat i abans d'escriure res."""
    quota = get_requested_payment_quota(payment)
    if quota is None:
        logger.warning("Quota of receipt %s cannot be identified: no installment is freed", payment.pk)
        return None
    quota = PaymentCommitment.objects.select_for_update().get(pk=quota.pk)
    if not quota.status or quota.status.token not in _config_values('payment_commitment_status_confirmed_token'):
        return None
    deposit = payment.commitment_deposit
    if deposit.status and deposit.status.token in _config_values('commitment_deposit_status_cancelled_token'):
        return None
    status_key = 'partially_paid' if (quota.currently_paid or 0) > 0 else 'pending'
    return quota, get_configured_status(PaymentCommitmentStatus, f'payment_commitment_status_{status_key}_token')


def release_quota(release):
    """Allibera la quota de `prepare_quota_release`, un cop el rebut ja no és viu."""
    if not release:
        return
    quota, status = release
    if annotate_live_receipt(PaymentCommitment.objects.filter(pk=quota.pk)).get().has_live_receipt:
        return
    quota.status = status
    quota.save()


def get_unrequested_amount(deposit):
    """Import de les quotes del compromís que encara no s'han sol·licitat (pendents o parcials).

    Les quotes confirmades o amb un rebut viu ja estan sol·licitades: no compten com a lliures."""
    get_configured_status(PaymentCommitmentStatus, 'payment_commitment_status_pending_token')
    get_configured_status(PaymentCommitmentStatus, 'payment_commitment_status_partially_paid_token')
    quotas = get_requestable_quotas(PaymentCommitment.objects.filter(commitment_deposit=deposit))
    return sum((quota.left_to_pay for quota in quotas), Decimal('0'))


def add_new_payment_deposit(payment, user, is_wallet=False, company_bank=None, new_payer_name=None, new_payer_nif=None,
                            source_payment=None, introduced_by_hand=False):
    # `payment` és el cobrament (PaymentCommitment no guia). `source_payment` és el Payment que s'ha cobrat,
    # si ja existeix (cobrament des del senyal); si no, es crea aquí amb add_wallet_payment.
    print("1 - adding new payment to commitment deposit")
    deposit = payment.commitment_deposit
    if not deposit:
        return
    
    payment_commitment_paid = get_configured_status(PaymentCommitmentStatus, 'payment_commitment_status_paid_token')
    payment_commitment_partially_paid = get_configured_status(PaymentCommitmentStatus, 'payment_commitment_status_partially_paid_token')
    payment_commitment_pending = get_configured_status(PaymentCommitmentStatus, 'payment_commitment_status_pending_token')
    
    # Add confirmed status as valid for payment processing
    payment_commitment_confirmed = None
    try:
        confirmed_token = ConfigProject.objects.get(token='payment_commitment_status_confirmed_token').value
        payment_commitment_confirmed = PaymentCommitmentStatus.objects.filter(token=confirmed_token).first()
    except (ConfigProject.DoesNotExist, PaymentCommitmentStatus.DoesNotExist):
        pass
    
    commitment_deposit_paid = get_configured_status(CommitmentDepositStatus, 'commitment_deposit_status_paid_token')
    commitment_deposit_partially_paid = get_configured_status(CommitmentDepositStatus, 'commitment_deposit_status_partially_paid_token')
    commitment_deposit_cancelled = get_configured_token('commitment_deposit_status_cancelled_token')
    
    if deposit.status and deposit.status.token == commitment_deposit_cancelled:
        # El cobrament ja consta, però no es reparteix a les quotes anul·lades: cal revisar-lo
        if is_wallet and source_payment is not None:
            _notify_cancelled_collection(deposit, source_payment, payment.currently_paid)
        return
    
    log_data ={
        "object": deposit,
        "previous_remaining": deposit.remaining,
        "current_remaining": deposit.remaining - payment.currently_paid,
        "user": user,
        "new_payment": payment,
    }
    
    log = LogCommitmentDepositMovement.objects.create(**log_data)
    
    deposit.remaining -= payment.currently_paid
    deposit.remaining_to_share += payment.currently_paid
    
    if deposit.remaining <= 0:
        deposit.status = commitment_deposit_paid
        log.current_status = commitment_deposit_paid
        # Cobrat del tot: en confirmar la transacció es liquiden les factures (o s'avisa)
        transaction.on_commit(partial(close_settled_commitment, deposit.pk), robust=True)
    else:
        # L'estat del dipòsit és nullable: si no n'hi ha, també s'ha de marcar com a parcial
        if not deposit.status or deposit.status.token != commitment_deposit_paid.token:
            deposit.status = commitment_deposit_partially_paid
            log.current_status = commitment_deposit_partially_paid
    
    deposit.save()
    #log.save()
    if not is_wallet:
        source_payment = add_wallet_payment(payment, user, True, company_bank=company_bank, new_payer_name=new_payer_name, new_payer_nif=new_payer_nif)
    
    
    payments_currency = payment.currently_paid
    
    valid_commitment_statuses = [payment_commitment_partially_paid, payment_commitment_pending]
    # IF CONFIRMED DO NOT PAY, ALREADY RELATED TO EXITING PAYMENT AND MONEY COULD COME FROM SOMEWHERE ELSE
    if payment_commitment_confirmed and is_wallet:
        valid_commitment_statuses.append(payment_commitment_confirmed)

    deposit_guide_payments = PaymentCommitment.objects.filter(commitment_deposit=deposit, is_guide=True, status__in=valid_commitment_statuses).order_by('due_date').distinct()

    # Quota de la qual s'havia sol·licitat el rebut cobrat
    requested_quota = None
    if is_wallet and source_payment is not None:
        requested_quota = get_requested_payment_quota(source_payment)
        # «Introduir pagament» d'un rebut dubtós: com abans, la confirmada que hi coincideix
        if not requested_quota and introduced_by_hand:
            requested_quota = get_confirmed_quota_match(source_payment)

    if requested_quota:
        # Primer la seva quota; l'excés no toca mai les quotes que tenen un rebut viu propi
        others = annotate_live_receipt(deposit_guide_payments.exclude(id=requested_quota.id))
        deposit_guide_payments = [
            *deposit_guide_payments.filter(id=requested_quota.id), *others.filter(has_live_receipt=False)]
    elif not is_wallet:
        deposit_guide_payments = annotate_live_receipt(deposit_guide_payments).filter(has_live_receipt=False)

    for com_payment in deposit_guide_payments:
        if round(payments_currency, 3) <= 0:
            break
        paid_before = Decimal(com_payment.currently_paid or 0)
        applied = max(min(com_payment.amount - paid_before, payments_currency), Decimal('0'))

        com_payment.currently_paid = paid_before + applied
        if com_payment.currently_paid >= com_payment.amount:
            com_payment.status = payment_commitment_paid
        else:
            com_payment.status = payment_commitment_partially_paid
        com_payment.save()
        payments_currency -= applied

        # Es desa quant ha pagat aquest pagament de cada quota, per poder-ho desfer exactament en retornar-lo
        if source_payment is not None and applied > 0:
            PaymentCommitmentAllocation.objects.create(
                payment=source_payment, payment_commitment=com_payment, amount=applied)

    # El que sobra d'un rebut sol·licitat queda sense assignar i s'avisa (mai error: aturaria la remesa)
    unallocated = payments_currency if requested_quota else Decimal('0')
    excess = max(-deposit.remaining, unallocated)
    if excess > 0:
        Notification.objects.create(
            token=uuid.uuid4(),
            name="Compromís de pagament excedit",
            description=f"Compromís de pagament amb pagament excedit. Total excedit: {excess}",
            module='billing',
            entity='commitment-deposits',
            object_id=deposit.id,
            is_active=True,
        )

    if has_liquidable_payments(deposit):
        Notification.objects.create(
            token=uuid.uuid4(),
            name=LIQUIDABLE_NOTIFICATION_NAME,
            description=f"Compromís de pagament {deposit.token} amb pagaments de factura liquidables",
            module='billing',
            entity='commitment-deposits',
            object_id=deposit.id,
            is_active=True,
        )
    
    


def _notify_cancelled_collection(deposit, payment, amount):
    with translation.override(settings.LANGUAGE_CODE):
        Notification.objects.create(
            token=uuid.uuid4(),
            name=_("Collection on a cancelled payment commitment"),
            description=_(
                "Receipt %(receipt)s of the cancelled payment commitment %(deposit)s has been collected "
                "(%(amount)s). It has not been applied to any installment: check whether it must be refunded.")
                % {'receipt': payment.token or payment.pk, 'deposit': deposit.token, 'amount': amount},
            module='billing',
            entity='commitment-deposits',
            object_id=deposit.id,
            is_active=True,
        )


def add_wallet_payment(commitment_payment, user, is_paid, wallet_payment_date=None, company_bank=None, new_payer_name=None, new_payer_nif=None):
    print("2 - adding new payment to commitment deposit")
    print("is paid: ", is_paid)
    payment_paid = get_configured_status(PaymentStatus, 'payment_status_paid_token')
    payment_pending = get_configured_status(PaymentStatus, 'payment_status_pending_token')
    
    with transaction.atomic():
        quota = check_quota_requestable(commitment_payment.id) if commitment_payment.is_guide else None

        # Lock the commitment deposit to avoid collisions in token generation
        deposit = CommitmentDeposit.objects.select_for_update().get(id=commitment_payment.commitment_deposit.id)
        
        prefix_token = deposit.token
        existing_tokens = Payment.objects.filter(token__startswith=prefix_token).values_list('token', flat=True)
        max_suffix = 0
        for existing_token in existing_tokens:
            if existing_token.startswith(prefix_token):
                suffix = existing_token[len(prefix_token):]
                if suffix.isdigit():
                    max_suffix = max(max_suffix, int(suffix))
        
        next_suffix = max_suffix + 1
            
        # Check for existence and increment if necessary to avoid IntegrityError
        while Payment.objects.filter(token=f"{prefix_token}{next_suffix:02d}").exists():
            next_suffix += 1

        bank_payment_token = ConfigProject.objects.get(token='bank_payment_token').value
        
        comp_bank = company_bank or (deposit.contract.payment.company_iban if deposit.contract and deposit.contract.payment and deposit.contract.payment.company_iban else None)
        payment_bank_val = comp_bank.iban if comp_bank else commitment_payment.payment_bank_final
        payment_swift_val = comp_bank.swift if comp_bank else commitment_payment.payment_swift_final

        # Pagador per defecte: titular de l'IBAN del contracte; sense contracte, la persona del compromís
        contract_payment = deposit.contract.payment if deposit.contract else None
        iban_person = contract_payment.IBAN.person if contract_payment and contract_payment.IBAN and contract_payment.IBAN.person else None
        payer = iban_person or get_deposit_holder(deposit)

        payment_data = {
            #"token": generate_token(Payment),
            "token": f"{prefix_token}{next_suffix:02d}",
            "name": f"COMPROMÍS DE PAGAMENT {deposit.token}",
            "status": payment_paid if is_paid else payment_pending,
            "contract": deposit.contract,
            "customer_final": deposit.customer_final,
            "customer_token_final": deposit.customer_token_final,
            "payer_final": new_payer_name if new_payer_name else f"{payer.name} {payer.surname}" if payer else deposit.customer_final,
            "payer_token_final": new_payer_nif if new_payer_nif else payer.token if payer else deposit.customer_token_final,
            "commitment_deposit": deposit,
            "amount": quota.left_to_pay if quota else commitment_payment.currently_paid,
            "payment_commitment": quota,
            "payment_type": commitment_payment.payment_type.name,
            "payment_type_token": commitment_payment.payment_type.token,
            "payment_bank": payment_bank_val,
            "payment_swift": payment_swift_val,
            "address_final": deposit.address_final,
            "location_final": deposit.location_final,
            "payment_date": wallet_payment_date if wallet_payment_date else commitment_payment.payment_date,
            "due_date": commitment_payment.due_date if commitment_payment.is_guide else commitment_payment.payment_date,
        }
        payment = Payment.objects.create(**payment_data)
        if is_paid:
            payment.status = payment_pending
            log_payment_status(
                payment,
                payment_paid,
                user,
                payment.payment_date
            )
            generate_payment_movement(
                payment,
                payment_paid,
                payment.payment_date,
                payment.payment_type_token,
                payment.payment_bank,
                user,
                None,
                payment.remittances.filter(sent_at__isnull=False).order_by('-sent_at').first()
            )
            payment.status = payment_paid

        if commitment_payment.payment_type.token == bank_payment_token:
            from billing.utils.payment_pdf_service import generate_report_payment_pdf
            
            document, _ = generate_report_payment_pdf(payment)
            payment.document = document
            payment._skip_signal = True
            payment.save()
        print("after creating payment")
        return payment
        
    
def wallet_payment_deposit_update(payment, user):
    from billing.serializers.payment_commitment_serializer import PaymentCommitmentSaveSerializer
    
    commitment_deposit = payment.commitment_deposit
    """ payment._skip_signal = True
    #log_payment_status(payment, status, user)
    payment.status = status
    payment.save() """
    
    payment_type = PaymentType.objects.filter(token=payment.payment_type_token).first()
    total_payments = PaymentCommitment.objects.filter(commitment_deposit=commitment_deposit, is_guide=False).count()
    
    payment_data = {
        #"token": generate_token(PaymentCommitment),
        "token": f"{commitment_deposit.token}{total_payments}",
        "commitment_deposit_id": commitment_deposit.id,
        "payment_type_id": payment_type.id,
        "currently_paid": payment.amount,
        "payment_date": payment.payment_date,
        "is_guide": False,
        "is_wallet": True,
        # El pagament cobrat: serveix per registrar a quines quotes s'ha aplicat
        "payment_id": payment.id,
        "introduced_by_hand": getattr(payment, '_introduced_by_hand', False),
    }
    
    PaymentCommitmentSaveSerializer(commitment_deposit, context={'user': user}).create(payment_data)
    
def update_deposit(invoice_payment):
    status_paid = get_configured_status(PaymentStatus, 'payment_status_paid_token')
    if invoice_payment.status != status_paid:
        return
    
    # Sense factura no hi ha cap dipòsit associat (filtrar per factura nul·la agafaria dipòsits sense factures)
    if invoice_payment.invoice_id is None:
        return
    commitment_deposits = CommitmentDeposit.objects.filter(invoices=invoice_payment.invoice)
    # Un pagament sense dipòsit de compromís no depèn de la configuració d'estats de dipòsit
    if not commitment_deposits.exists():
        return
    
    status_cancelled_token = get_configured_token('commitment_deposit_status_cancelled_token')
    commitment_deposits = commitment_deposits.exclude(status__token=status_cancelled_token)
    paid_status = get_configured_status(CommitmentDepositStatus, 'commitment_deposit_status_paid_token')
    partially_paid_status = get_configured_status(CommitmentDepositStatus, 'commitment_deposit_status_partially_paid_token')
    for deposit in commitment_deposits:
        if deposit.remaining == 0 and deposit.remaining_to_share == 0:
            deposit.status = paid_status
        else:
            if deposit.status.token != paid_status.token:
                deposit.status = partially_paid_status
        #deposit.remaining_to_share -= invoice_payment.amount
        deposit.save()
