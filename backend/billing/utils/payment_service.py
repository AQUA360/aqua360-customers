from billing.utils.commitment_deposit_resolvers import get_deposit_holder
from http.client import PAYMENT_REQUIRED
import logging
import re
from django.utils import timezone
from billing.models import CommitmentDeposit, DocumentSEPA, DocumentSEPALine, Invoice, InvoiceStatus, Payment, PaymentMovement, PaymentStatus
from billing.utils.invoice_service import change_status_logger, check_paid_invoice_cut_supply_point
from contract.models import Contract, PaymentType, PiggyBank, PiggyBankMovement
from coredata.models import ConfigProject
from coredata.utils.name_utils import generate_token
from logger.models import LogPaymentStatusChange
from pricing.models import ProductOrigin
from django.db import transaction
from django.db.models import F, Q
from django.db.models.signals import post_save, pre_save

logger = logging.getLogger(__name__)

def generate_mandate_id(general_payment, mandate_token, overwrite = None):
    # mandate token = contract/connection token
    # continue sequence = True if found difference in payment/iban
    # is new mandate = True if new mandate is being created
    
    #
    # FORMAT
    # MANDATE_TOKEN + P + GENERAL_PAYMENT_ID + S + SEQUENCE (001)
    # EX: 123456789P1500S002
    #
    
    if not general_payment:
        print("ERROR: NO GENERAL PAYMENT")
        return
    clean_mandate_token = re.sub(r'[^a-zA-Z0-9]', '', mandate_token)
    sequence = "000"
    
    previous_own_mandate = general_payment.mandate_logs.filter(
        is_manual=False
    ).order_by('-created_at').first()
    
    
    if previous_own_mandate and "S" in previous_own_mandate.new_mandate_id:
        sequence = previous_own_mandate.new_mandate_id.split("S")[1]
        sequence = int(sequence) + 1
        sequence = str(sequence).zfill(3)
    mandate_id = f"{clean_mandate_token}P{general_payment.id}S{sequence}"
    return mandate_id


# AVÍS PERSONALITZACIÓ: el *_personalized.py que es carrega aquí no és en aquest
# repositori, sinó que és una còpia pròpia d'algunes instal·lacions. Si canvies una
# funció que pot substituir, revisa'n també les còpies: el canvi d'aquí no els arriba.
# Permet personalitzar per client: si existeix generate_mandate_id_personalized,
# s'usa la seva generate_mandate_id en lloc de la d'aquest mòdul.
try:
    from billing.utils import generate_mandate_id_personalized
    if hasattr(generate_mandate_id_personalized, 'generate_mandate_id'):
        generate_mandate_id = generate_mandate_id_personalized.generate_mandate_id
except ImportError:
    pass


def general_payment_reference_count(general_payment):
    """Quantes entitats apunten a aquesta GeneralPayment.

    `Contract.payment` és una FK normal, no un OneToOne: la importació
    inicial va crear una GeneralPayment per (titular, compte) i hi va
    vincular tots els contractes d'aquell titular, de manera que la fila
    pot estar compartida.
    """
    from contract.models import ContractRequest, GeneralInvoice
    from service.models import ConnectionRequest
    return (
        Contract.objects.filter(payment=general_payment).count()
        + GeneralInvoice.objects.filter(payment=general_payment).count()
        + ContractRequest.objects.filter(payment=general_payment).count()
        + ConnectionRequest.objects.filter(payment=general_payment).count()
    )


def split_general_payment(general_payment):
    """Còpia la GeneralPayment per no arrossegar la resta de contractes.

    Els mandate logs i el document SEPA es queden a la fila original:
    pertanyen a l'historial dels contractes que no s'estan modificant. La
    còpia arrenca sense document SEPA, que és el que toca quan hi ha un
    compte nou (cal una ordre de domiciliació nova).
    """
    from billing.models import GeneralPayment
    copy = GeneralPayment.objects.get(pk=general_payment.pk)
    copy.pk = None
    copy.save()
    return copy



