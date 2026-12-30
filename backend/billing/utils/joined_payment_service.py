

from billing.utils.invoice_verification import document_verification_code
from coredata.utils.test_environment import masked_account, masked_bank, masked_swift
import base64
from io import BytesIO
import os
import re
from decouple import config
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from decimal import Decimal
from django.db.models import Count, Prefetch, Q, Sum
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.template.loader import render_to_string
from coredata.utils.pdf_utils import add_watermark_to_pdf, stamp_test_document
from xhtml2pdf import pisa
from billing.models import JoinedPayment, JoinedPaymentStatus, Payment, PaymentRemittance, PaymentStatus
from billing.serializers.payment_serializer import PaymentListSerializer
from billing.utils.barcode_service import generate_barcode, get_payments_company_bank
from billing.utils.invoice_service import check_paid_invoice_cut_supply_point, get_use_exploitation_token_for_payment
from billing.utils.payment_service import check_claim_payments_for_paid_invoice, check_paid_claim_requests_for_payments, disconnect_payment_signals, generate_payment_movement, log_payment_status, reconnect_payment_signals
from contract.models import Contract, PaymentType
from contract.serializers.contract_serializer import ContractMinimalListSerializer
from coredata.models import ConfigProject, Person
from coredata.serializers import PersonMinimalSerializer
from rest_framework.response import Response
from rest_framework import status

from documentmanager.utils.alfresco_service import upload_document
from documentmanager.utils.sign_certificate_service import sign_pdf
from logger.models import LogJoinedPaymentStatusChange
from service.models import Company, Exploitation
from service.serializers.company_serializer import CompanySerializer
from service.utils.exploitation_logo import exploitation_logo_source
from statistics.utils.report_service import delete_file_later

# Estats de pagament que no compten al deute del contracte. Ha de coincidir
# amb el WHERE de la vista vw_contract_debt (statistics/migrations/0039).
CONTRACT_DEBT_EXCLUDED_STATUS_TOKENS = ['0', '-4', '-6', '-7', '-99']


def get_pending_client_data(data):
    """Retorna el client, els pagaments liquidables i els totals pendents.

    ``data`` ha d'indicar exactament un identificador: ``contract`` o ``person``.
    """
    contract_id = data.get('contract', None)
    person_id = data.get('person', None)
    
    if contract_id and person_id:
        raise Exception("Only one of contract_id or person_id can be provided")
    if not contract_id and not person_id:
        raise Exception("Either contract_id or person_id must be provided")
    
    contract = Contract.objects.get(id=contract_id) if contract_id else None
    person = Person.objects.get(id=person_id) if person_id else None
    pending_payments = get_pending_payments(contract=contract, person=person)
    
    total_pending = pending_payments.aggregate(total=Sum('amount'))['total']
    total_pending_invoices = pending_payments.filter(invoice__isnull=False).aggregate(total=Sum('amount'))['total']
    total_pending_commitments = pending_payments.filter(commitment_deposit__isnull=False).aggregate(total=Sum('amount'))['total']
    
    
    return {
        'contract': ContractMinimalListSerializer(contract).data if contract else None,
        'person': PersonMinimalSerializer(person).data if person else None,
        'pending_payments': PaymentListSerializer(pending_payments, many=True).data,
        'total_pending': total_pending,
        'total_pending_invoices': total_pending_invoices,
        'total_pending_commitments': total_pending_commitments
    }


def get_active_joined_payment_status_tokens():
    """Retorna els tokens configurats d'agrupacions pagades, pendents o vençudes."""
    joined_payment_status_tokens_config = [
        "joined_payment_status_paid_token",
        "joined_payment_status_pending_token",
        "joined_payment_status_expired_token"
    ]
    return list(ConfigProject.objects.filter(token__in=joined_payment_status_tokens_config).values_list('value', flat=True))


