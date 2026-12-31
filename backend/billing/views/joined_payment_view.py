from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.http import JsonResponse
from rest_framework import viewsets, status
from rest_framework.permissions import IsAuthenticated, DjangoModelPermissions
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.response import Response
from rest_framework.decorators import action
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _

from coredata.models import ConfigProject
from billing.utils.commitment_deposit_service import has_quota_receipts, lock_receipt_deposits
from billing.utils.commitment_return_service import (
    CommitmentCancelledError, PaymentAlreadyReturnedError, apply_commitment_return, lock_payment_for_return)
from billing.filter.joined_payment_filter import JoinedPaymentFilter, JoinedPaymentOrderingFilter
from billing.models import JoinedPayment, JoinedPaymentStatus, PaymentStatus
from billing.permissions import PaymentPermission, PaymentViewPermission
from billing.serializers.joined_payment_serializer import JoinedPaymentListSerializer, JoinedPaymentSerializer, JoinedPaymentSaveSerializer
from billing.utils.joined_payment_service import get_contract_debt_detail, get_contract_payments_overview, get_pending_client_data, register_joined_payment_log, generate_report_joined_payment_pdf
from billing.utils.payment_remittance_lock_service import is_cancelled_without_money
from billing.utils.payment_service import log_payment_status
from billing.utils.payment_proof_service import get_payments_from_request_data, render_payment_proof_pdf
from statistics.utils.report_service import delete_file_later