def get_payment_SEPA_data(payments, payment_data):
    print("\n\nGET PAYMENT SEPA DATA (DEPRECATED)")
    try:
        lines = DocumentSEPALine.objects.filter(payments__in=payments)
        document = DocumentSEPA.objects.filter(lines__in=lines).first()
        if not document:
            document = DocumentSEPA.objects.create()
        print("document")
        print(document)
        try:
            lines.delete()
        except:
            raise Exception("Error deleting temp lines")
    except:
        document = DocumentSEPA.objects.create()
    """ 
    try:
        lines = DocumentSEPALine.objects.filter(payments__in=payments)
        print("lines")
        print(lines)
        prev_document = DocumentSEPA.objects.filter(lines__in=lines)
        prev_document.delete()
    except:
        print("problem deleting previous document")
        pass
    document = DocumentSEPA.objects.create()
    """
    origins = []
    payment_origins = payment_data['origins']
    date_start = payment_data['start_date']
    date_end = payment_data['end_date']
    for origin in payment_origins:
        origins.append(ProductOrigin.objects.get(id=origin))
    grouped_payments = {}
    anomalies = {}
    invoices = []
    commitment_deposits = []
    status_pending = ConfigProject.objects.get(token='payment_status_pending_token').value
    payment_status = PaymentStatus.objects.get(token=status_pending)

    for payment_id in payments:
        print("\n\nPAYMENT ID")
        payment = Payment.objects.get(id=payment_id)
        address = ""
        location = ""
        if payment.invoice:
            invoice = payment.invoice.id
            invoices.append(invoice)
            customer_token = payment.invoice.customer_token_final
            customer_name = payment.invoice.customer_final
            address = payment.invoice.address_final if payment.invoice.address_final else ''
            location = payment.invoice.location_final if payment.invoice.location_final else ''
        if payment.commitment_deposit:
            commitment_deposit = payment.commitment_deposit.id
            commitment_deposits.append(commitment_deposit)
            deposit_contract = payment.commitment_deposit.contract
            deposit_holder = get_deposit_holder(payment.commitment_deposit)
            customer_token = deposit_holder.token if deposit_holder else payment.commitment_deposit.customer_token_final
            customer_name = f'{deposit_holder.name} {deposit_holder.surname}' if deposit_holder else payment.commitment_deposit.customer_final
            address_instance = deposit_contract.address_billing.address if deposit_contract and deposit_contract.address_billing and deposit_contract.address_billing.address else None
            address = f"{address_instance.street} {address_instance.street_number}" if address_instance else ''
            location = f"{address_instance.postal_code} {address_instance.city}, {address_instance.province} - {address_instance.country}" if address_instance else ''
        
        
        payment_iban = payment.payment_bank
        payment_swift = payment.payment_swift
        amount = float(payment.amount)

        key = f"{payment_iban}_{customer_token}"

        if payment_iban in grouped_payments:
            if customer_token in grouped_payments[payment_iban]:
                grouped_payments[payment_iban][customer_token]['amount'] += amount
                grouped_payments[payment_iban][customer_token]['payment_ids'].append(payment_id)
            else:
                if customer_token not in anomalies:
                    anomalies[key] = {'amount': 0, 'count': 0}
                
                anomalies[key]['amount'] += amount
                anomalies[key]['token'] = customer_token
                anomalies[key]['iban'] = payment_iban
                anomalies[key]['swift'] = payment_swift
                anomalies[key]['tax_name'] = customer_name
                anomalies[key]['due_date'] = payment.due_date
                anomalies[key]['count'] += 1

                grouped_payments[payment_iban][customer_token] = {
                    'amount': amount,
                    'iban': payment_iban,
                    'swift': payment_swift if payment_swift else '',
                    'tax_name': customer_name,
                    'due_date': payment.due_date,
                    'address': address,
                    'location': location,
                    'is_anomaly': True  
                }
                if 'payment_ids' not in grouped_payments[payment_iban][customer_token]:
                    grouped_payments[payment_iban][customer_token]['payment_ids'] = []

                # Now append the payment ID to the payment_ids array
                grouped_payments[payment_iban][customer_token]['payment_ids'].append(payment_id)

                # Mark all payments under this IBAN as anomalies
                for other_token in grouped_payments[payment_iban]:
                    grouped_payments[payment_iban][other_token]['is_anomaly'] = True
        else:
            grouped_payments[payment_iban] = {
                customer_token: {
                    'amount': amount,
                    'iban': payment_iban,
                    'swift': payment_swift if payment_swift else '',
                    'tax_name': customer_name,
                    'due_date': payment.due_date,
                    'address': address,
                    'location': location,
                    'is_anomaly': False
                }
            }
            if 'payment_ids' not in grouped_payments[payment_iban][customer_token]:
                    grouped_payments[payment_iban][customer_token]['payment_ids'] = []
            grouped_payments[payment_iban][customer_token]['payment_ids'].append(payment_id)
    
    document.invoices.set(invoices)
    document.commitment_deposits.set(commitment_deposits)
    document.save()
    # Sort grouped_payments so anomalies come first within each IBAN
    for iban in grouped_payments:
        grouped_payments[iban] = dict(sorted(
            grouped_payments[iban].items(),
            key=lambda item: not item[1]['is_anomaly']
        ))
    
    # Save grouped payments to the database
    for iban, customers in grouped_payments.items():
        for token, data in customers.items():
            line = DocumentSEPALine.objects.create(line_number=len(grouped_payments.items()))
            payments_to_add = Payment.objects.filter(payment_bank=iban, status=payment_status, id__in=payments)
            if date_start and date_end:
                payments_to_add = payments_to_add.filter(payment_date__range=(date_start, date_end))
            elif date_start:
                payments_to_add = payments_to_add.filter(payment_date__gte=date_start)
            elif date_end:
                payments_to_add = payments_to_add.filter(payment_date__lte=date_end)

            for payment in payments_to_add:
                if payment.invoice:
                    if payment.invoice.origin in origins:
                        line.payments.add(payment)
                if payment.commitment_deposit:
                    line.payments.add(payment)
            document.lines.add(line)

    # Només recomptes: IBAN, noms i adreces dels clients no s'escriuen al log.
    logger.info(
        "Remesa SEPA %s: %s comptes agrupats, %s anomalies",
        document.pk, len(grouped_payments), len(anomalies),
    )

    return document, anomalies, grouped_payments

