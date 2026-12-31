from django.utils.translation import gettext
import datetime
import calendar
from rest_framework.decorators import action
from rest_framework import viewsets, status
from django.core.files.storage import default_storage
from rest_framework.permissions import IsAuthenticated, DjangoModelPermissions
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.response import Response
from django.core.files.base import ContentFile
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.contrib.auth.models import Group
import zipfile
import time
import io
from billing.utils.payment_service import log_invoice_status
from billing.utils.invoice_service import generate_payment_id
from billing.utils.barcode_service import refresh_late_payment_due_date, refresh_late_payment_amount
from django.utils.translation import gettext as _
from auth.permissions import PermissionManager
from billing.filter.invoice_filter import InvoiceFilter
from billing.models import Invoice, InvoiceLog, InvoiceStatus, InvoiceSuppressionReason, Payment, PaymentStatus, PaymentType, RejectMotive, PaymentMovement
from billing.serializers.invoice_serializer import InvoiceFullSerializer, InvoiceLogSerializer, InvoiceMinimalSerializer
from billing.utils.payment_service import muted_payment_signals, log_payment_status, generate_payment_movement, save_negative_invoice_to_piggy_bank
from billing.utils.invoice_service import apply_invoice_payment_method, get_electronic_invoices_data, return_invoice, log_invoice_data_change, change_status_logger
from billing.utils.sepa_accumulated_returns_service import add_return_candidate, apply_accumulated_returns
from billing.utils.invoice_list_queryset import invoice_list_queryset
from billing.utils.invoice_period import period_year_counts
from billing.utils.invoice_suppression_service import suppress_invoice
from claimrequest.utils.claim_invoice_exclusion_service import invoice_open_claims
from billing.serializers.unpaid_block_serializer import UnpaidBlockSerializer
from billing.utils.invoice_unpaid_block_service import block_invoices, invoices_open_claims, unblock_invoices
from communication.permissions import CommunicationProcessChangePermission
from communication.utils.communication_process_service import add_reading_to_communication_process, filter_readings_by_active_process
from coredata.models import ConfigProject, PersonAddress, PersonPiggyBankMovement
from contract.models import PiggyBankMovement, Contract
from service.models import CompanyBank
from coredata.utils.name_utils import generate_token
from coredata.utils.address_utils import get_address_city_name, get_address_postal_city, get_address_province_name
from billing.views.epayment_document_generate_view import generate_xml
from statistics.utils.report_service import delete_file_later
from django.db import transaction
import logging
from billing.permissions import InvoiceModelPermission

logger = logging.getLogger(__name__)