def get_contract_payments(contract_id):
    """Retorna pagaments vinculats al contracte directament o pels seus documents."""
    return Payment.objects.filter(
        Q(contract__id=contract_id) | 
        Q(invoice__contract__id=contract_id) | 
        Q(commitment_deposit__contract__id=contract_id) | 
        Q(invoice__contract_request__contract__id=contract_id) |
        Q(invoice__contract_termination__contract__id=contract_id)
    )


def filter_settleable_payments(payments):
    """Deixa només els pagaments que es poden liquidar amb un pagament agrupat:
    estat pendent o similar, actius, d'import positiu, i que no siguin ja en un
    pagament agrupat actiu ni en una remesa pendent d'enviar."""
    payment_status_tokens_config = [
        "payment_status_returned_token",
        "payment_status_pending_token",
        "payment_status_sent_token",
        "payment_status_expired_token",
        "payment_status_endowment_token",
        "payment_status_irrecoverable_token"
    ]
    payment_status_tokens = ConfigProject.objects.filter(token__in=payment_status_tokens_config).values_list('value', flat=True)
    joined_payment_status_tokens = get_active_joined_payment_status_tokens()

    return payments.exclude(
        joined_payments__status__token__in=joined_payment_status_tokens
    ).filter(
        status__token__in=payment_status_tokens,
        amount__gt=0,
        is_active=True
    ).exclude(remittances__id__isnull=False, remittances__sent_at__isnull=True)


def get_pending_payments(contract=None, person=None):
    """Pagaments que es poden liquidar amb un pagament agrupat."""
    if contract:
        payments = get_contract_payments(contract.id)
    elif person:
        person_id = person.id
        person_name_variations = [
            f"{person.name} {person.surname if person.surname else ''}",
            f"{person.name}{person.surname if person.surname else ''}",
            f"{person.name}{person.surname}" if person.surname else person.name,
        ]
        payments = Payment.objects.filter(
            Q(person__id=person_id) | 
            Q(invoice__customer_token_final=person.token, invoice__customer_final__in=person_name_variations) |
            Q(commitment_deposit__customer_token_final=person.token, commitment_deposit__customer_final__in=person_name_variations)
        )
    else:
        raise Exception("Either contract or person must be provided")

    return filter_settleable_payments(payments).distinct().order_by('invoice__serie_final', 'commitment_deposit__token', '-due_date')


def filter_contracts_with_settleable_payments(queryset):
    """Contractes que tenen almenys un pagament que es pot liquidar (els mateixos
    criteris que get_pending_payments i els mateixos vincles que get_contract_payments)."""
    payments = filter_settleable_payments(Payment.objects.all())
    contract_paths = [
        'contract',
        'invoice__contract',
        'commitment_deposit__contract',
        'invoice__contract_request__contract',
        'invoice__contract_termination__contract',
    ]
    condition = Q()
    for path in contract_paths:
        condition |= Q(id__in=payments.filter(**{f'{path}__isnull': False}).values(path))
    return queryset.filter(condition)


def get_contract_payments_overview(contract_id):
    """
    Tots els pagaments del contracte (també els ja pagats), separats entre els
    que formen part d'un pagament agrupat actiu i els que estan sols. Cada
    pagament indica si és d'un pressupost.
    """
    from django.shortcuts import get_object_or_404
    contract = get_object_or_404(Contract, id=contract_id)
    joined_payment_status_tokens = get_active_joined_payment_status_tokens()
    budget_type_token = ConfigProject.objects.filter(token='invoice_type_budget_token').values_list('value', flat=True).first()

    payments = get_contract_payments(contract.id).select_related(
        'status', 'invoice__type', 'commitment_deposit'
    ).prefetch_related(
        Prefetch('joined_payments', queryset=JoinedPayment.objects.filter(status__token__in=joined_payment_status_tokens).select_related('status'), to_attr='active_joined_payments'),
    ).distinct().order_by('-due_date', '-id')

    grouped = {}
    alone = []
    for payment in payments:
        item = PaymentListSerializer(payment).data
        item['is_budget'] = bool(payment.invoice and payment.invoice.type and budget_type_token and payment.invoice.type.token == budget_type_token)
        joined_payment = payment.active_joined_payments[0] if payment.active_joined_payments else None
        if not joined_payment:
            alone.append(item)
            continue
        group = grouped.setdefault(joined_payment.id, {
            'joined_payment': {
                'id': joined_payment.id,
                'token': joined_payment.token,
                'status': joined_payment.status.name if joined_payment.status else None,
                'status_color': joined_payment.status.color if joined_payment.status else None,
                'due_date': joined_payment.due_date,
                'total_final': joined_payment.total_final,
            },
            'payments': [],
        })
        group['payments'].append(item)

    return {'grouped': list(grouped.values()), 'alone': alone}