class JoinedPaymentViewSet(viewsets.ModelViewSet):
  """
  API endpoint that allows reading batches to be viewed or edited.
  """
  queryset = JoinedPayment.objects.filter(is_active=True).select_related('status').order_by('-created_at', '-id')
  permission_classes = [IsAuthenticated, PaymentPermission]
  # La cerca la fa `JoinedPaymentFilter.filter_search`: un `SearchFilter` amb el
  # mateix paràmetre `search` hi faria un AND i amagaria les cerques per client.
  filter_backends = [DjangoFilterBackend, JoinedPaymentOrderingFilter]
  filterset_class = JoinedPaymentFilter
  ordering_fields = [
    'token', 'number', 'contract__token', 'person__token',
    'customer_final', 'customer_token_final',
    'total_final', 'status__position', 'status__name',
    'payment_type', 'payment_type_name',
    'payment_date', 'due_date', 'created_at',
    ]
  
  def get_serializer_class(self):
    
    if self.request.method in ['GET']:
        if self.action == 'list':  
          return JoinedPaymentListSerializer
        elif self.action == 'retrieve':
          return JoinedPaymentSerializer
    return JoinedPaymentSaveSerializer
  
  def get_serializer_context(self):
    context = super().get_serializer_context()
    context['request'] = self.request
    return context
  
  def destroy(self, request, *args, **kwargs):
    joined_payment = self.get_object()
    # El paper es pot pagar més tard, encara que s'anul·li: ha de continuar constant quins rebuts de quota hi havia
    if has_quota_receipts(joined_payment.payments.values_list('id', flat=True)):
      return Response(
        {'detail': _("A joined payment with commitment receipts cannot be deleted: cancel it instead.")},
        status=status.HTTP_409_CONFLICT)
    self.perform_destroy(joined_payment)
    return Response(status=status.HTTP_204_NO_CONTENT)

  @action(detail=False, methods=['post'], url_path='pending-client-data')
  def obtain_pending_client_data(self, request):
      data = request.data
      client_data = get_pending_client_data(data)
      return Response({"client_data": client_data}, status=status.HTTP_200_OK)
  
  @action(detail=False, methods=['post'], url_path='contract-debt', permission_classes=[IsAuthenticated, PaymentViewPermission])
  def obtain_contract_debt(self, request):
      """Retorna pagaments i totals del deute; exigeix ``contract`` al cos del POST."""
      contract_id = request.data.get('contract', None)
      if not contract_id:
          return Response({"error": "contract is required"}, status=status.HTTP_400_BAD_REQUEST)
      return Response(get_contract_debt_detail(contract_id), status=status.HTTP_200_OK)
  
  
  @action(detail=False, methods=['post'], url_path='contract-payments', permission_classes=[IsAuthenticated, PaymentViewPermission])
  def obtain_contract_payments(self, request):
      """Retorna els pagaments del contracte separats en agrupats i sols; exigeix ``contract`` al cos del POST."""
      contract_id = request.data.get('contract', None)
      if not contract_id:
          return Response({"error": "contract is required"}, status=status.HTTP_400_BAD_REQUEST)
      return Response(get_contract_payments_overview(contract_id), status=status.HTTP_200_OK)
  
  
  @action(detail=True, methods=['put'], url_path='return-payment', permission_classes=[IsAuthenticated, PaymentViewPermission])
  def return_payment(self, request, pk=None):
      observation = request.data.get('observation', None)
      if not observation:
          return Response({"error": "observation is required"}, status=status.HTTP_400_BAD_REQUEST)
      return_date = timezone.now().date()
      user = request.user
      payment_status_returned = PaymentStatus.objects.get(
          token=ConfigProject.objects.get(token='payment_status_returned_token').value)
      joined_payment_status_pending = JoinedPaymentStatus.objects.get(
          token=ConfigProject.objects.get(token='joined_payment_status_pending_token').value)
      joined_payment = self.get_object()
      with transaction.atomic():
          paid_token = ConfigProject.objects.get(token='payment_status_paid_token').value
          # Tots els compromisos es bloquegen d'entrada i en ordre, com a la reversió de remeses
          lock_receipt_deposits(joined_payment.payments.values_list('id', flat=True))
          for payment in joined_payment.payments.select_related('status'):
            #   log_payment_status(payment, payment_status_returned, user)
              # Rebut de quota anul·lat sense cobrar: no hi ha res a retornar i continua anul·lat
              if is_cancelled_without_money(payment):
                  continue
              commitment_deposit = None
              # Rebut de quota cobrat: el retorn també ha de reobrir el compromís
              if (payment.commitment_deposit_id and not payment.invoice_id
                      and payment.status and payment.status.token == paid_token):
                  try:
                      commitment_deposit, statuses = lock_payment_for_return(payment)
                  except CommitmentCancelledError:
                      # Compromís cancel·lat: el rebut es retorna igualment i el compromís no es toca
                      pass
                  except PaymentAlreadyReturnedError:
                      continue
              payment.status = payment_status_returned
              payment.save()
              if commitment_deposit:
                  apply_commitment_return(payment, commitment_deposit, statuses, user=user)
          previous_status = joined_payment.status
          joined_payment.status = joined_payment_status_pending
          joined_payment.payment_date = None
          joined_payment.save()
          register_joined_payment_log(joined_payment, previous_status, joined_payment_status_pending, observation, user)
      return Response(JoinedPaymentSerializer(joined_payment, context=self.get_serializer_context()).data, status=status.HTTP_200_OK)
  
  
  @action(detail=False, methods=['post'], url_path='payment-proof')
  def generate_payment_proof(self, request):
    id = request.data.get('id', None)
    joined_payment = JoinedPayment.objects.get(id=id)
  
    payments = joined_payment.payments.all()
    payment_date = request.data.get('date', None)
    observation = request.data.get('observation', None)

    try:
        signed_pdf_buffer, pdf_filename = render_payment_proof_pdf(
            payments,
            request,
            payment_date=payment_date,
            observation=observation,
        )
    except ValueError as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    except RuntimeError:
        return JsonResponse({'error': 'PDF generation failed'}, status=500)

    signed_pdf_buffer.seek(0)

    temp_rel_path = f"tmp/payment_proof_docs/{pdf_filename}"
    saved_path = default_storage.save(temp_rel_path, ContentFile(signed_pdf_buffer.getvalue()))
    file_url = request.build_absolute_uri(default_storage.url(saved_path))

    delete_file_later(saved_path, delay_seconds=20)

    return JsonResponse({'pdf_url': file_url})
  
    
  @action(detail=True, methods=['get', 'post'], url_path='generate-pdf')
  def generate_joined_payment_pdf(self, request, pk=None):
      user = request.user
      if request.method == 'GET':
          instance = self.get_object()
      else:
          instance = None
      
      return generate_report_joined_payment_pdf(instance, user, request)