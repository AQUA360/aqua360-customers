from billing.utils.commitment_deposit_resolvers import get_deposit_holder
from django.db import transaction
from django.utils.translation import gettext as _
from decimal import Decimal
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


def get_requested_payment_quota(payment):
    """Quota confirmada del compromís que correspon a un pagament sol·licitat (mateix venciment i import).

    Torna None si no n'hi ha cap o n'hi ha més d'una: aleshores no es pot identificar sense ambigüitat."""
    confirmed_token = get_configured_token('payment_commitment_status_confirmed_token')
    quotas = list(PaymentCommitment.objects.filter(
        commitment_deposit=payment.commitment_deposit, is_guide=True, status__token=confirmed_token,
        due_date=payment.due_date, amount=payment.amount)[:2])
    return quotas[0] if len(quotas) == 1 else None


def get_unrequested_amount(deposit):
    """Import de les quotes del compromís que encara no s'han sol·licitat (pendents o parcials).

    Les quotes confirmades ja tenen un pagament sol·licitat: no compten com a lliures."""
    free_tokens = [
        get_configured_status(PaymentCommitmentStatus, 'payment_commitment_status_pending_token').token,
        get_configured_status(PaymentCommitmentStatus, 'payment_commitment_status_partially_paid_token').token,
    ]
    total = Decimal('0')
    quotes = PaymentCommitment.objects.filter(commitment_deposit=deposit, is_guide=True, status__token__in=free_tokens)
    for quota in quotes:
        total += max(Decimal(quota.amount or 0) - Decimal(quota.currently_paid or 0), Decimal('0'))
    return total


def add_new_payment_deposit(payment, user, is_wallet=False, company_bank=None, new_payer_name=None, new_payer_nif=None,
                            confirmed_only=False, confirmed_quota_id=None, source_payment=None):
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
        if deposit.remaining < 0:
            notification_save = {
                'token': uuid.uuid4(),
                'name': f"Compromís de pagament excedit",
                'description': f"Compromís de pagament amb pagament excedit. Total excedit: {abs(deposit.remaining)}",
                'module': 'billing',
                'entity': 'commitment-deposits',
                'object_id': deposit.id,
                'is_active': True
            }
            notification = Notification.objects.create(**notification_save)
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
        if confirmed_only:
            # Cobrament d'un pagament ja sol·licitat: només paga les quotes confirmades, mai les lliures.
            valid_commitment_statuses = [payment_commitment_confirmed]
        
    deposit_guide_payments = PaymentCommitment.objects.filter(commitment_deposit=deposit, is_guide=True, status__in=valid_commitment_statuses).order_by('due_date').distinct()
    
    if confirmed_only:
        # Només es paga la quota identificada del pagament cobrat; si no n'hi ha, no es paga cap.
        deposit_guide_payments = deposit_guide_payments.filter(id=confirmed_quota_id)
    
    for com_payment in deposit_guide_payments:
        paid_before = Decimal(com_payment.currently_paid or 0)
        left_to_pay = float(com_payment.amount) - float(com_payment.currently_paid)

        if left_to_pay > payments_currency and round(payments_currency, 3) > 0:
            com_payment.currently_paid += payments_currency
            com_payment.status = payment_commitment_partially_paid
            com_payment.save()
            payments_currency = 0
        else:
            com_payment.currently_paid = com_payment.amount
            #com_payment.status = payment_commitment_paid
            com_payment.save()
            payments_currency -= Decimal(float(left_to_pay))
        
        if com_payment.currently_paid == com_payment.amount:
            com_payment.status = payment_commitment_paid
            com_payment.save()
        else:
            if payments_currency > 0:
                com_payment.status = payment_commitment_partially_paid

        # Es desa quant ha pagat aquest pagament de cada quota, per poder-ho desfer exactament en retornar-lo
        applied = Decimal(com_payment.currently_paid or 0) - paid_before
        if source_payment is not None and applied > 0:
            PaymentCommitmentAllocation.objects.create(
                payment=source_payment, payment_commitment=com_payment, amount=applied)
        
        if round(payments_currency, 3) <= 0:
            break
    
    payment_status_paid = get_configured_status(PaymentStatus, 'payment_status_paid_token')
    payments_invoices = Payment.objects.filter(invoice__in=deposit.invoices.all()).exclude(status=payment_status_paid)
    usable_remaining = False
    counter = 0
    while not usable_remaining and counter < len(payments_invoices):
        payment = payments_invoices[counter]
        if payment.amount <= deposit.remaining_to_share:
            usable_remaining = True
            notification_save = {
            'token': uuid.uuid4(),
            'name': f"Pagament liquidable",
            'description': f"Compromís de pagament {deposit.token} amb pagaments de factura liquidables",
            'module': 'billing',
            'entity': 'commitment-deposits',
            'object_id': deposit.id,
            'is_active': True
            }
            Notification.objects.create(**notification_save)
            
        counter += 1
    
    


def add_wallet_payment(commitment_payment, user, is_paid, wallet_payment_date=None, company_bank=None, new_payer_name=None, new_payer_nif=None):
    print("2 - adding new payment to commitment deposit")
    print("is paid: ", is_paid)
    payment_paid = get_configured_status(PaymentStatus, 'payment_status_paid_token')
    payment_pending = get_configured_status(PaymentStatus, 'payment_status_pending_token')
    
    with transaction.atomic():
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
            "amount": commitment_payment.amount if commitment_payment.is_guide else commitment_payment.currently_paid,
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
        "confirmed_only": getattr(payment, '_confirmed_only', False),
        "confirmed_quota_id": getattr(payment, '_confirmed_quota_id', None),
        # El pagament cobrat: serveix per registrar a quines quotes s'ha aplicat
        "payment_id": payment.id,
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