def get_contract_unpaid_joined_payments(contract_id):
    """
    Pagaments agrupats actius encara per pagar (no pagats) que tenen algun
    pagament vinculat al contracte, siguin del deute o terminis de compromís,
    per poder-los liquidar des del detall del deute. El recompte és el de tots
    els membres de l'agrupat, no només els del contracte.
    """
    paid_status_token = ConfigProject.objects.filter(token='joined_payment_status_paid_token').values_list('value', flat=True).first()
    unpaid_status_tokens = [token for token in get_active_joined_payment_status_tokens() if token != paid_status_token]
    joined_payment_ids = set(JoinedPayment.objects.filter(
        status__token__in=unpaid_status_tokens,
        payments__in=get_contract_payments(contract_id),
    ).values_list('id', flat=True))
    joined_payments = JoinedPayment.objects.filter(id__in=joined_payment_ids).select_related(
        'status', 'payment_type'
    ).annotate(payments_total=Count('payments')).order_by('due_date', 'id')
    return [{
        'id': joined_payment.id,
        'token': joined_payment.token,
        'status': joined_payment.status.name if joined_payment.status else None,
        'status_color': joined_payment.status.color if joined_payment.status else None,
        'created_at': joined_payment.created_at,
        'due_date': joined_payment.due_date,
        'total_final': joined_payment.total_final,
        'payment_type': joined_payment.payment_type.name if joined_payment.payment_type else None,
        'payments_count': joined_payment.payments_total,
    } for joined_payment in joined_payments]


def get_contract_debt_payment_ids(contract):
    """(ids dels pagaments que compten al deute, ids dels que es poden liquidar) d'un contracte.

    El detall del deute i els informes de pagaments pendents en mostren la unió, de manera que
    surten els mateixos pagaments (també els terminis dels compromisos de pagament).
    """
    debt_payment_ids = set(Payment.objects.filter(
        invoice__contract_id=contract.id,
        status__isnull=False,
        amount__gt=0,
    ).exclude(status__token__in=CONTRACT_DEBT_EXCLUDED_STATUS_TOKENS).values_list('id', flat=True))
    settleable_payment_ids = set(get_pending_payments(contract=contract).values_list('id', flat=True))
    return debt_payment_ids, settleable_payment_ids