def get_sii_invoices(data):
    issue_start_date = data.get("issue_start_date", None)
    issue_end_date = data.get("issue_end_date", None)
    expire_start_date = data.get("expire_start_date", None)
    expire_end_date = data.get("expire_end_date", None)
    invoice_statuses = data.get("invoice_statuses", [])
    invoice_series = data.get("invoice_series", [])
    origin_ids = data.get("origin", [])
    
    invoice_filter = Q()
    if issue_start_date == issue_end_date:
        invoice_filter &= Q(issue_date=issue_start_date)
    else:
        invoice_filter &= Q(issue_date__range=(issue_start_date, issue_end_date))
    
    if invoice_statuses and len(invoice_statuses) > 0:
        invoice_filter &= Q(status__id__in=invoice_statuses)
    if invoice_series and len(invoice_series) > 0:
        invoice_filter &= Q(serie__id__in=invoice_series)
    if origin_ids and len(origin_ids) > 0:
        invoice_filter &= Q(origin__id__in=origin_ids)
    
    invoices = Invoice.objects.filter(invoice_filter)
    return invoices

def get_status_map():
    tokens = [
        "payment_status_paid_token",
        "payment_status_pending_token",
        "payment_status_expired_token",
        "payment_status_commitment_token",
        "payment_status_endowment_token",
        "payment_status_irrecoverable_token",
        "payment_status_sent_token",
        "payment_status_returned_token",
        "payment_status_cancelled_token",
        "payment_status_piggy_token",
        "payment_status_payoff_token"
    ]
    return {
        token: PaymentStatus.objects.get(token=ConfigProject.objects.get(token=token).value)
        for token in tokens
    }

