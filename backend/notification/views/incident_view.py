from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework import status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny, IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import OrderingFilter, SearchFilter
from django.db.models import Q

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from logger.models import LogIncidentChange
from auth.permissions import PermissionManager
from lecturapp.mixins import LecturappAuthMixin
from notification.filters.incident_filter import IncidentFilter
from notification.permissions import IncidentModelPermission
from notification.serializers.incident_serializer import *
from notification.serializers.incident_serializer import _log_value

from ..models import Incident
from coredata.models import ConfigProject
from order.models import OrderStatus
import logging

logger = logging.getLogger(__name__)

class IncidentPagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = 'page_size' 

class IncidentViewSet(viewsets.ModelViewSet):
  queryset = Incident.objects.filter(is_active=True).select_related(
      'status', 'type', 'channel', 'assigned_to', 'contract', 'invoice', 'order_incident', 'receipt_document',
  ).order_by('status__position', '-created_at')
  permission_classes = [IsAuthenticated, IncidentModelPermission]
  filter_backends = [DjangoFilterBackend, OrderingFilter, SearchFilter]
  filterset_class = IncidentFilter
  pagination_class = IncidentPagination
  search_fields = ['token','name']
  ordering_fields = ['token','name','created_at','due_at','assigned_to']
  
  def get_serializer_class(self):
    if self.action == 'list':
      return IncidentListSerializer
    elif self.action == 'retrieve':
      return IncidentSerializer
    return IncidentSaveSerializer
  
  def get_serializer_context(self):
    context = super().get_serializer_context()
    context['request'] = self.request
    return context
  
  def perform_destroy(self, instance):
      # Esborrat lògic: es desa qui l'ha esborrat i quan
      instance.is_active = False
      instance.deleted_at = timezone.now()
      instance.deleted_by = self.request.user
      instance.save(update_fields=['is_active', 'deleted_at', 'deleted_by', 'updated_at'])
  
  def perform_update(self, serializer):
      with transaction.atomic():
          instance = serializer.save()
          # We check if the close_associated_orders flag is present in the request data
          close_associated_orders = self.request.data.get('close_associated_orders', False)
          
          if close_associated_orders:
              # Check permissions for updating order statuses
              # We log a warning if the user lacks permissions, but proceed with the update 
              # as a system-level action if requested.
              user_permissions = PermissionManager.get_model_permissions(self.request.user, 'order', 'order')
              if not user_permissions.get('can_change'):
                  import logging
                  logger = logging.getLogger(__name__)
                  logger.warning(f"User {self.request.user} closing associated orders for incident {instance.token} via system-level update.")

              # Retrieve the correct token for 'Closed' statuses from ConfigProject
              config = ConfigProject.objects.filter(token='order_status_completed_token').first()
              if config:
                  closed_status_token = config.value
              else:
                  # Fallback to 'CLOSED' if config is not found, as per instructions
                  closed_status_token = 'CLOSED'
              
              try:
                  closed_status = OrderStatus.objects.get(token=closed_status_token)
                  # Update all associated non-closed orders
                  # We iterate and save to ensure signals (logging, completed_at) are triggered
                  orders_to_close = instance.orders.exclude(status=closed_status)
                  for order in orders_to_close:
                      order.status = closed_status
                      order.save()
              except OrderStatus.DoesNotExist:
                  import logging
                  logger = logging.getLogger(__name__)
                  logger.error(f"OrderStatus with token {closed_status_token} not found. Could not close associated orders for incident {instance.token}.")
  
  @action(detail=False, methods=['get'], url_path='permissions')
  def permissions(self, request):
      pk = request.query_params.get('id')
      if pk:
          from django.contrib.auth.models import Group
          user_permissions = PermissionManager.get_model_permissions(request.user, 'group', 'auth')
          if not user_permissions['can_view'] or not user_permissions['can_change'] or not request.user.is_superuser:
              return Response( None, status=status.HTTP_403_FORBIDDEN )
          group = Group.objects.filter(id=pk).first()
          if not group:
              return Response( None, status=status.HTTP_404_NOT_FOUND )
          group_permissions = PermissionManager.get_model_group_permissions(group, 'incident')
          return Response(group_permissions, status=status.HTTP_200_OK)
      permissions = PermissionManager.get_model_permissions(request.user, 'incident', 'notification')
      return Response(permissions, status=status.HTTP_200_OK)
    
  @action(detail=False, methods=['get'], url_path='export/excel')
  def export_csv(self, request, *args, **kwargs):
      try:
          # Obtenir els paràmetres del query string
          query_params = request.query_params.dict()
          from notification.utils.incident_reports import FORMATS, REPORT_KINDS
          report = query_params.get('report') or 'registry'
          fmt = query_params.get('file_format') or 'xlsx'
          if report not in REPORT_KINDS or fmt not in FORMATS:
              return Response({"error": "Invalid report or format."}, status=status.HTTP_400_BAD_REQUEST)
          
          # La cua d'exportacions deixa constància de qui exporta, quan i amb quins filtres
          from documentmanager.utils.export_jobs import enqueue_export, export_job_response
          from notification.tasks import export_incidents_csv_task
          job = enqueue_export(
              request, export_incidents_csv_task, kind='incidents', name="Incidències" if report == 'registry' else f"Incidències: {report}",
              args=[query_params], kwargs={'user_id': request.user.id, 'report': report, 'fmt': fmt},
              params=query_params,
          )
          return Response(export_job_response(job), status=status.HTTP_202_ACCEPTED)
          
      except Exception as e:
          logger.exception("Error inesperat")
          return Response(
              {"error": "Error en iniciar l'exportació."},
              status=status.HTTP_500_INTERNAL_SERVER_ERROR
          )

  @action(detail=True, methods=['get'], url_path='timeline')
  def timeline(self, request, pk=None):
      """Cronologia unificada de la incidència: estats, canvis, trucades, informes i observacions."""
      from notification.utils.incident_timeline import build_timeline
      return Response(build_timeline(self.get_object(), request.user))

  @action(detail=True, methods=['post'], url_path='generate-receipt')
  def generate_receipt(self, request, pk=None):
      """Primer pas: genera el justificant (PDF) sense enviar-lo, perquè es pugui revisar."""
      from notification.utils.incident_utils import generate_receipt
      incident = self.get_object()
      try:
          generate_receipt(incident)
      except Exception:
          logger.exception("Error generant el justificant de la incidència %s", incident.pk)
          return Response({"error": "Error generating the receipt."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
      from notification.utils.incident_utils import recipient_email
      return Response({"document_id": incident.receipt_document_id, "email": recipient_email(incident)})

  @action(detail=True, methods=['post'], url_path='send-receipt')
  def send_receipt(self, request, pk=None):
      """Segon pas: envia el justificant per correu. Cal confirmar-ho expressament (confirm=true)."""
      from notification.utils.incident_utils import ReceiptEmailError, send_receipt
      if request.data.get('confirm') not in (True, 'true', 'True', '1', 1):
          return Response({"error": "Sending the receipt must be confirmed."}, status=status.HTTP_400_BAD_REQUEST)
      incident = self.get_object()
      try:
          sent = send_receipt(incident)
      except ReceiptEmailError:
          # El justificant ja està generat i es pot descarregar: s'avisa que no s'ha enviat
          logger.exception("Error enviant el justificant de la incidència %s", incident.pk)
          return Response({"sent": False, "email_error": True, "document_id": incident.receipt_document_id})
      except Exception:
          logger.exception("Error generant el justificant de la incidència %s", incident.pk)
          return Response({"error": "Error generating the receipt."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
      return Response({"sent": sent, "document_id": incident.receipt_document_id})

  @action(detail=True, methods=['post'], url_path='resolve')
  def resolve(self, request, pk=None):
      """Escriu o corregeix la resolució sense editar tota la incidència."""
      incident = self.get_object()
      resolution = (request.data.get('resolution') or '').strip()
      if not resolution:
          return Response({"error": "The resolution is required."}, status=status.HTTP_400_BAD_REQUEST)
      resolved_at = request.data.get('resolved_at')
      if resolved_at:
          try:
              resolved_at = parse_datetime(str(resolved_at))
          except ValueError:
              resolved_at = None
          if not resolved_at:
              return Response({"error": "Invalid resolution date."}, status=status.HTTP_400_BAD_REQUEST)
          if timezone.is_naive(resolved_at):
              resolved_at = timezone.make_aware(resolved_at)
      previous = {'resolution': incident.resolution, 'resolved_at': incident.resolved_at}
      incident.resolution = resolution
      incident.resolved_at = resolved_at or incident.resolved_at or timezone.now()
      incident.save(update_fields=['resolution', 'resolved_at', 'updated_at'])
      for field in ('resolution', 'resolved_at'):
          new = getattr(incident, field)
          if previous[field] != new:
              LogIncidentChange.objects.create(
                  object=incident, field=field, old_value=_log_value(previous[field]), new_value=_log_value(new),
                  user=request.user,
              )
      return Response(IncidentSerializer(incident, context=self.get_serializer_context()).data)

  @action(detail=True, methods=['post'], url_path='interaction')
  def interaction(self, request, pk=None):
      """Registra una interacció (el que s'escriu consta a l'informe i al justificant); la primera és la primera resposta."""
      from notification.utils.incident_utils import is_customer_service, record_first_response
      incident = self.get_object()
      text = (request.data.get('observation') or '').strip()
      if not text:
          return Response({"error": "The interaction text is required."}, status=status.HTTP_400_BAD_REQUEST)
      observation = IncidentObservation.objects.create(
          incident=incident, observation=text, status=incident.status, is_interaction=True,
          status_name=incident.status.name if incident.status else None, user=request.user,
      )
      if is_customer_service(incident):
          record_first_response(incident)
      return Response(IncidentObservationSerializer(observation).data, status=status.HTTP_201_CREATED)

  @action(detail=True, methods=['post'], url_path='rate')
  def rate(self, request, pk=None):
      """Valoració de l'abonat (1 a 5 estrelles), un cop resolta la gestió d'atenció al client."""
      from notification.utils.incident_utils import is_customer_service
      incident = self.get_object()
      if not is_customer_service(incident):
          return Response({"error": "This type of management is not rated."}, status=status.HTTP_400_BAD_REQUEST)
      if not (incident.resolved_at or incident.closed_at):
          return Response({"error": "The management is not resolved yet."}, status=status.HTTP_400_BAD_REQUEST)
      rating = request.data.get('rating')
      if isinstance(rating, str) and rating.strip().isdigit():
          try:
              rating = int(rating)
          except ValueError:
              rating = None
      if isinstance(rating, bool) or not isinstance(rating, int) or not 1 <= rating <= 5:
          return Response({"error": "The rating must be between 1 and 5."}, status=status.HTTP_400_BAD_REQUEST)
      incident.rating = rating
      incident.rating_comment = (request.data.get('comment') or '').strip() or None
      incident.rated_at = timezone.now()
      incident.save(update_fields=['rating', 'rating_comment', 'rated_at', 'updated_at'])
      return Response({"rating": incident.rating, "rating_comment": incident.rating_comment, "rated_at": incident.rated_at})

  def get_permissions(self):
      if self.action == 'permissions':
          return [IsAuthenticated()]
      return super().get_permissions()
    

class IncidentAppViewSet(LecturappAuthMixin, viewsets.ModelViewSet):
  """
  API endpoint that allows incident to be viewed or edited.
  """
  queryset = Incident.objects.filter(is_active=True).order_by('id')
  serializer_class = IncidentAppSerializer
  permission_classes = [AllowAny]