def get_contract_debt_detail(contract_id):
    """
    Pagaments que formen el deute del contracte (els mateixos que suma
    vw_contract_debt) més els que es poden liquidar encara que no hi comptin
    (p. ex. terminis de compromisos de pagament). Per a cada pagament s'indica
    si compta al deute, si es pot liquidar i, si no, el motiu: que ja és en una
    remesa pendent d'enviar o en un pagament agrupat actiu.
    """
    from django.shortcuts import get_object_or_404
    contract = get_object_or_404(Contract, id=contract_id)
    
    debt_payment_ids, settleable_payment_ids = get_contract_debt_payment_ids(contract)
    
    joined_payment_status_tokens = get_active_joined_payment_status_tokens()
    payments = Payment.objects.filter(
        id__in=debt_payment_ids | settleable_payment_ids
    ).select_related('status', 'invoice', 'commitment_deposit', 'reject').prefetch_related(
        Prefetch('remittances', queryset=PaymentRemittance.objects.order_by('-created_at'), to_attr='ordered_remittances'),
        Prefetch('joined_payments', queryset=JoinedPayment.objects.filter(status__token__in=joined_payment_status_tokens).select_related('status', 'payment_type'), to_attr='active_joined_payments'),
    ).order_by('-due_date', 'invoice__serie_final', 'commitment_deposit__token')
    
    payments_data = []
    total_debt = Decimal('0')
    total_settleable = Decimal('0')
    total_in_pending_remittance = Decimal('0')
    total_in_joined_payment = Decimal('0')
    for payment in payments:
        item = PaymentListSerializer(payment).data
        remittance = payment.ordered_remittances[0] if payment.ordered_remittances else None
        joined_payment = payment.active_joined_payments[0] if payment.active_joined_payments else None
        
        item['in_debt'] = payment.id in debt_payment_ids
        item['is_settleable'] = payment.id in settleable_payment_ids
        item['remittance'] = {
            'id': remittance.id,
            'token': remittance.token,
            'desired_send_at': remittance.desired_send_at,
            'sent_at': remittance.sent_at,
            'is_pending_send': remittance.sent_at is None,
        } if remittance else None
        item['joined_payment'] = {
            'id': joined_payment.id,
            'token': joined_payment.token,
            'status': joined_payment.status.name if joined_payment.status else None,
        } if joined_payment else None
        payments_data.append(item)
        
        if item['in_debt']:
            total_debt += payment.amount
        if item['is_settleable']:
            total_settleable += payment.amount
        if remittance and remittance.sent_at is None:
            total_in_pending_remittance += payment.amount
        if joined_payment:
            total_in_joined_payment += payment.amount
    
    return {
        'contract': ContractMinimalListSerializer(contract).data,
        'payments': payments_data,
        'total_debt': total_debt,
        'total_settleable': total_settleable,
        'total_in_pending_remittance': total_in_pending_remittance,
        'total_in_joined_payment': total_in_joined_payment,
        'joined_payments': get_contract_unpaid_joined_payments(contract.id),
    }

def register_joined_payment_log(joined_payment, previous_status, current_status, observation, user):
    LogJoinedPaymentStatusChange.objects.create(
        object=joined_payment,
        previous_status=previous_status,
        current_status=current_status,
        observation=observation,
        user=user
    )


def close_joined_payment_if_all_paid(joined_payment, user=None, observation=None):
    """Marca com a pagat un pagament agrupat quan tots els seus rebuts actius ja són pagats.

    Serveix per als cobraments fets per una altra via (oficina virtual, TPV, cobrament
    manual de cada rebut), que no passen per l'agrupat. No genera moviments ni toca els
    rebuts ni les factures: ja estan pagats. Si l'agrupat és pagat, anul·lat o inactiu,
    o li falta algun rebut per pagar, no fa res. Retorna True si l'ha marcat com a pagat.
    """
    paid_token = ConfigProject.objects.filter(token="joined_payment_status_paid_token").values_list("value", flat=True).first()
    cancelled_token = ConfigProject.objects.filter(token="joined_payment_status_cancelled_token").values_list("value", flat=True).first()
    payment_paid_token = ConfigProject.objects.filter(token="payment_status_paid_token").values_list("value", flat=True).first()
    if not paid_token or not payment_paid_token:
        return False
    paid_status = JoinedPaymentStatus.objects.filter(token=paid_token).first()
    if not paid_status:
        return False

    joined_payment = JoinedPayment.objects.select_for_update().get(pk=joined_payment.pk)
    if not joined_payment.is_active:
        return False
    current_token = joined_payment.status.token if joined_payment.status else None
    if current_token in (paid_token, cancelled_token):
        return False

    payments = list(joined_payment.payments.filter(is_active=True).select_related("status"))
    if not payments or any(
        not payment.status or payment.status.token != payment_paid_token for payment in payments
    ):
        return False

    payment_dates = [payment.payment_date for payment in payments if payment.payment_date]
    joined_payment.payment_date = max(payment_dates) if payment_dates else timezone.now().date()
    payment_type_tokens = {payment.payment_type_token for payment in payments}
    if len(payment_type_tokens) == 1:
        payment_type = PaymentType.objects.filter(token=payment_type_tokens.pop()).first()
        if payment_type:
            joined_payment.payment_type = payment_type
            joined_payment.payment_type_name = payment_type.name
            joined_payment.payment_type_token = payment_type.token

    previous_status = joined_payment.status
    joined_payment.status = paid_status
    joined_payment.save()
    register_joined_payment_log(
        joined_payment,
        previous_status,
        paid_status,
        observation or "Tots els rebuts s'han pagat per una altra via",
        user,
    )
    return True