def get_acting_user(user=None):
    # Sense usuari explícit, el de la petició o el de qui ha encuat la tasca de Celery
    if user:
        return user
    from contract.middleware import get_current_user
    return get_current_user()

def log_payment_status(payment, payment_status, user, payment_date=None, payment_type_token=None):
    paid_token = ConfigProject.objects.get(token='payment_status_paid_token').value
    piggy_token = ConfigProject.objects.get(token='payment_status_piggy_token').value
    LogPaymentStatusChange.objects.create(
        object=payment,
        previous_status=payment.status,
        current_status=payment_status,
        used_payment_token=payment_type_token if payment_type_token else payment.payment_type_token,
        user=get_acting_user(user),
        timestamp= payment_date if payment_status.token in [paid_token, piggy_token] and payment_date else timezone.now()
    )

def generate_payment_movement(payment, payment_status, payment_date, payment_type_token, payment_bank, user, reject_motive = None, payment_remittance = None, add_bank = False):
    # DECLARING PAYMENT TYPE SINCE WHEN PAYING MANUALy PAYMENT TYPE CHANGES LIKE STATUS (NOT SAME AS CURRENT IN PAYMENT)
    paid_status_token = ConfigProject.objects.get(token='payment_status_paid_token').value
    piggy_status_token = ConfigProject.objects.get(token='payment_status_piggy_token').value
    cancelled_status_token = ConfigProject.objects.get(token='payment_status_cancelled_token').value
    payoff_status_token = ConfigProject.objects.get(token='payment_status_payoff_token').value
    
    """ if payment_status.token == cancelled_status_token:
        return None """
    
    try:
        payment_type = PaymentType.objects.get(token=payment_type_token)
    except Exception as e:
        print(e)
        payment_type = None
    is_positive = None
    if payment_status.token in [paid_status_token]:
        is_positive = True
    # Un rebut de quota anul·lat amb el compromís que es cobra per remesa: són diners que entren
    collects_cancelled_quota = (
        is_positive and payment.status.token == cancelled_status_token
        and payment.commitment_deposit_id and not payment.invoice_id)
    if not collects_cancelled_quota and (
            payment.status.token in [paid_status_token, cancelled_status_token]
            or payment_status.token in [payoff_status_token, piggy_status_token]):
        is_positive = False
    
    if is_positive is None:
        return None
    if not payment_date:
        raise Exception("Payment date is required")
    
    new_movement = PaymentMovement.objects.create(
        token = generate_token(PaymentMovement),
        user = get_acting_user(user),
        payment = payment,
        movement_date = payment_date,
        payment_type = payment_type,
        payment_bank = payment_bank if payment_type_token == "DIRECT_DEBIT" or add_bank else None,
        previous_status = payment.status,
        current_status = payment_status,
        reject_motive = reject_motive,
        payment_remittance = payment_remittance if payment_type_token == "DIRECT_DEBIT" or add_bank else None,
        is_positive = is_positive,
        payment_origin = payment.payment_origin_choice,
        is_active = True,
    )
    return new_movement

