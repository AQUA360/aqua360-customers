import datetime
from decimal import Decimal, InvalidOperation
from django.db import transaction
from rest_framework.decorators import action
from rest_framework import viewsets, status
from rest_framework.permissions import IsAuthenticated, DjangoModelPermissions
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.response import Response
from rest_framework.pagination import PageNumberPagination
from django.db.models import Q, Prefetch, F, CharField, Value
from django.db.models.functions import Concat
from django.utils.translation import gettext as _
from django.utils import timezone

from auth.permissions import PermissionManager
from billing.models import Reading, ReadingBatch
from billing.serializers.reading_serializer import ReadingMinimalSerializer, ReadingSaveSerializer, ReadingSerializer, ReadingDetailSerializer, ReadingByBatchSerializer, ReadingByBatchMinimalSerializer
from billing.serializers.reading_serializer import (
    ReadingSerializer,
    ReadingDetailSerializer,
    ReadingByBatchSerializer,
    ReadingByBatchMinimalSerializer
)
from billing.filter.reading_filter import ReadingFilter
from billing.utils.request_initial_reading_service import (
    FullPeriodError,
    apply_full_period_option,
    get_full_period_options,
    previous_contract_supply_points,
    restore_transferred_readings,
)
from billing.utils.reading_service import (
    check_billing_period,
    get_copy_calculated_value,
    get_reading_copy_group,
    get_estimated_reading_minimal_object,
    get_estimated_reading,
    get_leak_estimate,
    LEAK_ESTIMATE_MAX_YEARS,
    LEAK_ESTIMATE_STATISTIC_CHOICES,
    READING_ESTIMATE_PERIOD_CHOICES,
    READING_ESTIMATE_PERIOD_SAME_PERIOD_PREVIOUS_YEAR,
    READING_ESTIMATE_STATISTIC_CHOICES,
    READING_ESTIMATE_STATISTIC_MEAN,
    find_previous_good_reading,
    modify_existing_readings,
    recalculate_estimated_readings,
)
from contract.models import Contract, ContractRequest, ContractTerminationRequest
from coredata.models import ConfigProject
from service.models import Meter, MeterStatus, SupplyPoint
from service.serializers.meter_serializer import MeterListSerializer
from service.utils.route_scope import effective_route, effective_route_field_expr, effective_route_select_related
from billing.tasks import export_batch_readings_task, export_readings_task
from documentmanager.utils.export_jobs import enqueue_export, export_job_response
from documentmanager.utils.export_permissions import export_permission_class
from communication.utils.communication_process_service import add_reading_to_communication_process
from lecturapp.utils.batch_scope_service import pending_manual_batch_for_reading
from billing.permissions import ReadingModelPermission
class ReadingViewSet(viewsets.ModelViewSet):
  """
  API endpoint that allows reading batches to be viewed or edited.
  """
  queryset = Reading.objects.all().filter(is_active=True).order_by('-reading_date', 'is_close', '-created_at', '-reading_value')
  permission_classes = [IsAuthenticated, ReadingModelPermission]
  filter_backends = [DjangoFilterBackend, OrderingFilter, SearchFilter]
  filterset_class = ReadingFilter
  search_fields = ['token', 'contract__token', 'meter__code']
  ordering_fields = [
      'token',
      'calculated_value',
      'reading_value',
      'routeposition_position',
      'routeposition_code',
      # Columnes del llistat de lectures assignades del lot (camps reals del model)
      'contract__token',
      'reading_date',
      'original_reading_date',
      'leak_value',
      'is_estimated',
      'consumption_days',
      'meter__is_general',
  ]

  def get_queryset(self):
    qs = super().get_queryset()
    ordering = self.request.query_params.get('ordering', '') if hasattr(self, 'request') else ''
    ordering_fields = {o.lstrip('-') for o in ordering.split(',') if o}

    if 'routeposition_position' in ordering_fields:
      qs = qs.annotate(
          routeposition_position=effective_route_field_expr('position', prefix='supply_point__')
      )
    if 'routeposition_code' in ordering_fields:
      qs = qs.annotate(
          routeposition_code=effective_route_field_expr('token', prefix='supply_point__')
      )
    return qs

  def get_serializer_class(self):
    if self.action == 'create':
      return ReadingSaveSerializer
    return ReadingSerializer
  
  def get_serializer_context(self):
    context = super().get_serializer_context()
    context['request'] = self.request
    return context

  # Fields that belong to the physical reading and must stay equal on all the
  # readings of a copy group (copied_from)
  COPY_GROUP_SYNC_FIELDS = ('reading_date', 'reading_value', 'leak_value')

  def perform_update(self, serializer):
    tracked_fields = self.COPY_GROUP_SYNC_FIELDS + ('calculated_value',)
    previous_values = {f: getattr(serializer.instance, f) for f in tracked_fields}
    with transaction.atomic():
      reading = serializer.save()
      changed_fields = [
        f for f in tracked_fields
        if f in serializer.validated_data and not self._same_value(f, previous_values[f], serializer.validated_data[f])
      ]
      if changed_fields:
        self._sync_copy_group(reading, serializer, changed_fields)

  @staticmethod
  def _same_value(field, current, new):
    # No leak and a leak of 0 are the same for the reading
    if field == 'leak_value':
      return (current or 0) == (new or 0)
    return current == new

  def _sync_copy_group(self, reading, serializer, changed_fields):
    validated_data = serializer.validated_data
    sync_fields = [f for f in changed_fields if f in self.COPY_GROUP_SYNC_FIELDS]

    for copy in get_reading_copy_group(reading):
      targets = {f: validated_data[f] for f in sync_fields}
      if 'reading_value' in changed_fields or 'calculated_value' in changed_fields:
        targets['calculated_value'] = get_copy_calculated_value(
          copy.previous_reading, reading.reading_value, reading.calculated_value, reading.previous_reading
        )
      # Only send what actually differs: saving a copy has side effects
      # (estimated bag, alerts), so an unchanged copy must not be touched
      data = {
        f: serializer.fields[f].to_representation(value) if value is not None else None
        for f, value in targets.items()
        if not self._same_value(f, getattr(copy, f), value)
      }
      if not data:
        continue
      copy_serializer = ReadingSerializer(copy, data=data, partial=True, context=self.get_serializer_context())
      copy_serializer.is_valid(raise_exception=True)
      copy_serializer.save()

  def filter_queryset(self, queryset):
    queryset = super().filter_queryset(queryset)
    if queryset.ordered:
        ordering = list(queryset.query.order_by)
        if 'contract__token' not in ordering and '-contract__token' not in ordering:
            ordering.append('contract__token')
        if 'id' not in ordering and '-id' not in ordering:
            ordering.append('id')
        return queryset.order_by(*ordering)
    return queryset.order_by('-reading_date', 'contract__token', 'id')

  @action(detail=False, methods=['get'], url_path='by-batch')
  def list_by_batch(self, request):
    #GET /api/readings/by-batch/?batch=1
    batch_id = request.query_params.get('batch')
    if not batch_id:
      return Response({"error": "Batch ID is required"}, status=400)
    
    batch_readings = Reading.objects.filter(batch_id=batch_id, is_control=False)
    
    # Calculate global median for this batch
    all_values = list(batch_readings.values_list('consumption_days', flat=True))
    all_values = sorted([v for v in all_values if v is not None])
    n_all = len(all_values)
    median = 0
    global_count_above_margin = 0
    if n_all > 0:
        if n_all % 2 == 1:
            median = float(all_values[n_all // 2])
        else:
            median = float(all_values[n_all // 2 - 1] + all_values[n_all // 2]) / 2
        
        margin_high = median * 1.25
        margin_low = median * 0.75
        global_count_above_margin = sum(1 for v in all_values if float(v) > margin_high or float(v) < margin_low)

    queryset = self.filter_queryset(self.get_queryset().filter(batch_id=batch_id, is_control=False).order_by('-reading_date'))
    
    # Manually filter by date range if requested
    alert_val = request.query_params.get('alert')
    if alert_val == 'warning_date_range' and n_all > 0:
        margin_high = median * 1.25
        margin_low = median * 0.75
        queryset = queryset.filter(Q(consumption_days__gt=margin_high) | Q(consumption_days__lt=margin_low))

    paginator = PageNumberPagination()
    paginator.page_size = 50
    result_page = paginator.paginate_queryset(queryset, request)
    serializer = ReadingByBatchSerializer(result_page, many=True)
    
    response = paginator.get_paginated_response(serializer.data)
    response.data['date_range_median'] = median
    response.data['date_range_above_margin_count'] = global_count_above_margin
    return response
  @action(detail=False, methods=['get'], url_path='by-batch-minimal')
  def list_by_batch_minimal(self, request):
    #GET /api/readings/by-batch/?batch=1
    batch_id = request.query_params.get('batch')
    if not batch_id:
      return Response({"error": "Batch ID is required"}, status=400)

    queryset, median, global_count_above_margin = self._by_batch_minimal_queryset(request, batch_id)

    paginator = PageNumberPagination()
    paginator.page_size = 50
    result_page = paginator.paginate_queryset(queryset, request)
    serializer = ReadingByBatchMinimalSerializer(result_page, many=True)

    response = paginator.get_paginated_response(serializer.data)
    response.data['date_range_median'] = median
    response.data['date_range_above_margin_count'] = global_count_above_margin
    return response

  @action(
    detail=False, methods=['post'], url_path='by-batch-minimal/export',
    permission_classes=[IsAuthenticated, export_permission_class('billing', 'reading')],
  )
  def export_by_batch_minimal(self, request):
    # Exporta a Excel les lectures del llistat by-batch-minimal amb els mateixos filtres (query params).
    batch_id = request.query_params.get('batch')
    if not batch_id:
      return Response({"error": "Batch ID is required"}, status=400)

    queryset, _median, _count = self._by_batch_minimal_queryset(request, batch_id)
    # dict.fromkeys: treu ids repetits i conserva l'ordre del llistat.
    reading_ids = list(dict.fromkeys(queryset.values_list('id', flat=True)))

    job = enqueue_export(
        request, export_batch_readings_task, kind="readings",
        name=request.query_params.get('export_name') or str(_("Readings")),
        args=[reading_ids],
        params={"batch": batch_id, "total": len(reading_ids)},
    )
    return Response(export_job_response(job), status=status.HTTP_202_ACCEPTED)

  def _by_batch_minimal_queryset(self, request, batch_id):
    """Lectures del llistat by-batch-minimal (filtres, cerca i ordenació), la mediana de dies i el nº fora de marge."""
    batch_readings = Reading.objects.filter(batch_id=batch_id, is_close=False, is_control=False)
    
    # Calculate global median for this batch
    all_values = list(batch_readings.values_list('consumption_days', flat=True))
    all_values = sorted([v for v in all_values if v is not None])
    n_all = len(all_values)
    median = 0
    global_count_above_margin = 0
    if n_all > 0:
        if n_all % 2 == 1:
            median = float(all_values[n_all // 2])
        else:
            median = float(all_values[n_all // 2 - 1] + all_values[n_all // 2]) / 2
        
        margin_high = median * 1.25
        margin_low = median * 0.75
        global_count_above_margin = sum(1 for v in all_values if float(v) > margin_high or float(v) < margin_low)

    queryset = self.filter_queryset(
        self.get_queryset()
        .filter(batch_id=batch_id, is_close=False, is_control=False)
        .select_related(*effective_route_select_related('supply_point__'))
        .order_by('-reading_date')
    )

    # Només les lectures d'una posició de ruta (clic al mapa de progrés): la posició
    # pròpia del punt de subministrament, sense agrupar per finca ni bateria
    route_position = request.query_params.get('route_position')
    if route_position and route_position.isdigit():
        queryset = queryset.filter(supply_point__route_position_id=int(route_position))

    # Consum mínim: les lectures amb aquest consum o més
    try:
        min_consumption = Decimal(request.query_params.get('min_consumption', ''))
    except InvalidOperation:
        min_consumption = None
    if min_consumption is not None and min_consumption.is_finite():
        queryset = queryset.filter(calculated_value__gte=min_consumption)

    # Manually filter by date range if requested
    alert_val = request.query_params.get('alert')
    if alert_val == 'warning_date_range' and n_all > 0:
        margin_high = median * 1.25
        margin_low = median * 0.75
        queryset = queryset.filter(Q(consumption_days__gt=margin_high) | Q(consumption_days__lt=margin_low))

    return queryset, median, global_count_above_margin

  @action(detail=False, methods=['post'], url_path='estimate')
  def estimate_reading(self, request):
    supply_points = SupplyPoint.objects.filter(id__in=request.data.get('supply_points'))
    reading_date = request.data.get('reading_date', None)
    active_contract = ConfigProject.objects.get(token="contract_active_token").value
    dry = request.data.get('dry', False)

    period = request.data.get('period')
    if period and period not in READING_ESTIMATE_PERIOD_CHOICES:
        return Response(
            {'error': f'Periode invalid "{period}". Opcions: {", ".join(READING_ESTIMATE_PERIOD_CHOICES)}'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    statistic = request.data.get('statistic')
    if statistic and statistic not in READING_ESTIMATE_STATISTIC_CHOICES:
        return Response(
            {'error': f'Estadistic invalid "{statistic}". Opcions: {", ".join(READING_ESTIMATE_STATISTIC_CHOICES)}'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    PERIOD_MONTHS_MAP = {
        'trimestral': 90,
        'semestral': 180,
        'bimestral': 60,
        'quadrimestral': 120,
        'anual': 360,
        'mensual': 30,
    }
    
    if isinstance(reading_date, str):
        try:
            reading_date = datetime.datetime.strptime(reading_date, '%Y-%m-%d').date()
        except ValueError:
            reading_date = datetime.datetime.now().date()
    
    print("reading_date", reading_date)
    
    readings = []
    today = datetime.datetime.now().date()
    for supply_point in supply_points:
        try:
          biller = effective_route(supply_point).biller
          period_days = PERIOD_MONTHS_MAP[biller.period_type] if biller else 90
        except Exception as e:
          biller = None
          period_days = 90
          
        for contract in supply_point.contracts.filter(status__token=active_contract):
            if period or statistic:
                # Comportament configurable: només s'activa si el front ha triat explicitament
                # periode/estadistic. Sense aquests parametres es manté el comportament original.
                reading = get_estimated_reading(
                    supply_point, contract, reading_date, batch=None,
                    offset_days=period_days,
                    period=period or READING_ESTIMATE_PERIOD_SAME_PERIOD_PREVIOUS_YEAR,
                    statistic=statistic or READING_ESTIMATE_STATISTIC_MEAN,
                    create_reading=not dry,
                    max_day_limit=today,
                )
            else:
                reading = get_estimated_reading_minimal_object(supply_point, contract, reading_date, None, offset_days=period_days, max_day_limit = today, create_reading=not dry)
            if reading:
              readings.append(reading)
    
    return Response({
        'readings': ReadingMinimalSerializer(readings, many=True).data if not dry else readings,
        'status': 'ok'
    })
  
  @action(detail=False, methods=['post'], url_path='request-reading')
  def save_initial_reading(self, request):
    contract_request_id = request.data.get('contract_request_id', None)
    meter_id = request.data.get('meter_id', None)
    reading_value = request.data.get('reading_value', None)
    reading_date = request.data.get('reading_date', None)
    leak_value = request.data.get('leak_value', None)

    try:
      contract_request = ContractRequest.objects.get(id=contract_request_id)
    except Exception as e:
      return Response({
        'error': 'Contract request not found',
        'status': 'error'
      }, status=status.HTTP_404_NOT_FOUND)

    if contract_request.bill_full_period:
      selected_meter = Meter.objects.filter(id=meter_id or None).first()
      selected = selected_meter.supply_points.first() if selected_meter else contract_request.supply_point_default
      if selected and selected.id in {sp.id for sp, _ids in previous_contract_supply_points(contract_request)}:
        return Response({
          'error': _('With full period billing the initial reading is taken from the previous period'),
          'status': 'error'
        }, status=status.HTTP_400_BAD_REQUEST)

    try:
      meter = Meter.objects.get(id=meter_id)
      supply_point = meter.supply_points.first()
    except Meter.DoesNotExist:
      if contract_request.meter_mode != 'fictional':
        return Response({
          'error': _('Meter not found'),
          'status': 'error'
        }, status=status.HTTP_404_NOT_FOUND)

      supply_point = contract_request.supply_point_default
      if not supply_point:
        return Response({
          'error': _('Supply point not found'),
          'status': 'error'
        }, status=status.HTTP_404_NOT_FOUND)

      from contract.utils.contract_service import _create_fictitious_meter
      no_meter_status_token = ConfigProject.objects.get(token='token_meter_status_no_meter').value
      no_meter_status = MeterStatus.objects.get(token=no_meter_status_token)
      meter = _create_fictitious_meter(no_meter_status)
      supply_point.meter = meter
      supply_point.save(update_fields=['meter'])
    
    try:
      # Una lectura del contracte anterior traspassada com a inicial no s'esborra: es
      # retorna al seu contracte.
      restore_transferred_readings(contract_request, supply_point)
      existing_readings = Reading.objects.filter(
        contract_request=contract_request, supply_point=supply_point, is_initial=True
        ).distinct()
      existing_readings.delete()
    except Exception as e:
      pass
    
    reading = Reading.objects.create(
      contract_request=contract_request,
      meter=meter,
      supply_point=supply_point,
      reading_value=reading_value,
      reading_date=reading_date if reading_date else None,
      leak_value=leak_value if leak_value not in (None, '') else None,
      is_initial=True,
      is_active=False,
      consumption_days=0,
    )
    
    return Response({
        'reading': ReadingMinimalSerializer(reading).data,
        'status': 'ok'
    })
  
  @action(detail=False, methods=['get'], url_path='request-full-period')
  def get_request_full_period(self, request):
    """"Facturar període complert": lectura inicial possible a l'inici i al final del període anterior."""
    contract_request = ContractRequest.objects.filter(id=request.query_params.get('contract_request_id') or None).first()
    if not contract_request:
      return Response({
        'error': _('Contract request not found'),
        'status': 'error'
      }, status=status.HTTP_404_NOT_FOUND)

    def reading_data(reading):
      return ReadingMinimalSerializer(reading).data if reading else None

    supply_points = [{
      'id': item['supply_point'].id,
      'token': item['supply_point'].token,
      'start_reading': reading_data(item['start_reading']),
      'end_reading': reading_data(item['end_reading']),
      'end_is_billed': item['end_is_billed'],
      'options': {
        option: {'available': data['available'], 'message': data['message']}
        for option, data in item['options'].items()
      },
    } for item in get_full_period_options(contract_request)]

    return Response({
        'option': contract_request.full_period_reading,
        'supply_points': supply_points,
        'status': 'ok'
    })

  @action(detail=False, methods=['post'], url_path='request-full-period-reading')
  def set_request_full_period(self, request):
    """Crea les lectures inicials de l'alta a l'inici o al final del període anterior."""
    contract_request = ContractRequest.objects.filter(id=request.data.get('contract_request_id') or None).first()
    if not contract_request:
      return Response({
        'error': _('Contract request not found'),
        'status': 'error'
      }, status=status.HTTP_404_NOT_FOUND)

    # Triar l'opció canvia la sol·licitud d'alta, no només lectures.
    if not request.user.has_perm('contract.change_contractrequest'):
      return Response({'error': _('You do not have permission to change the contract request.'), 'status': 'error'},
                      status=status.HTTP_403_FORBIDDEN)

    reading_ids = request.data.get('reading_ids')
    if not isinstance(reading_ids, list):
      return Response({'error': _('Invalid option.'), 'status': 'error'}, status=status.HTTP_400_BAD_REQUEST)

    try:
      readings = apply_full_period_option(contract_request, request.data.get('option'), reading_ids)
    except FullPeriodError as e:
      return Response({
        'error': ' '.join(e.errors),
        'errors': e.errors,
        'status': 'error'
      }, status=status.HTTP_400_BAD_REQUEST)

    return Response({
        'readings': ReadingMinimalSerializer(readings, many=True).data,
        'status': 'ok'
    })

  @action(detail=False, methods=['post'], url_path='filter-export')
  def get_filter_export(self, request):
    batch_id = request.data.get('batch_id', None)
    filter_reading_start_date = request.data.get('filter_reading_start_date', None)
    filter_reading_end_date = request.data.get('filter_reading_end_date', None)
    selected_reader_alerts = request.data.get('selected_reader_alerts', None)
    selected_remote_alerts = request.data.get('selected_remote_alerts', None)
    selected_reading_alert_types = request.data.get('selected_reading_alert_types', None)
    selected_min_consumption = request.data.get('selected_min_consumption', None)
    selected_max_consumption = request.data.get('selected_max_consumption', None)
    select_remote = request.data.get('select_remote', None)
    select_reader = request.data.get('select_reader', None)
    select_estimated = request.data.get('select_estimated', None)
    
    
    filters = Q()
    if batch_id:
      filters &= Q(batch_id=batch_id)
    if filter_reading_start_date:
      filters &= Q(reading_date__gte=filter_reading_start_date)
    if filter_reading_end_date:
      filters &= Q(reading_date__lte=filter_reading_end_date)
    if selected_reader_alerts:
      filters &= Q(reader_alert__id__in=selected_reader_alerts)
    if selected_remote_alerts:
      filters &= Q(remote_alert__id__in=selected_remote_alerts)
    if selected_reading_alert_types:
      filters &= Q(alert__id__in=selected_reading_alert_types)
    if selected_min_consumption:
      filters &= Q(calculated_value__gte=selected_min_consumption)
    if selected_max_consumption:
      filters &= Q(calculated_value__lte=selected_max_consumption)
    if select_remote and not select_reader:
      filters &= Q(meter__has_remote_reading=True, meter__force_manual_reading=False)
    if select_reader and not select_remote:
      filters &= Q(meter__has_remote_reading=False) | Q(meter__force_manual_reading=True)
    if select_estimated:
      filters &= Q(is_estimated=True)
      
    
    queryset = self.filter_queryset(self.get_queryset().filter(filters))
    reading_ids = queryset.values_list('id', flat=True)
    return Response({
        'reading_ids': list(reading_ids),
        'status': 'ok'
    })
    
  @action(detail=False, methods=['post'], url_path='export-readings')
  def export_readings(self, request):
    reading_ids = request.data.get('reading_ids', None)
    columns_param = request.query_params.get('columns')
    columns = [c.strip() for c in columns_param.split(',') if c.strip()] if columns_param else None

    job = enqueue_export(
        request, export_readings_task, kind="readings",
        name=request.query_params.get('export_name') or str(_("Readings")),
        args=[reading_ids], kwargs={"columns": columns},
        params={"columns": columns, "total": len(reading_ids or [])},
    )
    return Response(export_job_response(job), status=status.HTTP_202_ACCEPTED)
    
  @action(detail=False, methods=['get'], url_path='previous-reading')
  def get_previous_reading(self, request):
    """
    Previous good reading of a supply point before a date, for the reading
    modification screen when the previous reading is not among the loaded ones.
    Same contract first and, if it has none, any contract (change of ownership).
    """
    contract_id = request.query_params.get('contract_id') or None
    supply_point_id = request.query_params.get('supply_point_id') or None
    reading_date = request.query_params.get('reading_date') or None
    meter_id = request.query_params.get('meter_id') or None
    is_close = str(request.query_params.get('is_close', '')).lower() in ('1', 'true')
    exclude_ids = []
    for value in (request.query_params.get('exclude_ids') or '').split(','):
      value = value.strip()
      if value.lstrip('-').isdigit() and int(value) > 0:
        exclude_ids.append(int(value))

    if not supply_point_id or not reading_date:
      return Response({
        'error': 'supply_point_id and reading_date are required',
        'status': 'error'
      }, status=status.HTTP_400_BAD_REQUEST)

    reading = find_previous_good_reading(
      supply_point_id,
      reading_date,
      contract_id=contract_id,
      meter_id=meter_id,
      exclude_ids=exclude_ids,
      is_close=is_close,
    )
    return Response({
      'reading': ReadingSerializer(reading).data if reading else None,
      'status': 'ok'
    })

  @action(detail=False, methods=['post'], url_path='get-modification-data')
  def get_modification_data(self, request):
    contract_id = request.data.get('contract_id', None)
    supply_point_id = request.data.get('supply_point_id', None)
    reading_batch_billed_token = ConfigProject.objects.get(token='reading_batch_billed_token').value
    billing_batch_cancelled = ConfigProject.objects.get(token='billing_batch_cancelled').value
    active_contract = ConfigProject.objects.get(token='contract_active_token').value
    termination_cancelled_status_token = ConfigProject.objects.get(token='contract_termination_cancelled_token').value
    reading_estimate_limit_percentage = ConfigProject.objects.get(token='reading_estimate_limit_percentage').value  #used as well for periods
    config_status_tokens = [
            "billing_batch_processing_documents",
            "billing_batch_pending",
            "billing_batch_processing"
        ]
    billing_status_pending_token = ConfigProject.objects.filter(token__in=config_status_tokens).values_list('value', flat=True)
        
    mod_contract = Contract.objects.get(id=contract_id)
    mod_supply_point = SupplyPoint.objects.get(id=supply_point_id)
    
    # The 15 newest GOOD readings plus every control reading of the same period.
    # Counting control readings in the 15 left good readings (and their previous
    # reading) out of the screen, so it saved them without a previous reading.
    reading_ordering = ('-reading_date', '-created_at')
    base_readings = Reading.objects.filter(
      contract__id=contract_id, supply_point__id=supply_point_id,
      is_active=True
      )
    good_readings = list(
      base_readings.filter(is_control=False)
      .order_by(*reading_ordering)
      .values_list('id', 'reading_date')[:15]
    )
    if good_readings:
      good_ids = [reading_id for reading_id, _date in good_readings]
      good_dates = [reading_date for _id, reading_date in good_readings if reading_date]
      readings_q = Q(id__in=good_ids)
      if good_dates:
        readings_q |= Q(is_control=True, reading_date__gte=min(good_dates))
      readings = base_readings.filter(readings_q).order_by(*reading_ordering)
    else:
      fallback_ids = list(base_readings.order_by(*reading_ordering).values_list('id', flat=True)[:15])
      readings = base_readings.filter(id__in=fallback_ids).order_by(*reading_ordering)

    serialized_readings = ReadingSerializer(readings, many=True).data
    meters = Meter.objects.filter(
      Q(id__in=readings.values_list('meter', flat=True)) |
      Q(supply_points__id=supply_point_id)
      ).distinct()
    serialized_meters = MeterListSerializer(meters, many=True).data
    batches = ReadingBatch.objects.filter(
      routes__id__in=readings.annotate(
        effective_route_id=effective_route_field_expr('route', prefix='supply_point__')
      ).values_list('effective_route_id', flat=True),
    ).order_by('-created_at').distinct()[:5]
    
    if mod_supply_point.meter:
        contracts_in_meter = Contract.objects.filter(
          supply_points__meter__id=mod_supply_point.meter.id,
          status__token=active_contract
          ).distinct()
    else:
        contracts_in_meter = Contract.objects.none()
    
    contracts_serialized = [{
      'id': contract.id,
      'token': contract.token,
      'holder': str(contract.holder),
      'pending_billing': Reading.objects.filter(
        contract=contract,
        is_control=False,
        billing__status__token__in=billing_status_pending_token
      ).count() > 0,
    } for contract in contracts_in_meter]
    
    # Lot obert on aniran les lectures manuals noves (la data de la lectura ha de ser
    # igual o posterior a la creació del lot): la pantalla l'ofereix i el preselecciona.
    pending_batch = pending_manual_batch_for_reading(mod_supply_point.meter, timezone.now().date())
    batches = list(batches)
    if pending_batch and pending_batch not in batches:
      batches.insert(0, pending_batch)

    batches_serialized =[
      {
        'id': batch.id,
        'name': batch.name,
        'token': batch.token,
        'status': batch.status.name if batch.status else None,
        'status_token': batch.status.token if batch.status else None,
        'status_color': batch.status.color if batch.status else None,
        'created_date': timezone.localdate(batch.created_at) if batch.created_at else None,
      } for batch in batches
    ]
    PERIOD_MONTHS_MAP = {
        'trimestral': 90,
        'semestral': 180,
        'bimestral': 60,
        'quadrimestral': 120,
        'anual': 360,
        'mensual': 30,
    }
    
    try:
      biller = effective_route(mod_contract.supply_point_default).biller
    except Exception as e:
      biller = None
    
    billing_period_serialized = {
      'limit': reading_estimate_limit_percentage,
      'period_name': biller.period_type if biller else None,
      'period_days': PERIOD_MONTHS_MAP[biller.period_type] if biller else None,
    }
    
    meter_last_reading = None
    if mod_supply_point.meter:
        meter_last_reading = Reading.objects.filter(meter=mod_supply_point.meter, is_active=True).order_by('-reading_date').first()
    meter_last_reading_val = meter_last_reading.reading_value if meter_last_reading else None
    
    termination_reading = None
    
    try:
      termination = ContractTerminationRequest.objects.filter(
        contract__id=contract_id,
        is_active=True
        ).exclude(
        status__token=termination_cancelled_status_token
      ).order_by('-created_at').first()
    except Exception as e:
      termination = None
      print("error getting termination reading", e)
      
    if termination:
      termination_readings = termination.readings.filter(
        is_active=True,
        is_control=False,
        is_close=False,
        is_initial=False,
        contract__id=contract_id,
        supply_point__id=supply_point_id,
      ).distinct()
      latest_termination_reading = termination_readings.order_by('-reading_date').first()
      latest_reading = readings.first()  # already ordered by -reading_date
      if latest_termination_reading and latest_reading and latest_termination_reading.id == latest_reading.id:
        termination_reading = latest_termination_reading.id
      
    
        
    return Response({
      'readings': serialized_readings,
      'meters': serialized_meters,
      'batches': batches_serialized,
      'pending_batch_id': pending_batch.id if pending_batch else None,
      # El lot s'ha buscat per al comptador actual del punt: només val per a les seves lectures
      'pending_batch_meter_id': mod_supply_point.meter_id if pending_batch else None,
      'contracts': contracts_serialized,
      'period_data': billing_period_serialized,
      'contract_created_at': mod_contract.registration_date if mod_contract.registration_date else mod_contract.created_at,   #IN CASE OF INITIAL READING FOR NEW CONTRACT
      'meter_last_reading': meter_last_reading_val,  #IN CASE OF INITIAL READING FOR NEW CONTRACT
      'termination_reading': termination_reading,  #IN CASE OF TERMINATION READING ALLOW TO EDIT WITHOUT CHECKING BILLING PERIOD
      'status': 'ok'
    })
  
  @action(detail=False, methods=['post'], url_path='modified-readings')
  def modify_readings(self, request):
    readings_data = request.data.get('readings_data', None)
    readings_to_update = request.data.get('readings_to_update', None)
    readings_to_delete = request.data.get('readings_to_delete', None)
    
    if readings_to_delete and not request.user.has_perm('billing.delete_reading'):
        return Response({'error': 'No tens permisos per esborrar lectures'}, status=status.HTTP_403_FORBIDDEN)
    response = modify_existing_readings(readings_data, readings_to_update, readings_to_delete, user=request.user)
    return response
  
  @action(detail=True, methods=['get'], url_path='add-to-communication-process')
  def add_to_communication_process(self, request, pk=None):
    reading = self.get_object()
    user = request.user
    
    reading = add_reading_to_communication_process(reading, user)
    serialized_reading = ReadingByBatchMinimalSerializer(reading).data
    return Response({
      'reading': serialized_reading,
      'status': 'ok'
    })
    
  
  @action(detail=False, methods=['post'], url_path='recalculate-estimated')
  def recalculate_estimated(self, request):
    reading_ids = request.data.get('reading_ids', [])
    if not reading_ids:
      return Response({'error': 'reading_ids is required'}, status=status.HTTP_400_BAD_REQUEST)

    updated_readings = recalculate_estimated_readings(reading_ids)
    return Response({
      'readings': ReadingMinimalSerializer(updated_readings, many=True).data,
      'updated_count': len(updated_readings),
      'status': 'ok'
    })

  @action(detail=False, methods=['post'], url_path='leak-estimate')
  def leak_estimate(self, request):
    """
    Proposta de consum habitual i de fuita per a una lectura, a partir del consum
    dels darrers anys. No desa res: els valors es poden editar abans de guardar.
    """
    contract_id = request.data.get('contract_id')
    supply_point_id = request.data.get('supply_point_id')
    reading_date = request.data.get('reading_date')
    consumption_days = request.data.get('consumption_days')
    consumption = request.data.get('consumption')
    statistic = request.data.get('statistic') or None
    years = request.data.get('years') or None

    try:
      reading_date = datetime.datetime.strptime(str(reading_date)[:10], '%Y-%m-%d').date()
      consumption_days = int(consumption_days)
      consumption = Decimal(str(consumption))
      years = int(years) if years is not None else None
      contract_id = int(contract_id)
      supply_point_id = int(supply_point_id) if supply_point_id else None
    except (TypeError, ValueError, InvalidOperation):
      return Response({'error': _('Dades de la lectura no vàlides')}, status=status.HTTP_400_BAD_REQUEST)

    if (
      not 0 < consumption_days <= LEAK_ESTIMATE_MAX_YEARS * 366
      or not consumption.is_finite() or consumption <= 0
      or (years is not None and not 1 <= years <= LEAK_ESTIMATE_MAX_YEARS)
    ):
      return Response({'error': _('Dades de la lectura no vàlides')}, status=status.HTTP_400_BAD_REQUEST)
    if statistic and statistic not in LEAK_ESTIMATE_STATISTIC_CHOICES:
      return Response(
        {'error': f'Estadistic invalid "{statistic}". Opcions: {", ".join(LEAK_ESTIMATE_STATISTIC_CHOICES)}'},
        status=status.HTTP_400_BAD_REQUEST,
      )

    contract = Contract.objects.filter(id=contract_id).first()
    if not contract:
      return Response({'error': _('Contracte no trobat')}, status=status.HTTP_404_NOT_FOUND)
    supply_point = None
    if supply_point_id:
      supply_point = SupplyPoint.objects.filter(id=supply_point_id).first()
      if not supply_point:
        return Response({'error': _('Punt de subministrament no trobat')}, status=status.HTTP_404_NOT_FOUND)

    try:
      estimate = get_leak_estimate(
        contract, supply_point, reading_date, consumption_days, consumption,
        years_back=years, statistic=statistic,
      )
    except (OverflowError, ValueError):
      return Response({'error': _('Dades de la lectura no vàlides')}, status=status.HTTP_400_BAD_REQUEST)
    if estimate is None:
      return Response({'error': _("No hi ha prou historial de lectures per calcular el consum habitual")},
                      status=status.HTTP_422_UNPROCESSABLE_ENTITY)
    return Response(estimate)

  @action(detail=False, methods=['post'], url_path='check-allow-period')
  def check_allow_ny_period(self, request):
      previous_reading_id = request.data.get('previous_reading_id', None)
      reading_date = request.data.get('reading_date', None)
      supply_point = request.data.get('supply_point', None)
      contract = request.data.get('contract', None)
      is_control = request.data.get('is_control', None)
      meter = request.data.get('meter', None)
      
      if is_control:
        return Response({'allow': True}, status=status.HTTP_200_OK)
      
      if isinstance(supply_point, int):
        supply_point = SupplyPoint.objects.get(id=supply_point)
      
      reading_date_date = datetime.datetime.strptime(reading_date, '%Y-%m-%d').date()
      
      previous_reading = None
      if previous_reading_id:
          previous_reading = Reading.objects.filter(id=previous_reading_id).first()
      
      if not previous_reading or previous_reading.reading_date > reading_date_date:
          previous_reading = Reading.objects.filter(
              supply_point=supply_point,
              meter=meter,
              contract=contract,
              reading_value__isnull=False,
              reading_date__lt=reading_date_date).exclude(is_control=True).order_by('-reading_date').first()
          if not previous_reading:
            previous_reading = Reading.objects.filter(
                supply_point=supply_point,
                meter=meter,
                reading_value__isnull=False,
                reading_date__lt=reading_date_date).exclude(is_control=True).order_by('-reading_date').first()
          
      print("meter", meter)
      print("reading_date", reading_date_date)
      
      allow_by_period = check_billing_period(reading_date_date, supply_point, meter, contract, previous_reading)
      
      
      return Response({'allow': allow_by_period}, status=status.HTTP_200_OK)
    
    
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
          group_permissions = PermissionManager.get_model_group_permissions(group, 'reading')
          return Response(group_permissions, status=status.HTTP_200_OK)
      permissions = PermissionManager.get_model_permissions(request.user, 'reading', 'billing')
      return Response(permissions, status=status.HTTP_200_OK)
      
  def get_permissions(self):
      if self.action == 'permissions':
          return [IsAuthenticated()]
      return super().get_permissions()

class ReadingDetailViewSet(viewsets.ModelViewSet):
  """
  API endpoint that allows reading batches to be viewed or edited.
  """
  queryset = Reading.objects.all().filter(is_active=True).order_by('-reading_date')
  permission_classes = [IsAuthenticated, ReadingModelPermission]
  filter_backends = [DjangoFilterBackend, OrderingFilter, SearchFilter]
  filterset_class = ReadingFilter
  search_fields = ['token']
  ordering_fields = ['token']
  
  def filter_queryset(self, queryset):
    queryset = super().filter_queryset(queryset)
    if queryset.ordered:
        ordering = list(queryset.query.order_by)
        if 'contract__token' not in ordering and '-contract__token' not in ordering:
            ordering.append('contract__token')
        if 'id' not in ordering and '-id' not in ordering:
            ordering.append('id')
        return queryset.order_by(*ordering)
    return queryset.order_by('-reading_date', 'contract__token', 'id')
  
  def get_serializer_class(self):
    
    return ReadingDetailSerializer
  
  def get_serializer_context(self):
    context = super().get_serializer_context()
    context['request'] = self.request
    return context