def close_joined_payments_of_payments(payments, user=None, observation=None):
    """Tanca els pagaments agrupats pendents que tenen algun d'aquests rebuts i ja són tots pagats."""
    payment_ids = [payment.id for payment in payments]
    if not payment_ids:
        return 0
    joined_payments = JoinedPayment.objects.filter(payments__id__in=payment_ids, is_active=True).distinct()
    return sum(
        1 for joined_payment in joined_payments
        if close_joined_payment_if_all_paid(joined_payment, user, observation)
    )


def generate_joined_payment_id(used_token, count = 1, exploitation_token='0'):
    if get_use_exploitation_token_for_payment().lower() == 'true' and exploitation_token:
        try:
            if int(exploitation_token) > 0 and int(exploitation_token) < 10:
                used_token = exploitation_token + used_token[1:]
            else:
                used_token = used_token
        except Exception:
            used_token = used_token
            
    from django.db import transaction
    from django.db.models import Max
    from billing.models import JoinedPaymentNumber

    # El número surt d'un comptador que només avança (mai del màxim dels agrupats que
    # existeixen): si s'esborra un agrupat, el seu número no es torna a assignar.
    with transaction.atomic():
        counter, _created = JoinedPaymentNumber.objects.select_for_update().get_or_create(prefix=used_token)
        if _created:
            max_token = JoinedPayment.objects.filter(
                token__startswith=used_token
            ).aggregate(max_token=Max('token'))['max_token']
            try:
                counter.last_number = int(max_token[len(used_token):]) if max_token else 0
            except (ValueError, IndexError):
                counter.last_number = 0

        next_num = counter.last_number + count
        max_attempts = 100
        attempts = 0
        new_token = used_token + str(next_num).zfill(9)
        while JoinedPayment.objects.filter(token=new_token).exists() and attempts < max_attempts:
            next_num += 1
            new_token = used_token + str(next_num).zfill(9)
            attempts += 1

        if attempts >= max_attempts:
            raise Exception(f"Unable to generate unique payment ID after {max_attempts} attempts")

        counter.last_number = next_num
        counter.save(update_fields=['last_number', 'updated_at'])

    return new_token

def mark_payments_as_paid(joined_payment, user, payment_origin = None):
    
    payments = joined_payment.payments.all()
    payment_paid_status = PaymentStatus.objects.get(token=ConfigProject.objects.get(token="payment_status_paid_token").value)
    
    for payment in payments:
        og_status = payment.status
        # Repetir sense data un cobrament ja pagat no esborra la data desada ni crea cap moviment
        undated_repeat = og_status == payment_paid_status and not joined_payment.payment_date
        payment.status = payment_paid_status
        payment.payment_type = joined_payment.payment_type.name
        payment.payment_type_token = joined_payment.payment_type.token
        if not undated_repeat:
            payment.payment_date = joined_payment.payment_date
            payment.paid_at = joined_payment.payment_date
        payment.payment_origin_choice = payment_origin
        payment.save()
        
        if not undated_repeat and (
                payment.movements.count() == 0
                or payment.movements.order_by('-movement_date').first().movement_date != payment.payment_date):
            new_status = payment.status
            payment.status = og_status
            # log_payment_status(payment, new_status, user, payment.payment_date, payment.payment_type_token)
            generate_payment_movement(
                payment, new_status, 
                payment.payment_date, payment.payment_type_token, 
                payment.payment_bank, user,
                None, 
                None
            )
        
        if payment.invoice:
            disconnect_payment_signals()
            try:
                payment.invoice.payment_type_final = joined_payment.payment_type.name
                payment.invoice.payment_type_token_final = joined_payment.payment_type.token
                payment.invoice.save()
                payment.invoice.refresh_from_db()
                check_claim_payments_for_paid_invoice(payment.invoice, user)
                check_paid_invoice_cut_supply_point(payment.invoice, user)
            finally:
                reconnect_payment_signals()

    # Assegura finalitzar reclamacions també si algun flux ha deixat
    # els signals desconnectats o la factura encara no consta com a pagada.
    check_paid_claim_requests_for_payments(payments)