def get_unreturned_direct_debit_movement(payment, until_date=None):
    # Últim cobrament per domiciliació del pagament que el banc encara no ha retornat
    paid_token = ConfigProject.objects.get(token='payment_status_paid_token').value
    returned_token = ConfigProject.objects.get(token='payment_status_returned_token').value
    movements = payment.movements.filter(is_active=True)
    if until_date:
        movements = movements.filter(movement_date__lte=until_date)
    direct_debit_movement = movements.filter(
        payment_type__token='DIRECT_DEBIT',
        current_status__token=paid_token,
    ).order_by('-movement_date', '-timestamp').first()
    if not direct_debit_movement:
        return None
    if payment.movements.filter(
        is_active=True,
        current_status__token=returned_token,
        timestamp__gt=direct_debit_movement.timestamp,
    ).exists():
        return None
    return direct_debit_movement

def is_paid_by_direct_debit_with_other_method(payment, until_date=None):
    # Pagament cobrat per domiciliació al qual després s'ha canviat el mètode sense fer cap
    # retorn: el pagament diu un altre mètode, però el moviment comptable continua sent domiciliació
    paid_token = ConfigProject.objects.get(token='payment_status_paid_token').value
    if not payment.status or payment.status.token != paid_token or payment.payment_type_token == 'DIRECT_DEBIT':
        return False
    return get_unreturned_direct_debit_movement(payment, until_date) is not None

def generate_method_change_rejection_movements(payment, returned_status, rejection_date, payment_bank, user, reject_motive=None, payment_remittance=None):
    # Retorn d'una domiciliació d'un pagament que ja consta pagat per un altre mètode: es retorna
    # la domiciliació (moviment negatiu) i es torna a cobrar amb el mètode actual (moviment positiu),
    # com si s'hagués fet el retorn abans del canvi. El pagament i la factura continuen pagats.
    # Tot o res: un retorn sense el nou cobrament deixaria el pagament pagat amb la domiciliació
    # retornada, i un nou intent ja no el tornaria a cobrar perquè la domiciliació consta retornada
    paid_status = payment.status
    with transaction.atomic():
        log_payment_status(payment, returned_status, user, rejection_date, 'DIRECT_DEBIT')
        generate_payment_movement(
            payment, returned_status,
            rejection_date, 'DIRECT_DEBIT',
            payment_bank, user,
            reject_motive, payment_remittance)
        payment.status = returned_status
        try:
            log_payment_status(payment, paid_status, user, rejection_date)
            generate_payment_movement(
                payment, paid_status,
                rejection_date, payment.payment_type_token,
                payment.payment_bank, user)
        finally:
            payment.status = paid_status

def add_negative_payment_to_balance(payment, payment_date):
    """
    Liquida un pagament negatiu (factura negativa o abonament) afegint-ne l'import
    al saldo del client en comptes de retornar-l'hi per transferència.
    Fa servir el moneder del contracte de la factura o, si la factura és d'una
    sol·licitud sense contracte, el de la persona.
    """
    from coredata.models import PersonPiggyBankMovement

    amount = abs(payment.amount)
    invoice = payment.invoice
    contract = payment.contract
    if invoice and invoice.contract:
        contract = invoice.contract
    elif invoice and invoice.contract_termination:
        contract = invoice.contract_termination.contract

    if contract and contract.piggy_bank:
        piggy_bank = contract.piggy_bank
        # Actualització atòmica: dos abonaments simultanis al mateix moneder no
        # es poden trepitjar.
        PiggyBank.objects.filter(id=piggy_bank.id).update(amount=F('amount') + amount)
        return PiggyBankMovement.objects.create(
            token=generate_token(PiggyBankMovement),
            piggy_bank=piggy_bank,
            amount=amount,
            is_positive=True,
            movement_date=payment_date,
            payment=payment,
        )

    request = invoice and (invoice.connection_request or invoice.contract_request)
    person = request.person if request else None
    if not contract and person and person.piggy_bank:
        piggy_bank = person.piggy_bank
        type(piggy_bank).objects.filter(id=piggy_bank.id).update(amount=F('amount') + amount)
        return PersonPiggyBankMovement.objects.create(
            token=generate_token(PersonPiggyBankMovement),
            person_piggy_bank=piggy_bank,
            amount=amount,
            is_positive=True,
            movement_date=payment_date,
            payment=payment,
        )

    raise ValueError("Piggy bank not found to add the payment to the balance")