class InvoiceViewSet(viewsets.ModelViewSet):
  """
  API endpoint that allows reading batches to be viewed or edited.
  """
  queryset = Invoice.objects.all().filter(is_active=True).order_by('-issue_date', '-created_at','status__position')
  permission_classes = [IsAuthenticated, InvoiceModelPermission]
  filter_backends = [DjangoFilterBackend, OrderingFilter, SearchFilter]
  filterset_class = InvoiceFilter
  search_fields = ['token','title_final', 'number', 'contract__token', 'contract_request__token', 'customer_final', 'customer_token_final', 'serie_final', 'payment_bank_final' ]
  ordering_fields = ['token','name','origin','customer_final','total_final','status', 'customer_token_final', 'left_to_pay', "issue_date", "due_date", "payment_type", "serie_final"]
  
  def get_queryset(self):
    if self.action == 'list':
      queryset = invoice_list_queryset()
    else:
      queryset = super().get_queryset()
    if self.action in ('list', 'period_years') and 'is_excluded' not in self.request.query_params:
        return queryset.filter(is_excluded=False)
    return queryset

  @action(detail=False, methods=['get'], url_path='period-years')
  def period_years(self, request):
    """Anys del període facturat amb factures, amb els mateixos filtres que la llista."""
    queryset = self.filter_queryset(self.get_queryset())
    return Response(period_year_counts(queryset))
  
  def get_serializer_class(self):
    
    if self.request.method in ['GET']:
        if self.action == 'list':  
            return InvoiceMinimalSerializer
        elif self.action == 'retrieve':
            return InvoiceFullSerializer
    return InvoiceFullSerializer
  
  def get_serializer_context(self):
    context = super().get_serializer_context()
    context['request'] = self.request
    # Columna «Estat de pagament» de les llistes de factures
    context['with_payment_summary'] = self.action == 'list'
    return context
   
  def perform_update(self, serializer):
    # Atòmic: els signals post_save de la factura (p. ex. cancel·lació) poden fallar amb un 400
    # si falta un estat configurat; així la factura no es queda mig desada.
    with transaction.atomic():
      serializer.save()

  @action(detail=True, methods=['put'], url_path='return')
  def return_invoice(self, request, pk=None):
    invoice = self.get_object()
    user = request.user if request else None
    reason_id = request.data.get('reason_id')
    payment_type_id = request.data.get('payment_type_id')
    return_paid_total = request.data.get('return_paid_total', False)
    return_paid_total_balance = request.data.get('return_paid_total_balance', False)
    return_paid_total_balance_type = request.data.get('return_paid_total_balance_type', False)
    return_paid_total_balance_type_iban = request.data.get('return_paid_total_balance_type_iban', False)
    exclude_from_claims = request.data.get('exclude_from_claims') is True
    
    reason = InvoiceSuppressionReason.objects.get(id=reason_id)
    suppress_invoice(
        invoice, user, reason=reason, payment_type_id=payment_type_id,
        return_paid_total=return_paid_total,
        return_paid_total_balance=return_paid_total_balance,
        return_paid_total_balance_type=return_paid_total_balance_type,
        return_paid_total_balance_type_iban=return_paid_total_balance_type_iban,
        exclude_from_claims=exclude_from_claims,
    )
    
    return Response({'message': 'Invoice returned successfully'}, status=status.HTTP_200_OK)

  @action(detail=False, methods=['get'], url_path='return-status')
  def return_status(self, request):
    """
    Estat d'abonament d'una factura a refer (per token). El front el consulta abans de generar la
    factura nova: si l'original no és abonada ni anul·lada, ofereix abonar-la.
    """
    token = request.query_params.get('token')
    if not token:
      return Response({'error': 'token is required'}, status=status.HTTP_400_BAD_REQUEST)
    # El token no és únic: pressupost i factura el comparteixen, i ens interessa la factura
    invoice_type_token = ConfigProject.objects.filter(token='invoice_type_invoice_token').values_list('value', flat=True).first()
    candidates = Invoice.objects.filter(token=token, is_active=True).select_related('status')
    invoice = candidates.filter(type__token=invoice_type_token).order_by('-id').first() or candidates.order_by('-id').first()
    if not invoice:
      return Response({'error': 'Invoice not found'}, status=status.HTTP_404_NOT_FOUND)

    returned_status_tokens = set(ConfigProject.objects.filter(
      token__in=['invoice_status_cancelled_token', 'invoice_status_dropped_token', 'invoice_status_payoff_token']
    ).values_list('value', flat=True))
    status_token = invoice.status.token if invoice.status else None
    is_returned = bool(invoice.is_suppressed or invoice.return_token or status_token in returned_status_tokens)
    paid_status_token = ConfigProject.objects.filter(token='invoice_status_paid_token').values_list('value', flat=True).first()
    payment_paid_token = ConfigProject.objects.filter(token='payment_status_paid_token').values_list('value', flat=True).first()
    has_paid_payments = bool(payment_paid_token and invoice.payments.filter(status__token=payment_paid_token).exists())
    return Response({
      'id': invoice.id,
      'token': invoice.token,
      'serie_final': invoice.serie_final,
      'status_token': status_token,
      'is_returned': is_returned,
      'is_paid': bool(paid_status_token and status_token == paid_status_token) or has_paid_payments,
      'has_paid_payments': has_paid_payments,
      'customer_token_final': invoice.customer_token_final,
    })

  @action(detail=True, methods=['get'], url_path='open-claims')
  def open_claims(self, request, pk=None):
    """Gestions d'impagats obertes on és la factura, per avisar abans d'anul·lar-la o abonar-la."""
    return Response({'results': invoice_open_claims(self.get_object())})
   
  @action(detail=False, methods=['put'], url_path='unpaid-block')
  def unpaid_block(self, request):
    """
    Bloqueja (`blocked=true`) o desbloqueja factures per a la gestió d'impagats, d'una
    en una o en bloc. Si alguna és dins d'una gestió oberta respon 409 amb les gestions,
    i només bloqueja (i les en treu) si es torna a demanar amb `exclude_from_claims`.
    """
    serializer = UnpaidBlockSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    invoices = list(Invoice.objects.filter(is_active=True, id__in=data['invoice_ids']))
    if not data['blocked']:
      return Response({'updated': unblock_invoices(invoices)})

    if not data['exclude_from_claims']:
      claims = invoices_open_claims(invoices)
      if claims:
        return Response({'claims': claims}, status=status.HTTP_409_CONFLICT)

    return Response({'updated': block_invoices(invoices, request.user, data['reason'])})

  @action(detail=True, methods=['put'], url_path='change-payment-method')
  def change_payment_method_invoice(self, request, pk=None):
    invoice = self.get_object()
    user = request.user if request else None
    payment_type_final = request.data.get('payment_type_final', None)
    payment_bank_final = request.data.get('payment_bank_final', None)
    payment_swift_final = request.data.get('payment_swift_final', None)

    payment_type =PaymentType.objects.get(id=payment_type_final)
    invoice_status_paid_token = ConfigProject.objects.get(token='invoice_status_paid_token').value

    # Canviar el mètode d'un cobrament ja fet no genera cap moviment, i la comptabilitat continuaria
    # dient el mètode original: primer s'ha de fer el retorn i tornar-la a pagar pel mètode nou
    if invoice.status and invoice.status.token == invoice_status_paid_token:
      return Response(
        {'error': "No es pot canviar el mètode de pagament d'una factura pagada: primer cal fer-ne el retorn i tornar-la a pagar."},
        status=status.HTTP_400_BAD_REQUEST)

    # A les transferències, el compte on s'ha de pagar és un dels de l'empresa emissora: mai un IBAN
    # arribat a la petició. Si l'empresa té comptes actius amb IBAN, n'és obligatori un.
    company_bank = None
    payment_company_bank = request.data.get('payment_company_bank', None)
    if payment_type.token == 'BANK_TRANSFER':
      payment_bank_final = None
      payment_swift_final = None
      active_banks = CompanyBank.objects.filter(
        company_id=invoice.company_id, is_active=True, iban__isnull=False).exclude(iban='') if invoice.company_id else CompanyBank.objects.none()
      if payment_company_bank or active_banks.exists():
        company_bank = active_banks.filter(id=payment_company_bank).first() if payment_company_bank else None
        if not company_bank:
          return Response(
            {'error': "Cal triar un compte actiu de l'empresa de la factura."},
            status=status.HTTP_400_BAD_REQUEST)
        payment_bank_final = company_bank.iban
        payment_swift_final = company_bank.swift

    # Sense comptes a l'empresa, a les transferències no es pot quedar el compte d'empresa que tenia abans
    extra = {'company_bank': company_bank} if payment_type.token == 'BANK_TRANSFER' else {}
    with muted_payment_signals():
      apply_invoice_payment_method(user, invoice, payment_type, payment_bank_final, payment_swift_final, **extra)
    return Response({'message': 'Invoice updated successfully'}, status=status.HTTP_200_OK)
   
  @action(detail=True, methods=['put'], url_path='change-dates')
  def change_date_invoice(self, request, pk=None):
    invoice = self.get_object()
    user = request.user if request else None
    due_date = request.data.get('due_date', None)
    send_date = request.data.get('send_date', None)
    
    with muted_payment_signals():
    
      remittance_date = invoice.contract.remittance_date if invoice.contract else invoice.contract_request.remittance_date if invoice.contract_request else None
      send_date_parsed = self._parse_date(send_date)
      due_date_parsed = self._parse_date(due_date)
    
      if remittance_date:
          last_day_of_month = calendar.monthrange(due_date_parsed.year, due_date_parsed.month)[1]
          last_day_of_month_send = calendar.monthrange(send_date_parsed.year, send_date_parsed.month)[1]
          remittance_day = min(remittance_date, last_day_of_month)
          remittance_day_send = min(remittance_date, last_day_of_month_send)
          if remittance_day > due_date_parsed.day:
              due_date = datetime.date(due_date_parsed.year, due_date_parsed.month, remittance_day)
          if send_date_parsed and send_date_parsed.day < remittance_day_send:
              send_date = datetime.date(send_date_parsed.year, send_date_parsed.month, remittance_day_send)
    
      if invoice.due_date != due_date:
          InvoiceLog.objects.create(
              invoice=invoice,
              user=user,
              operation_token="change_due_date",
              field_name="due_date",
              old_value=invoice.due_date,
              new_value=due_date,
          )
      if invoice.send_at != send_date:
          InvoiceLog.objects.create(
              invoice=invoice,
              user=user,
              operation_token="change_send_date",
              field_name="send_date",
              old_value=invoice.send_at,
              new_value=send_date,
          )
    
      invoice.due_date = due_date
      invoice.send_at = send_date
      invoice.save()
      # El termini tardà (recàrrec) segueix el nou venciment, amb el percentatge i l'import ja fixats
      invoice.refresh_from_db(fields=['due_date'])
      refresh_late_payment_due_date(invoice)
      invoice.save(update_fields=['late_payment_due_date'])
      payments = invoice.payments.all()
      payments.update(
          due_date=due_date,
      )

    return Response({'message': 'Invoice updated successfully'}, status=status.HTTP_200_OK)
  
  @action(detail=True, methods=['put'], url_path='change-address')
  def change_address_invoice(self, request, pk=None):
    invoice = self.get_object()
    user = request.user if request else None
    address_final = request.data.get('address_final', None)
    accounting_office_final = request.data.get('accounting_office_final', None)
    managing_body_final = request.data.get('managing_body_final', None)
    processing_unit_final = request.data.get('processing_unit_final', None)
    
    try:
        address = PersonAddress.objects.get(id=address_final)
    except Exception as e:
        address = None
    
    if accounting_office_final:
        invoice.accounting_office_final = accounting_office_final
    if managing_body_final:
        invoice.managing_body_final = managing_body_final
    if processing_unit_final:
        invoice.processing_unit_final = processing_unit_final
    
    if address:
        
        log_invoice_data_change(user, invoice, str(address.address), None)
        invoice.address_final = str(address.address)
        invoice.location_final = ', '.join(filter(None, [get_address_postal_city(address.address), get_address_province_name(address.address)]))
        if address.address.country:
            invoice.location_final = f"{invoice.location_final} - {address.address.country.iso_code}"
        invoice.postal_code_final = address.address.postal_code if address.address.postal_code else None
        invoice.city_final = get_address_city_name(address.address)
        invoice.province_final = get_address_province_name(address.address)
        invoice.country_final = address.address.country.iso_code if address.address.country else None
    
    with muted_payment_signals():

      invoice.save()
    
      payments = invoice.payments.all()
      payments.update(
          address_final=invoice.address_final, 
          location_final=invoice.location_final, 
          )
    return Response({'message': 'Invoice updated successfully'}, status=status.HTTP_200_OK)
  
  @action(detail=True, methods=['put'], url_path='pass-to-pending')
  @transaction.atomic
  def pass_to_pending(self, request, pk=None):
        today = timezone.now().date()
        return_date = self._parse_date(request.data.get('return_date'))
        invoice = self.get_object()
        returned = request.data.get('return_reason', None)
        return_all = self._parse_bool(request.data.get('return_all'), False)
        return_sepa_to_piggy = self._parse_bool(request.data.get('return_sepa_to_piggy'), False)
        has_return = bool(returned and returned != '' and returned != 'null')
        
        balance_token = "BALANCE"
        sepa_type = PaymentType.objects.get(token="DIRECT_DEBIT")
        bank_type = PaymentType.objects.get(token="BANK_PAYMENT")
        rejc_reason = None
        if has_return:
            try:
                rejc_reason = RejectMotive.objects.get(id=returned)
            except Exception as e:
                print(e)
        invoice.reject = rejc_reason
        user = request.user if request else None
        accumulated_candidates = {}
        # Devolució manual: mateix criteri que SEPA (pagament Retornat; factura Confirmada/Vençuda).
        if has_return:
            with muted_payment_signals():
                invoice_confirmed_token = ConfigProject.objects.get(token='invoice_status_confirmed_token').value
                invoice_expired_token = ConfigProject.objects.get(token='invoice_status_expired_token').value
                payment_paid_token = ConfigProject.objects.get(token='payment_status_paid_token').value
                payment_return_token = ConfigProject.objects.get(token='payment_status_returned_token').value
                payment_return = PaymentStatus.objects.get(token=payment_return_token)
                invoice_confirmed = InvoiceStatus.objects.get(token=invoice_confirmed_token)
                invoice_expired = InvoiceStatus.objects.get(token=invoice_expired_token)
                invoice_new_status = invoice_confirmed if invoice.due_date > today else invoice_expired
                log_invoice_status(invoice, invoice_new_status, user)
                payments = invoice.payments.all()
                for payment in payments:
                    is_balance = payment.payment_type_token == balance_token
                    if is_balance and not return_all:
                        continue
                    if payment.status.token != payment_paid_token:
                        continue
                    payment_invoice = payment.invoice
                    refund_to_piggy = is_balance or return_sepa_to_piggy
                    if refund_to_piggy:
                        self._refund_payment_to_piggy(payment, payment_invoice, return_date)
                    payment.reject = rejc_reason
                    payment.reject_date = return_date
                    log_payment_status(payment, payment_return, user)
                    movement = generate_payment_movement(
                        payment, payment_return, return_date,
                        payment.payment_type_token, payment.payment_bank, user,
                        rejc_reason,
                        payment.remittances.filter(sent_at__isnull=False).order_by('-sent_at').first())
                    if movement and movement.payment_type and movement.payment_type.token == sepa_type.token:
                        try:
                            add_return_candidate(accumulated_candidates, payment, payment.payment_bank, rejc_reason)
                        except Exception:
                            logger.exception("Error en recollir un retorn per als retorns acumulats")
                    if is_balance:
                        payment.payment_type = invoice.payment_type_final
                        payment.payment_bank = invoice.payment_bank_final
                        payment.payment_swift = invoice.payment_swift_final
                        payment.payment_type_token = invoice.payment_type_token_final
                    payment.status = payment_return
                    payment.save()
                if return_all:
                    invoice.left_to_pay = invoice.total_final
                else:
                    total_still_paid = sum(
                        float(payment.amount or 0)
                        for payment in invoice.payments.filter(status__token=payment_paid_token)
                    )
                    invoice.left_to_pay = float(invoice.total_final or 0) - total_still_paid
                invoice.status = invoice_new_status
                refresh_late_payment_amount(invoice)
                invoice.save()
        elif invoice.due_date < today:
            invoice_expired_token = ConfigProject.objects.get(token='invoice_status_expired_token').value
            payment_expired_token = ConfigProject.objects.get(token='payment_status_expired_token').value
            invoice_expired = InvoiceStatus.objects.get(token=invoice_expired_token)
            payment_expired = PaymentStatus.objects.get(token=payment_expired_token)
            
            payments = invoice.payments.all()
            for payment in payments:
                # if payment.amount == og_left_to_pay or return_all:
                payment.status = payment_expired
                contract = payment.contract
                invoice = payment.invoice
                if payment.payment_type_token == balance_token:
                    if contract and contract.piggy_bank:
                        PiggyBankMovement.objects.create(
                            token=generate_token(PiggyBankMovement),
                            piggy_bank=contract.piggy_bank,
                            amount=payment.amount,
                            is_positive=True,
                            movement_date=timezone.now(),
                            payment=payment,
                        )
                        contract.piggy_bank.amount += payment.amount
                        contract.piggy_bank.save()
                    elif invoice and (invoice.connection_request or invoice.contract_request):
                        person = invoice.connection_request.person if invoice.connection_request else invoice.contract_request.person if invoice.contract_request else None
                        if person and person.piggy_bank:
                            PersonPiggyBankMovement.objects.create(
                                token=generate_token(PersonPiggyBankMovement),
                                person_piggy_bank=person.piggy_bank,
                                amount=payment.amount,
                                is_positive=True,
                                movement_date=timezone.now(),
                                payment=payment,
                            )
                            person.piggy_bank.amount += payment.amount
                            person.piggy_bank.save()
                    payment.payment_type = invoice.payment_type_final
                    payment.payment_bank = invoice.payment_bank_final
                    payment.payment_swift = invoice.payment_swift_final
                    payment.payment_type_token = invoice.payment_type_token_final
                
                        
                payment.save()
            with muted_payment_signals():
                invoice.left_to_pay = invoice.total_final
                refresh_late_payment_amount(invoice)
                invoice.save()
        else:
            with muted_payment_signals():
                invoice_confirmed_token = ConfigProject.objects.get(token='invoice_status_confirmed_token').value
                payment_pending_token = ConfigProject.objects.get(token='payment_status_pending_token').value
                payment_return_token = ConfigProject.objects.get(token='payment_status_returned_token').value
                payment_return = PaymentStatus.objects.get(token=payment_return_token)
                invoice_confirmed = InvoiceStatus.objects.get(token=invoice_confirmed_token)
                payment_pending = PaymentStatus.objects.get(token=payment_pending_token)
                log_invoice_status(invoice, invoice_confirmed, user)
                payments = invoice.payments.all()
                for payment in payments:
                    new_status = payment_pending if not returned or returned == '' or returned == 'null' else payment_return
                    contract = payment.contract
                    invoice = payment.invoice
                    if payment.payment_type_token == balance_token:
                        if contract and contract.piggy_bank:
                            PiggyBankMovement.objects.create(
                                token=generate_token(PiggyBankMovement),
                                piggy_bank=contract.piggy_bank,
                                amount=payment.amount,
                                is_positive=True,
                                movement_date=timezone.now(),
                                payment=payment,
                            )
                            contract.piggy_bank.amount += payment.amount
                            contract.piggy_bank.save()
                        elif invoice and (invoice.connection_request or invoice.contract_request):
                            person = invoice.connection_request.person if invoice.connection_request else invoice.contract_request.person if invoice.contract_request else None
                            if person and person.piggy_bank:
                                PersonPiggyBankMovement.objects.create(
                                    token=generate_token(PersonPiggyBankMovement),
                                    person_piggy_bank=person.piggy_bank,
                                    amount=payment.amount,
                                    is_positive=True,
                                    movement_date=timezone.now(),
                                    payment=payment,
                                )
                                person.piggy_bank.amount += payment.amount
                                person.piggy_bank.save()
                    log_payment_status(payment, new_status, user)
                    movement_date = timezone.now()
                    generate_payment_movement(
                        payment, new_status, movement_date, 
                        payment.payment_type_token, payment.payment_bank, user,
                        rejc_reason, 
                        payment.remittances.filter(sent_at__isnull=False).order_by('-sent_at').first())
                    payment.status = new_status
                    payment.save()
                invoice.left_to_pay = invoice.total_final
                invoice.status = invoice_confirmed
                refresh_late_payment_amount(invoice)
                invoice.save()
        
        if invoice.payment_type_token_final == balance_token:
            with muted_payment_signals():
                invoice.payment_type_final = bank_type.name
                invoice.payment_type_token_final = bank_type.token
                contract = None
                if invoice.contract:
                    contract = invoice.contract
                if invoice.contract_request:
                    try:
                        contract = Contract.objects.get(contract_request=invoice.contract_request)
                    except:
                        pass
                if not contract:
                    if invoice.person:
                        person_bank = PersonBank.objects.filter(person=invoice.person, is_default=True, is_active=True).first()
                        if not person_bank:
                            person_bank = PersonBank.objects.filter(person=invoice.person, is_active=True).first()
                        if person_bank:
                            invoice.payment_type_final = sepa_type.name
                            invoice.payment_type_token_final = sepa_type.token
                            invoice.payment_bank_final = person_bank.iban
                            invoice.payment_swift_final = person_bank.swift
                else:
                    if contract.payment:
                        invoice.payment_type_final = contract.payment.type.name
                        invoice.payment_type_token_final = contract.payment.type.token
                        invoice.payment_bank_final = contract.payment.IBAN.iban if contract.payment.IBAN else None
                        invoice.payment_swift_final = contract.payment.IBAN.swift if contract.payment.IBAN else None
                invoice.save()
                invoice.payments.update(
                    payment_type=invoice.payment_type_final,
                    payment_type_token=invoice.payment_type_token_final,
                    payment_bank=invoice.payment_bank_final,
                    payment_swift=invoice.payment_swift_final,
                )
                        
        
        # Després de l'últim desat de pagaments i factura
        accumulated_returns_changes = apply_accumulated_returns(accumulated_candidates, user)
        return Response({
            'message': 'Invoice passed to pending successfully',
            'accumulated_returns_changes': accumulated_returns_changes,
        }, status=status.HTTP_200_OK)

  @action(detail=True, methods=['get'], url_path='logs')
  def logs(self, request, pk=None):
      try:
          invoice = self.get_object()
          logs = InvoiceLog.objects.filter(invoice=invoice).order_by('-created_at')
          serializer = InvoiceLogSerializer(logs, many=True, context={'request': request})
          return Response(serializer.data, status=status.HTTP_200_OK)
      except Invoice.DoesNotExist:
          return Response(
              {"error": "Invoice not found"}, 
              status=status.HTTP_404_NOT_FOUND
          )

  @action(detail=True, methods=['get'], url_path='general-summary-pdf')
  def general_summary_pdf(self, request, pk=None):
      from billing.utils.general_invoice_summary_service import generate_general_invoice_summary_pdf
      invoice = self.get_object()
      try:
          pdf_bytes, filename = generate_general_invoice_summary_pdf(invoice)
      except ValueError as e:
          return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
      response = HttpResponse(pdf_bytes, content_type='application/pdf')
      response['Content-Disposition'] = f'attachment; filename={filename}'
      response['Access-Control-Expose-Headers'] = 'Content-Disposition'
      return response

  @action(detail=True, methods=['get'], url_path='e-invoice')
  def generate_electronic_invoice(self, request, pk=None):
      try:
          invoice = self.get_object()
          xml_data = generate_xml(None, invoice)
          xml_file_name = f"{invoice.serie_final.replace('/', '_')}_{invoice.id}.xml"
          
          # Create zip file in memory
          zip_buffer = io.BytesIO()
          with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
              zip_file.writestr(xml_file_name, xml_data.encode("utf-8"))
          
          zip_buffer.seek(0)
          zip_file_name = f"{invoice.serie_final.replace('/', '_')}_{invoice.id}.zip"
          zip_file = ContentFile(zip_buffer.read(), name=zip_file_name)
          
          temp_rel_path = f"tmp/einvoice/{zip_file_name}"
          saved_path = default_storage.save(temp_rel_path, zip_file)
          file_url = request.build_absolute_uri(default_storage.url(saved_path))
          delete_file_later(saved_path, delay_seconds=20)
          
          return JsonResponse({"file_url": file_url})
      except Invoice.DoesNotExist:
          return Response(
              {"error": "Invoice not found"}, 
              status=status.HTTP_404_NOT_FOUND
          )

  @action(detail=False, methods=['post'], url_path='get-e-invoice')
  def generate_e_invoice(self, request):
      try:
          
          return Response(get_electronic_invoices_data(request), status=status.HTTP_200_OK)
      except Invoice.DoesNotExist:
          return Response(
              {"error": "Invoice not found"}, 
              status=status.HTTP_404_NOT_FOUND
          )
  
  @action(detail=False, methods=['post'], url_path='invoice-documents')
  def obtain_invoice_documents(self, request):
    try:
        from billing.views.invoice_pdf_view import generate_report_invoice_pdf
        ids = request.data.get('ids', [])
        invoices = Invoice.objects.filter(id__in=ids)
        document_ids = []
        for invoice in invoices:
            if not invoice.invoice_file:
                print(f"invoice {invoice.serie_final} has no invoice file")
                _, doc_id, _ =generate_report_invoice_pdf(invoice)
                document_ids.append(doc_id)
            else:
                document_ids.append(invoice.invoice_file.id)
        return Response({"invoice_file_ids": document_ids}, status=status.HTTP_200_OK)
    except Invoice.DoesNotExist:
        return Response(
            {"error": "Invoice not found"},
            status=status.HTTP_404_NOT_FOUND
        )

  @action(detail=False, methods=['post'], url_path='massive-download')
  def massive_download(self, request):
    from billing.tasks import generate_massive_invoice_download
    excluded_ids = request.data.get('excluded_ids', [])
    in_zip = request.data.get('in_zip', True)

    queryset = Invoice.objects.all().filter(is_active=True)
    if 'is_excluded' not in request.query_params:
        queryset = queryset.filter(is_excluded=False)
    queryset = self.filter_queryset(queryset)
    if excluded_ids:
        queryset = queryset.exclude(id__in=excluded_ids)

    invoice_ids = list(queryset.values_list('id', flat=True).distinct())
    if not invoice_ids:
        return Response({"error": "No invoices found"}, status=status.HTTP_404_NOT_FOUND)

    base_url = request.build_absolute_uri('/')
    task = generate_massive_invoice_download.delay(invoice_ids, base_url, in_zip)
    return Response({"task_id": task.id}, status=status.HTTP_202_ACCEPTED)

  @action(detail=False, methods=['post'], url_path='summary-report')
  def summary_report(self, request):
    """Resum (una línia per factura) de les factures filtrades, llevat de les excloses; es genera en segon pla."""
    from billing.tasks import generate_invoice_summary_report
    from billing.utils.invoice_report_service import REPORT_FORMATS
    file_format = request.data.get('format', 'pdf')
    if file_format not in REPORT_FORMATS:
        return Response({"error": "Unsupported format"}, status=status.HTTP_400_BAD_REQUEST)

    queryset = Invoice.objects.all().filter(is_active=True)
    if 'is_excluded' not in request.query_params:
        queryset = queryset.filter(is_excluded=False)
    queryset = self.filter_queryset(queryset)
    excluded_ids = request.data.get('excluded_ids', [])
    if excluded_ids:
        queryset = queryset.exclude(id__in=excluded_ids)

    invoice_ids = list(queryset.values_list('id', flat=True).distinct())
    if not invoice_ids:
        return Response({"error": "No invoices found"}, status=status.HTTP_404_NOT_FOUND)

    task = generate_invoice_summary_report.delay(invoice_ids, request.build_absolute_uri('/'), file_format)
    return Response({"task_id": task.id}, status=status.HTTP_202_ACCEPTED)

  def _contract_report(self, request, build_report):
    from billing.utils.invoice_report_service import REPORT_FORMATS, render_report, save_temp_report
    contract_id = request.data.get('contract')
    file_format = request.data.get('format', 'pdf')
    if not contract_id:
        return Response({"error": "contract is required"}, status=status.HTTP_400_BAD_REQUEST)
    if file_format not in REPORT_FORMATS:
        return Response({"error": "Unsupported format"}, status=status.HTTP_400_BAD_REQUEST)
    contract = Contract.objects.filter(id=contract_id).select_related('holder').first()
    if not contract:
        return Response({"error": "Contract not found"}, status=status.HTTP_404_NOT_FOUND)
    content, name = render_report(build_report(contract), file_format)
    return Response({"file_url": save_temp_report(content, name, request.build_absolute_uri('/'))})

  @action(detail=False, methods=['post'], url_path='contract-unpaid-report')
  def contract_unpaid_report(self, request):
    """Pagaments pendents d'un contracte (només informatiu), en PDF o XLSX."""
    from billing.utils.invoice_report_service import unpaid_report
    return self._contract_report(request, unpaid_report)

  @action(detail=False, methods=['post'], url_path='contract-history-report')
  def contract_history_report(self, request):
    """Històric de facturacions d'un contracte, en PDF o XLSX."""
    from billing.utils.invoice_report_service import history_report
    return self._contract_report(request, history_report)

  @action(detail=False, methods=['get'], url_path='unpaid-fees/config')
  def unpaid_fees_config(self, request):
    """Si l'operació de despeses d'impagat està activa i la tarifa que es proposa per defecte."""
    from billing.models import UnpaidFeeRun
    from billing.utils.unpaid_fee_service import (
        active_run, default_unpaid_fee_price_rate, is_unpaid_fee_operation_enabled, serialize_run)
    enabled = is_unpaid_fee_operation_enabled()
    if not enabled:
        return Response({"enabled": False, "default_price_rates": [], "running_run": None, "last_run": None})
    price_rate = default_unpaid_fee_price_rate()
    # Primer l'actiu: si s'ha interromput, es tanca i passa a ser el darrer.
    running_run = active_run()
    last_run = UnpaidFeeRun.objects.exclude(status=UnpaidFeeRun.STATUS_RUNNING).select_related('created_by').first()
    return Response({
        "enabled": enabled,
        "default_price_rates": [{"id": price_rate.id, "token": price_rate.token, "name": price_rate.name}] if price_rate else [],
        # Per reprendre el seguiment si es torna a la pantalla amb el procés en marxa.
        "running_run": serialize_run(running_run),
        "last_run": serialize_run(last_run),
    }, status=status.HTTP_200_OK)

  @action(detail=False, methods=['post'], url_path='unpaid-fees/generate')
  def unpaid_fees_generate(self, request):
    """Crea les despeses d'impagat de les factures filtrades, llevat de les excloses.

    Els filtres van a la query string, com a la llista.
    """
    from django.db import IntegrityError, transaction
    from billing.models import UnpaidFeeRun
    from billing.tasks import generate_unpaid_fee_invoices_task
    from billing.utils.unpaid_fee_service import (
        active_run, eligible_invoices, finish_run, is_unpaid_fee_operation_enabled, serialize_run)
    from pricing.models import PriceRate
    if not is_unpaid_fee_operation_enabled():
        return Response({"error": _("Operation not enabled")}, status=status.HTTP_403_FORBIDDEN)

    def conflict():
        return Response({"error": _("Another process is running"), "running_run": serialize_run(active_run())},
                        status=status.HTTP_409_CONFLICT)

    if active_run():
        return conflict()

    price_rate_ids = sorted({int(v) for v in request.data.get('price_rate_ids') or [] if str(v).isdigit()})
    if not price_rate_ids:
        return Response({"error": _("Select at least one fee")}, status=status.HTTP_400_BAD_REQUEST)
    if PriceRate.objects.filter(id__in=price_rate_ids).count() != len(price_rate_ids):
        return Response({"error": _("Fee not found")}, status=status.HTTP_400_BAD_REQUEST)

    # Els filtres del client trien; la condició d'impagat la imposa sempre el servidor.
    queryset = eligible_invoices(self.filter_queryset(Invoice.objects.filter(is_active=True, is_excluded=False)))
    excluded_ids = [int(v) for v in request.data.get('excluded_ids') or [] if str(v).isdigit()]
    if excluded_ids:
        queryset = queryset.exclude(id__in=excluded_ids)

    invoice_ids = list(queryset.values_list('id', flat=True).distinct())
    if not invoice_ids:
        return Response({"error": _("No invoices found")}, status=status.HTTP_404_NOT_FOUND)

    try:
        with transaction.atomic():
            run = UnpaidFeeRun.objects.create(invoice_count=len(invoice_ids), created_by=request.user)
            run.price_rates.set(price_rate_ids)
    except IntegrityError:
        return conflict()

    try:
        task = generate_unpaid_fee_invoices_task.delay(
            invoice_ids, price_rate_ids, run_id=run.id, excluded_ids=excluded_ids)
    except Exception:
        # Si la tasca hagués arribat a la cua, en arrencar veurà l'execució tancada i no farà res.
        logger.exception("Despeses d'impagat: no s'ha pogut encuar l'execució %s", run.id)
        finish_run(run.id, error='Task could not be queued')
        return Response({"error": _("The process could not be started")}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    # Només el task_id: si la tasca ja ha acabat, no se'n trepitja l'estat.
    UnpaidFeeRun.objects.filter(id=run.id).update(task_id=task.id)
    return Response({"task_id": task.id, "count": len(invoice_ids)}, status=status.HTTP_202_ACCEPTED)

  @action(detail=True, methods=['post'], url_path='add-to-communication-process',
          permission_classes=[IsAuthenticated, CommunicationProcessChangePermission])
  def add_to_communication_process(self, request, pk=None):
    """
    Afegeix a un procés de comunicació (esborrany) les lectures no de control de la factura
    que encara no siguin en cap procés no anul·lat. No envia res.
    Les lectures sense punt de subministrament o sense connexió se salten (`skipped_count`).
    """
    invoice = self.get_object()
    readings = invoice.readings.filter(is_control=False)
    if not readings.exists():
      return Response({'error': _('La factura no té lectures')}, status=status.HTTP_400_BAD_REQUEST)
    pending = list(filter_readings_by_active_process(readings, active=False).select_related('supply_point__connection'))
    addable = [r for r in pending if r.supply_point and r.supply_point.connection]
    with transaction.atomic():
      for reading in addable:
        add_reading_to_communication_process(reading, request.user)
    return Response({
      'has_possible_leak_comm': filter_readings_by_active_process(readings).exists(),
      'added_count': len(addable),
      'skipped_count': len(pending) - len(addable),
      'status': 'ok'
    })

  @action(detail=True, methods=['post'], url_path='recalculate-smart')
  def recalculate_smart(self, request, pk=None):
    from billing.utils.recalculate_invoice_service import recalculate_invoice_smart
    invoice = self.get_object()
    try:
        data = request.data if isinstance(request.data, dict) else {}
        new_invoice = recalculate_invoice_smart(invoice.id, data.get('recalculation_strategy'))
        serializer = InvoiceFullSerializer(new_invoice, context={'request': request})
        return Response(serializer.data, status=status.HTTP_200_OK)
    except ValueError as e:
        return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
    except Exception as e:
        logger.exception("Error inesperat")
        return Response({'error': gettext("An unexpected error has occurred.")}, status=status.HTTP_400_BAD_REQUEST)

  @action(detail=True, methods=['post'], url_path='bill-to-new-contract')
  def bill_to_new_contract(self, request, pk=None):
    """Passa la prefactura d'un contracte amb la baixa iniciada a la nova alta (canvi de titular)."""
    from billing.utils.pending_termination_service import (
        PendingTerminationTransferError,
        bill_invoice_to_successor,
    )
    messages = {
        'not_pre_invoice': _("Only a pre-invoice can be billed to the new contract."),
        'not_in_billing': _("The invoice does not belong to a billing."),
        'no_open_termination': _("The contract has no pending termination."),
        'no_successor': _("The pending termination has no active new contract."),
        'successor_blocked': _("The new contract has billing blocked."),
        'no_readings': _("The invoice has no readings."),
        'foreign_reading': _("The invoice has readings of another contract."),
        'other_supply_point': _("The invoice has readings of a supply point that is not in the new contract."),
        'no_initial_reading': _("The new contract has no initial reading for the meter."),
        'reading_before_successor': _("The invoice has readings prior to the new contract's initial reading."),
        'consumption_before_successor': _("Part of the consumption is prior to the new contract: review the readings."),
        'successor_has_reading': _("The new contract already has this reading."),
        'not_generated': _("The invoice of the new contract could not be generated."),
    }
    invoice = self.get_object()
    try:
        new_invoice = bill_invoice_to_successor(invoice.id)
    except PendingTerminationTransferError as exc:
        return Response({'error': messages.get(exc.code, _("An unexpected error has occurred.")), 'code': exc.code}, status=status.HTTP_400_BAD_REQUEST)
    except Exception:
        logger.exception("No s'ha pogut passar la factura %s a la nova alta", invoice.id)
        return Response({'error': _("An unexpected error has occurred.")}, status=status.HTTP_400_BAD_REQUEST)
    serializer = InvoiceFullSerializer(new_invoice, context={'request': request})
    return Response(serializer.data, status=status.HTTP_200_OK)

  @action(detail=True, methods=['put'], url_path='save-to-piggy-bank')
  @transaction.atomic
  def save_to_piggy_bank(self, request, pk=None):
    """
    Factura negativa (no payoff): abona l'import al saldo i marca els pagaments
    amb payment_status_piggy_token. La factura queda pagada.
    """
    invoice = Invoice.objects.select_for_update().get(pk=self.get_object().pk)
    try:
        save_negative_invoice_to_piggy_bank(invoice, request.user)
    except ValueError as e:
        logger.warning("Cannot save invoice %s to piggy bank: %s", invoice.id, str(e))
        return Response({"error": _("Unable to save amount to piggy bank.")}, status=status.HTTP_400_BAD_REQUEST)
    except Exception:
        logger.exception("Unexpected error saving invoice %s to piggy bank", invoice.id)
        return Response({"error": _("Unable to save amount to piggy bank.")}, status=status.HTTP_400_BAD_REQUEST)

    invoice.refresh_from_db()
    serializer = InvoiceFullSerializer(invoice, context={'request': request})
    return Response(serializer.data, status=status.HTTP_200_OK)

  @action(detail=True, methods=['put'], url_path='mark-for-remittance')
  def mark_for_remittance(self, request, pk=None):
    """
    "Marcar per remesar" des de la factura: marca (o desmarca, amb
    `marked=false`) els seus pagaments pendents per domiciliació (SEPA).
    """
    from billing.utils.remittance_mark_service import set_invoice_marked_for_remittance
    invoice = self.get_object()
    marked = str(request.data.get('marked', True)).upper() == 'TRUE'
    updated = set_invoice_marked_for_remittance(invoice, marked)
    if marked and not updated:
        # Sense pagaments pendents per domiciliació, o tots ja en una remesa pendent d'enviar.
        return Response({"error": _("This invoice has no pending direct debit payments that can be marked for remittance.")}, status=status.HTTP_400_BAD_REQUEST)
    serializer = InvoiceFullSerializer(invoice, context={'request': request})
    return Response(serializer.data, status=status.HTTP_200_OK)

  @action(detail=False, methods=['get'], url_path='permissions')

  def permissions(self, request):
      pk = request.query_params.get('id')
      if pk:
          user_permissions = PermissionManager.get_model_permissions(request.user, 'group', 'auth')
          if not user_permissions['can_view'] or not user_permissions['can_change'] or not request.user.is_superuser:
              return Response( None, status=status.HTTP_403_FORBIDDEN )
          group = Group.objects.filter(id=pk).first()
          if not group:
              return Response( None, status=status.HTTP_404_NOT_FOUND )
          group_permissions = PermissionManager.get_model_group_permissions(group, 'invoice')
          return Response(group_permissions, status=status.HTTP_200_OK)
      permissions = PermissionManager.get_model_permissions(request.user, 'invoice', 'billing')
      return Response(permissions, status=status.HTTP_200_OK)
      
  def get_permissions(self):
      if self.action == 'permissions':
          return [IsAuthenticated()]
      return super().get_permissions()
  
  def _parse_date(self, date_value):
    """Helper function to parse date from various formats."""
    if date_value is None:
        return datetime.datetime.now().date()
    if isinstance(date_value, datetime.date):
        return date_value
    if isinstance(date_value, str):
        try:
            return datetime.datetime.strptime(date_value, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            return datetime.datetime.now().date()
    return datetime.datetime.now().date()

  def _parse_bool(self, value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ('true', '1', 'yes', 'on')
    return bool(value)

  def _refund_payment_to_piggy(self, payment, invoice, movement_date):
    contract = payment.contract
    if contract and contract.piggy_bank:
        PiggyBankMovement.objects.create(
            token=generate_token(PiggyBankMovement),
            piggy_bank=contract.piggy_bank,
            amount=payment.amount,
            is_positive=True,
            movement_date=movement_date,
            payment=payment,
        )
        contract.piggy_bank.amount += payment.amount
        contract.piggy_bank.save()
        return
    if invoice and (invoice.connection_request or invoice.contract_request):
        person = (
            invoice.connection_request.person
            if invoice.connection_request
            else invoice.contract_request.person if invoice.contract_request else None
        )
        if person and person.piggy_bank:
            PersonPiggyBankMovement.objects.create(
                token=generate_token(PersonPiggyBankMovement),
                person_piggy_bank=person.piggy_bank,
                amount=payment.amount,
                is_positive=True,
                movement_date=movement_date,
                payment=payment,
            )
            person.piggy_bank.amount += payment.amount
            person.piggy_bank.save()
    