class _TemplatePayments(list):
    """Llista de pagaments que les plantilles poden recórrer amb `payments.all`."""
    def all(self):
        """Retorna la mateixa llista per als accessos ``payments.all`` de les plantilles."""
        return self


def _payments_for_template(payments):
    """Prepara els pagaments per a les plantilles amb el contracte de la factura.

    Si el pagament no té contracte, s'assigna el de la factura només en memòria.
    La llista retornada admet l'accés ``payments.all`` sense consultar de nou.
    """
    result = _TemplatePayments(payments.select_related('contract', 'invoice__contract', 'commitment_deposit'))
    for payment in result:
        if payment.contract is None and payment.invoice and payment.invoice.contract:
            payment.contract = payment.invoice.contract
    return result


def generate_report_joined_payment_pdf(joined_payment, user, request = None):
    """Genera i signa el PDF d'un pagament agrupat o d'una previsualització.

    Sense ``joined_payment``, fa servir les dades del formulari de ``request``.
    Retorna una resposta JSON amb l'URL del fitxer temporal.
    """
    try:
        contract = joined_payment.contract if joined_payment else Contract.objects.filter(id=request.data.get('contract_id', None)).first()
        payments = joined_payment.payments.all().order_by('amount') if joined_payment else Payment.objects.filter(id__in=request.data.get('payments_data', [])).order_by('amount')
        payment_type = joined_payment.payment_type if joined_payment else PaymentType.objects.get(id=request.data.get('payment_method_id', None))
        
        if contract:
            exploitation = contract.supply_point_default.connection.exploitation
        else:
            payment_exploitations = payments.filter(invoice__isnull=False).values_list('invoice__exploitation', flat=True)
            if payment_exploitations.count() > 0:
                exploitation = Exploitation.objects.get(id=payment_exploitations[0])
            else:
                payment_exploitations = payments.filter(commitment_deposit__isnull=False).values_list('commitment_deposit__invoices__exploitation', flat=True)
                if payment_exploitations.count() > 0:
                    exploitation = Exploitation.objects.get(id=payment_exploitations[0])
                else:
                    exploitation = None.objects.get(id=payment_exploitations[0])
        
        total = joined_payment.total_final if joined_payment else payments.aggregate(total=Sum('amount'))['total']
        title = f"00000000000"
        
        barcode = None
        barcode_base64 = None
        
        company = exploitation.company if exploitation else Company.objects.get(vat=ConfigProject.objects.get(token="main_company_token").value)
        
        company_bank = get_payments_company_bank(payments, company)
        ident = joined_payment.due_date.strftime("%d%m%y") if joined_payment else "000000"
        barcode_data = {
            'reference': joined_payment.token if joined_payment else "00000000000",
            'total_final': total if joined_payment else 0,
            'company': company,
            'company_bank': company_bank,
            'ident': ident,
        }
        barcode = generate_barcode(barcode_data)
        if barcode:
            barcode_base64 = base64.b64encode(barcode.getvalue()).decode('utf-8')
        
        from billing.utils.barcode_service import get_barcode_values
        barcode_values = get_barcode_values(barcode_data)
        
        file_template = 'grouped_payment_template.html'

        main_color = "#074df0"
        secondary_color = "#ffffff"
        try:
            main_color = ConfigProject.objects.get(token='invoice_main_color').value
            secondary_color = ConfigProject.objects.get(token='invoice_secondary_color').value
        except:
            pass
        
        
        company_data = CompanySerializer(company, context={'request': request}).data
        
        logo = None
        if exploitation and exploitation.company.logo:
            try:
                logo = exploitation.company.logo.path
                if not os.path.exists(logo):
                    logo = None
            except:
                logo = None
        
        if not logo:
            logo = company_data['logo']
            if logo and not logo.startswith('http') and request:
                logo = request.build_absolute_uri(logo)
            elif logo and not logo.startswith('http'):
                domain = settings.DOMAIN_MEDIA or ""
                logo = f"{domain}{logo}"
        
        if logo:
            logo = logo.replace('https', 'http')
        
        domain_media = settings.DOMAIN_MEDIA if hasattr(settings, 'DOMAIN_MEDIA') else ''
        exploitation_image = exploitation_logo_source(exploitation)
        
        clean_sender = str(int(re.sub(r'[^0-9]', '', company_data['vat'] or ''))).zfill(8)
        
        payment_type_token = payment_type.token
        
        company_iban = masked_account(company_bank.iban) if company_bank else None
        company_swift = masked_swift(company_bank.swift) if company_bank else None
        
        # Les plantilles (també les personalitzades de cada client) amaguen el
        # venciment, l'IBAN i el SWIFT si no hi ha `object`. A la previsualització
        # se'ls passa un pagament agrupat sense desar amb les dades del formulari;
        # la referència i el codi de barres continuen sent provisionals.
        template_object = joined_payment if joined_payment else JoinedPayment(
            token="00000000000",
            due_date=parse_date(str(request.data.get('due_date') or '')),
            payment_type=payment_type,
            total_final=total,
        )
        

        context = {
            'object': template_object,
            'payments': _payments_for_template(payments),
            'company': company_data,
            'contract': contract,
            'barcode': barcode_base64,
            'title': title,
            'barcode_values': barcode_values,
            'payment_amount': total,
            'main_color': main_color,
            'secondary_color': secondary_color,
            'logo': logo,
            'exploitation_image': exploitation_image,
            'sender': clean_sender,
            'reference': joined_payment.token if joined_payment else "00000000000",
            'ident': ident,
            'payment_type_token': payment_type_token,
            'company_iban': company_iban,
            'company_swift': company_swift,
            'verification_code': document_verification_code('payment', joined_payment.token, total) if joined_payment else None,
        }
        
        html_rendered = render_to_string(file_template, context)
            
        pdf_buffer = BytesIO()

        pisa_status = pisa.CreatePDF(html_rendered, dest=pdf_buffer)
        if pisa_status.err:
            raise Exception("PDF generation failed")
        
        if not joined_payment:
            watermark_path = os.path.join("config", "assets", "watermark.png")  # Path to watermark
            try:
                pdf_buffer = add_watermark_to_pdf(pdf_buffer, watermark_path)
            except Exception as e:
                error_msg = f"Error en afegir watermark o guardar PDF temporal: {str(e)}"
                print(error_msg)
                raise Exception(error_msg)
        
        #SIGNATURE
        pdf_buffer = stamp_test_document(pdf_buffer)
        signed_pdf_buffer = sign_pdf(
            pdf_buffer, 
            company, 
            title, 
            'FACTURA'
            )

        pdf_filename = f"{contract.token.replace('/', '') if contract else joined_payment.person.token.replace('/', '') if joined_payment else '00000000000'}_{joined_payment.token if joined_payment else 'XXX'}.pdf"
        
        signed_pdf_buffer.seek(0)
    
        temp_rel_path = f"tmp/payment_docs/{pdf_filename}"
        saved_path = default_storage.save(temp_rel_path, ContentFile(signed_pdf_buffer.getvalue()))
        file_url = request.build_absolute_uri(default_storage.url(saved_path))

        delete_file_later(saved_path, delay_seconds=20)
        
        return JsonResponse({"file_url": file_url}, status=status.HTTP_200_OK)
    except Exception as e:
        raise Exception(f"Error generating report: {str(e)}")