def settle_negative_payment_to_piggy(payment, user, payment_date=None):
    """
    Abona un pagament negatiu al saldo i el marca amb payment_status_piggy_token
    (igual que el retorn de fiança), generant el moviment BALANCE corresponent.
    Desconnecta els signals de pagament perquè no es dupliquin log i moviment.
    """
    if payment.amount is None or payment.amount >= 0:
        raise ValueError("Payment amount must be negative")

    payment_date = payment_date or timezone.localdate()
    paid_token = ConfigProject.objects.get(token='payment_status_paid_token').value
    cancelled_token = ConfigProject.objects.get(token='payment_status_cancelled_token').value
    piggy_status = PaymentStatus.objects.get(
        token=ConfigProject.objects.get(token='payment_status_piggy_token').value
    )
    balance_type = PaymentType.objects.get(token="BALANCE")
    paid_invoice_token = ConfigProject.objects.get(token='invoice_status_paid_token').value

    if payment.status and payment.status.token in (paid_token, cancelled_token, piggy_status.token):
        raise ValueError("Payment already settled")
    if payment.remittances.filter(sent_at__isnull=True).exists():
        raise ValueError("Payment belongs to a pending remittance.")

    disconnect_payment_signals()
    try:
        add_negative_payment_to_balance(payment, payment_date)
        log_payment_status(payment, piggy_status, user, payment_date, balance_type.token)
        generate_payment_movement(
            payment, piggy_status,
            payment_date, balance_type.token,
            None, user,
            None, None,
        )
        payment.status = piggy_status
        payment.payment_type = balance_type.name
        payment.payment_type_token = balance_type.token
        payment.payment_date = payment_date
        payment.paid_at = payment_date
        payment.save()

        # Sense update_payment: cal marcar la factura pagada aquí.
        # abs() perquè remaining = total - paid falla amb imports negatius
        # (un abonament "de més" deixaria remaining > 0 i no marcaría pagada).
        invoice = payment.invoice
        if invoice:
            paid_status = InvoiceStatus.objects.get(token=paid_invoice_token)
            piggy_token = piggy_status.token
            total_paid = sum(
                (p.amount or 0)
                for p in invoice.payments.filter(status__token__in=[paid_token, piggy_token])
            )
            invoice_total = float(invoice.total_final or 0)
            fully_paid = abs(float(total_paid)) + 0.001 >= abs(invoice_total)
            if fully_paid:
                if not invoice.status or invoice.status.token != paid_invoice_token:
                    log_invoice_status(invoice, paid_status, user)
                    invoice.status = paid_status
                invoice.payment_type_final = balance_type.name
                invoice.payment_type_token_final = balance_type.token
                invoice.save()
                check_paid_invoice_cut_supply_point(invoice, user)
    finally:
        reconnect_payment_signals()

    payment.refresh_from_db()
    return payment


def save_negative_invoice_to_piggy_bank(invoice, user, payment_date=None):
    """
    Factura amb total_final negatiu (no abonament/payoff): abona l'import al
    saldo del client i marca els pagaments amb payment_status_piggy_token.
    La factura queda pagada via el signal d'actualització de pagaments.
    """
    if invoice.total_final is None or invoice.total_final >= 0:
        raise ValueError("Invoice total must be negative")

    payoff_token = ConfigProject.objects.get(token='invoice_status_payoff_token').value
    paid_token = ConfigProject.objects.get(token='invoice_status_paid_token').value
    if invoice.status and invoice.status.token == payoff_token:
        raise ValueError("Payoff invoices cannot be saved to piggy bank")
    if invoice.status and invoice.status.token == paid_token:
        raise ValueError("Invoice is already paid")

    payment_date = payment_date or timezone.localdate()
    paid_payment_token = ConfigProject.objects.get(token='payment_status_paid_token').value
    cancelled_payment_token = ConfigProject.objects.get(token='payment_status_cancelled_token').value
    piggy_token = ConfigProject.objects.get(token='payment_status_piggy_token').value
    settled_tokens = {paid_payment_token, cancelled_payment_token, piggy_token}
    balance_type = PaymentType.objects.get(token="BALANCE")

    payments = list(invoice.payments.select_for_update().all())
    unsettled = [
        payment for payment in payments
        if payment.amount is not None
        and payment.amount < 0
        and (not payment.status or payment.status.token not in settled_tokens)
    ]
    if not unsettled:
        raise ValueError("No unsettled negative payments to save to piggy bank")

    for payment in unsettled:
        settle_negative_payment_to_piggy(payment, user, payment_date)

    invoice.refresh_from_db()
    paid_status = InvoiceStatus.objects.get(token=paid_token)
    disconnect_payment_signals()
    try:
        # El signal de pagament ja hauria de deixar la factura pagada; reforcem
        # estat, mètode BALANCE per si els signals estaven desconnectats.
        if not invoice.status or invoice.status.token != paid_token:
            log_invoice_status(invoice, paid_status, user)
            invoice.status = paid_status
        invoice.payment_type_final = balance_type.name
        invoice.payment_type_token_final = balance_type.token
        invoice.save()
        check_paid_invoice_cut_supply_point(invoice, user)
    finally:
        reconnect_payment_signals()
    return invoice


def log_invoice_status(invoice, invoice_status, current_user=None):
    change_status_logger(get_acting_user(current_user), invoice, invoice_status)


def check_claim_payments_for_paid_invoice(invoice, user=None):
    """
    Quan una factura queda pagada amb almenys un pagament en estat PAID
    (no només piggy), actualitza els ClaimRequestPayment associats i, si
    tots els del contracte dins la reclamació estan pagats, els marca
    com a exclosos. Es pot cridar amb els signals desconnectats.
    """
    if not invoice or not invoice.status:
        return

    paid_invoice_token = ConfigProject.objects.get(token='invoice_status_paid_token').value
    if invoice.status.token != paid_invoice_token:
        return

    paid_payment_token = ConfigProject.objects.get(token='payment_status_paid_token').value
    # Només PAID real: un abonament només a moneder no ha d'excloure la reclamació
    if not invoice.payments.filter(status__token=paid_payment_token).exists():
        return

    from claimrequest.models import ClaimRequestPayment, VulnerabilityRequest, VulnerabilityRequestStatus, ClaimRequest
    from logger.models import LogClaimRequestContractChange

    user = get_acting_user(user)
    claim_payments = ClaimRequestPayment.objects.filter(payment__invoice=invoice)
    if not claim_payments.exists():
        return

    vulnerable_status_approved = VulnerabilityRequestStatus.objects.get(
        token=ConfigProject.objects.get(token='vulnerability_request_status_accepted_token').value
    )

    excluded_contracts = set()

    for claim_payment in claim_payments:
        claim_payment.is_paid = True
        vulnerability_request = VulnerabilityRequest.objects.filter(
            claim_request=claim_payment.claim_request,
            status=vulnerable_status_approved,
        )
        claim_payment.is_vulnerable = (
            bool(invoice.contract and vulnerability_request.exists())
            if invoice.contract else False
        )
        claim_payment.save(update_fields=['is_paid', 'is_vulnerable', 'updated_at'])

        if not claim_payment.contract_id or not claim_payment.claim_request_id:
            continue

        contract_key = (claim_payment.claim_request_id, claim_payment.contract_id)
        if contract_key in excluded_contracts:
            continue

        # Tots els pagaments del contracte dins aquesta reclamació han de ser pagats
        contract_claim_payments = ClaimRequestPayment.objects.filter(
            claim_request_id=claim_payment.claim_request_id,
            contract_id=claim_payment.contract_id,
        )
        if contract_claim_payments.filter(is_paid=False).exists():
            continue

        still_included = contract_claim_payments.filter(is_excluded=False)
        if not still_included.exists():
            excluded_contracts.add(contract_key)
            continue

        still_included.update(is_excluded=True)
        excluded_contracts.add(contract_key)

        LogClaimRequestContractChange.objects.create(
            object=claim_payment.claim_request,
            deleted_contract=claim_payment.contract,
            amount_paid=invoice.total_final,
            user=user,
        )

    claim_requests = ClaimRequest.objects.filter(payments__in=claim_payments).distinct()
    for claim_request in claim_requests:
        check_paid_claim_request(claim_request, paid_payment_token)


def check_paid_claim_requests_for_payments(payments):
    """
    Recalcula l'estat de les reclamacions lligades als pagaments indicats
    (finalitzada si tots els actius estan pagats o ja no en queda cap d'actiu).
    """
    if not payments:
        return
    paid_payment_token = ConfigProject.objects.get(token='payment_status_paid_token').value
    from claimrequest.models import ClaimRequest
    claim_requests = ClaimRequest.objects.filter(payments__payment__in=payments).distinct()
    for claim_request in claim_requests:
        check_paid_claim_request(claim_request, paid_payment_token)


def check_paid_claim_request(claim_request, paid_payment_token):
    """
    Actualitza l'estat de la reclamació després d'un cobrament o exclusió:
    - finalitzada si tots els pagaments estan exclosos
    - finalitzada si tots els no exclosos estan pagats
    Es pot cridar amb els signals desconnectats.
    """
    if not claim_request or not claim_request.status or not paid_payment_token:
        return
    from claimrequest.models import ClaimRequestStatus
    try:
        claim_request_status_finalized_token = ConfigProject.objects.get(token='claim_request_status_finalized_token').value
        claim_request_status_cancelled_token = ConfigProject.objects.get(token='claim_request_status_cancelled_token').value
        claim_request_status_finalized = ClaimRequestStatus.objects.get(token=claim_request_status_finalized_token)
    except Exception:
        logger.error("Error getting claim request status")
        return

    if claim_request.status.token == claim_request_status_finalized_token:
        return
    if claim_request.status.token == claim_request_status_cancelled_token:
        return

    try:
        active_payments = claim_request.payments.filter(is_excluded=False)
        # Tots exclosos, o tots els actius pagats → finalitzar
        if not active_payments.exists() or not active_payments.exclude(
            payment__status__token=paid_payment_token
        ).exists():
            claim_request.status = claim_request_status_finalized
            claim_request.save(update_fields=['status'])

    except Exception:
        logger.error("Error checking paid claim request")


def disconnect_payment_signals():
    from billing.signals import check_cancel_invoice, check_paid_invoice, create_payment_invoice, payment_status_changed, update_payment, update_contract_debt
    post_save.disconnect(check_paid_invoice, sender=Invoice)
    post_save.disconnect(create_payment_invoice, sender=Invoice)
    post_save.disconnect(check_cancel_invoice, sender=Invoice)
    post_save.disconnect(update_payment, sender=Payment)
    pre_save.disconnect(payment_status_changed, sender=Payment)
    pre_save.disconnect(update_contract_debt, sender=Payment)

def reconnect_payment_signals():
    from billing.signals import check_cancel_invoice, check_paid_invoice, create_payment_invoice, payment_status_changed, update_payment, update_contract_debt
    post_save.connect(update_payment, sender=Payment)
    pre_save.connect(update_contract_debt, sender=Payment)
    post_save.connect(check_paid_invoice, sender=Invoice)
    post_save.connect(create_payment_invoice, sender=Invoice)
    pre_save.connect(payment_status_changed, sender=Payment)
    post_save.connect(check_cancel_invoice, sender=Invoice)