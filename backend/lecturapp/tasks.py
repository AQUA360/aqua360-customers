import logging
import random
from celery import shared_task
from celery_progress.backend import ProgressRecorder
from django.shortcuts import get_object_or_404
from django.db.models import Prefetch, Q, Count

from billing.models import ReadingBatch, Reading
from service.models import SupplyPoint
from service.utils.route_scope import effective_route_position, effective_route_select_related, routes_supply_points_q
from coredata.models import ConfigProject
from .serializers import RouteAppDetailSerializer, MeterAppSerializer, active_supply_point_q, preload_meter_data, readable_supply_points_for_mode
from .serializers_v2 import (
    RouteAppDetailV2Serializer, batch_ordered_positions, fix_meters_positions, group_split_clusters,
    prefill_position_entries,
)

logger = logging.getLogger(__name__)

# Marca dels resultats d'aquesta tasca: la vista d'estat només retorna resultats que la
# porten, perquè l'app no pugui llegir per aquí els resultats d'altres tasques de Celery.
LECTURAPP_ROUTES_TASK_KIND = 'lecturapp_routes_detailed'


def meter_included_for_batch(meter, include_telecontrol, include_manual):
    """Telecontrol is remote reading that is not forced back to manual."""
    is_telecontrol = bool(getattr(meter, 'has_remote_reading', False)) and not bool(getattr(meter, 'force_manual_reading', False))
    if not include_telecontrol:
        return not is_telecontrol
    if not include_manual:
        return is_telecontrol
    return True


@shared_task(bind=True)
def process_reading_batch_routes_detailed(self, reading_batch_id, include_disabled_meters=False, api_version=1):
    """
    Process reading batch routes detailed data in background with progress tracking
    """
    progress_recorder = ProgressRecorder(self)
    
    try:
        progress_recorder.set_progress(0, 100, "Starting data processing...")
        
        reading_batch = get_object_or_404(ReadingBatch, id=reading_batch_id)
        activate_token = ConfigProject.objects.get(token='supply_point_status_activate_token').value
        token_meter_status_no_meter = ConfigProject.objects.get(token='token_meter_status_no_meter').value
        
        progress_recorder.set_progress(5, 100, "Fetching routes and optimizing queries...")
        
        include_telecontrol = reading_batch.include_telecontrol
        include_manual = reading_batch.include_manual
        exclude_telecontrol = not include_telecontrol
        exclude_manual = not include_manual
        
        # Check if routes exist
        routes = reading_batch.routes.all()
        num_fix_meters = reading_batch.fix_meters.count()
        
        # Pre-fetch batch readings to avoid N+1 queries
        progress_recorder.set_progress(10, 100, "Fetching batch readings...")
        
        # Només les lectures originals: les còpies (copied_from) són la mateixa
        # lectura per a la resta de contractes del comptador. Ni les de control ni
        # les buides (sense valor ni alerta), com a reading_batch_updates
        batch_readings = Reading.objects.filter(
            batch=reading_batch_id, copied_from__isnull=True, is_control=False,
        ).exclude(
            meter__sub_meters__status__token=token_meter_status_no_meter
        ).exclude(reading_value__isnull=True, reader_alert__isnull=True).select_related(
            'meter', 'reader_alert').order_by('id')
        if not include_telecontrol:
            batch_readings = batch_readings.filter(
                Q(meter__has_remote_reading=False) | Q(meter__force_manual_reading=True)
            )
        elif not include_manual:
            batch_readings = batch_readings.filter(
                meter__has_remote_reading=True, meter__force_manual_reading=False
            )
            
        
        # Una lectura per comptador (la primera, si n'hi hagués més d'una)
        batch_readings_by_meter = {}
        for reading in batch_readings:
            if reading.meter_id:
                batch_readings_by_meter.setdefault(reading.meter_id, reading)

        if api_version == 2:
            return _routes_detailed_v2(
                progress_recorder, reading_batch, routes, num_fix_meters, batch_readings_by_meter,
                include_disabled_meters, token_meter_status_no_meter,
            )

        # Handle fix_meters case (when no routes exist)
        if not routes and num_fix_meters > 0:
            progress_recorder.set_progress(15, 100, "Processing fix meters...")
            
            # Prefetch fix_meters with related data (no sub_meters)
            fix_meters = reading_batch.fix_meters.prefetch_related(
                Prefetch(
                    'supply_points',
                    queryset=SupplyPoint.objects.select_related(*effective_route_select_related()),
                ),
                Prefetch(
                    'supply_points__property__supply_points',
                    queryset=SupplyPoint.objects.filter(status__token=activate_token).select_related(
                        'meter', 'status', 'address', 'placement', 'cluster_nozzle__cluster'
                    ).prefetch_related(
                        'contracts',
                        'meter__supply_points__contracts__holder',
                        'meter__supply_points__address',
                        'meter__supply_points__placement',
                        'meter__supply_points__cluster_nozzle',
                        'meter__supply_points__cluster_nozzle__cluster',
                    )
                ),
            )
            
            # Count distinct properties
            num_properties = reading_batch.fix_meters.aggregate(
                total=Count('supply_points__property', distinct=True)
            )['total'] or 0
            
            # Total meters is simply the count of fix_meters
            total_meters = num_fix_meters
            
            # Create context for serialization with progress tracking
            context = {
                'reading_batch_id': reading_batch_id,
                'batch_readings': batch_readings,
                'batch_readings_by_meter': batch_readings_by_meter,
                'exclude_telecontrol': exclude_telecontrol,
                'exclude_manual': exclude_manual,
                'total_meters': total_meters,
                'month': reading_batch.created_at.month,
                'include_telecontrol': include_telecontrol,
                'include_manual': include_manual,
                'progress_recorder': progress_recorder,
                'seen_meter_ids': set(),
                'serialized_meters_cache': {}
            }
            
            progress_recorder.set_progress(20, 100, "Building positions from fix meters...")
            
            # Build positions dictionary to avoid duplicates
            # Key: position_id, Value: position data with properties
            # For each property, track which meters from fix_meters belong to it
            positions_dict = {}
            # Track meters per property: {property_id: [meter1, meter2, ...]}
            property_meters = {}
            
            # First pass: collect meters per property (only main meters, no sub_meters).
            # Clau (posició efectiva, finca): una finca pot tenir punts a posicions diferents.
            for meter in fix_meters:
                sp = meter.supply_points.first()
                if not sp or not sp.property:
                    continue
                
                property_obj = sp.property
                position = effective_route_position(sp)
                property_key = (position.id if position else None, property_obj.id)
                if property_key not in property_meters:
                    property_meters[property_key] = []
                
                # Add main meter if status is valid (ignore sub_meters)
                if meter.status and meter.status.token not in [token_meter_status_no_meter, '-1']:
                    if meter_included_for_batch(meter, include_telecontrol, include_manual):
                        property_meters[property_key].append(meter)
            
            # Second pass: build positions and properties with only fix_meters
            for meter in fix_meters:
                sp = meter.supply_points.first()
                if not sp or not sp.property:
                    continue
                
                property_obj = sp.property
                position = effective_route_position(sp)
                
                if not position:
                    continue
                
                # Check if position already exists
                if position.id not in positions_dict:
                    # Create position base data
                    positions_dict[position.id] = {
                        'id': position.id,
                        'token': position.token,
                        'position': position.position,
                        'reader_observation': position.reader_observation,
                        'notebook': position.notebook,
                        'properties': []
                    }
                
                # Check if property already exists in this position
                existing_property = next((prop for prop in positions_dict[position.id]['properties'] if prop['id'] == property_obj.id), None)
                
                if not existing_property:
                    # Get meters for this property (only from fix_meters)
                    meters_for_property = property_meters.get((position.id, property_obj.id), [])
                    
                    # Build property data manually
                    property_data = {
                        'id': property_obj.id,
                        'created_at': property_obj.created_at.isoformat() if property_obj.created_at else None,
                        'updated_at': property_obj.updated_at.isoformat() if property_obj.updated_at else None,
                        'token': property_obj.token,
                        'name': property_obj.name,
                        'cadastral': property_obj.cadastral,
                        'is_active': property_obj.is_active,
                        'latitude': property_obj.latitude if property_obj.latitude else 0,
                        'longitude': property_obj.longitude if property_obj.longitude else 0,
                        'address_complete': str(property_obj.address_street) + ' ' + str(property_obj.address_street_number),
                        'num_meters': len(meters_for_property),
                        'num_readings': sum(1 for m in meters_for_property if m.id in batch_readings_by_meter),
                        'route_position': position.id if position else None,
                        'address_street': property_obj.address_street_id,
                        'address_street_number': property_obj.address_street_number_id,
                        'address_postal_code': property_obj.address_postal_code_id,
                        'address_city': property_obj.address_city_id,
                        'reading_observation': position.reader_observation if position else None,
                    }
                    
                    # Serialize only the meters from fix_meters for this property
                    if meters_for_property:
                        meter_serializer = MeterAppSerializer(meters_for_property, many=True, context=context)
                        property_data['meters'] = meter_serializer.data
                    else:
                        property_data['meters'] = []
                    
                    positions_dict[position.id]['properties'].append(property_data)
            
            # Convert positions dict to list
            final_positions = list(positions_dict.values())
            
            progress_recorder.set_progress(95, 100, "Finalizing data...")
            
            id = random.randint(100000, 999999)
            
            # Build the route data structure
            serialized_data = [{
                'id': id,
                'token': f'CR-{id}',
                'name': 'Ruta correctiva',
                'positions': final_positions,
                'num_properties': num_properties,
                'num_meters': reading_batch.fix_meters.count(),
            }]
            
            progress_recorder.set_progress(100, 100, "Processing completed")
            
            return {
                'kind': LECTURAPP_ROUTES_TASK_KIND,
                'status': 'completed',
                'data': serialized_data,
                'message': f'Successfully processed fix meters route with {len(final_positions)} positions'
            }
        
        # Original routes case
        # Optimize queries with prefetch_related and select_related (only active supply points)
        
        # REMOVED FILTER BY ACTIVE STATUS
        routes = routes.select_related('route_zone')
        
        progress_recorder.set_progress(20, 100, "Preparing data context...")
        
        # Build a global distinct set of meters to avoid double-counting across routes/positions.
        # Punts amb ruta efectiva a les rutes del lot (posició pròpia o, si no en té, la de la finca)
        route_supply_points = SupplyPoint.objects.filter(
            routes_supply_points_q(routes), meter__isnull=False
        ).filter(active_supply_point_q(activate_token)).select_related('meter__status').prefetch_related('meter__sub_meters__status')
        distinct_meter_ids = set()
        
        for sp in route_supply_points:
            meter = sp.meter
            # Main meter filters
            if getattr(meter, 'status', None) and getattr(meter.status, 'token', None) != '-1' and getattr(meter.status, 'token', None) != token_meter_status_no_meter:
                if meter_included_for_batch(meter, include_telecontrol, include_manual):
                    distinct_meter_ids.add(meter.id)
            # Sub-meters
            for sub_meter in meter.sub_meters.all():
                if getattr(sub_meter, 'status', None) and getattr(sub_meter.status, 'token', None) != '-1' and getattr(sub_meter.status, 'token', None) != token_meter_status_no_meter:
                    if meter_included_for_batch(sub_meter, include_telecontrol, include_manual):
                        distinct_meter_ids.add(sub_meter.id)
        
        total_meters = len(distinct_meter_ids)
        print("total_meters: ", total_meters)
        print("\n\n\n")
        
        # Create a context with pre-fetched data
        context = {
            'reading_batch_id': reading_batch_id,
            'batch_readings': batch_readings,
            'batch_readings_by_meter': batch_readings_by_meter,
            'exclude_telecontrol': exclude_telecontrol,
            'exclude_manual': exclude_manual,
            'include_telecontrol': include_telecontrol,
            'include_manual': include_manual,
            'total_meters': total_meters,
            'month': reading_batch.created_at.month,
            'include_disabled_meters': include_disabled_meters,
            # Memòries compartides entre posicions (el context es copia per posició)
            '_config_cache': {},
            '_meter_entries_cache': {},
        }
        
        progress_recorder.set_progress(30, 100, "Serializing data...")
        
        context["progress_recorder"] = progress_recorder
        # Track which meters have already been serialized to avoid over-incrementing progress
        context["seen_meter_ids"] = set()
        # Cache of serialized meters to avoid redundant serialization
        context["serialized_meters_cache"] = {}
        
        serializer = RouteAppDetailSerializer(routes, many=True, context=context)
        serialized_data = serializer.data
        
        progress_recorder.set_progress(100, 100, "Processing completed")
        
        return {
            'kind': LECTURAPP_ROUTES_TASK_KIND,
            'status': 'completed',
            'data': serialized_data,
            'message': f'Successfully processed {len(serialized_data)} routes'
        }
        
    except Exception as e:
        logger.exception("Lecturapp: error preparant les rutes del lot %s", reading_batch_id)
        progress_recorder.set_progress(0, 100, "Error")

        return {
            'kind': LECTURAPP_ROUTES_TASK_KIND,
            'status': 'error',
            'message': 'Error processing reading batch routes',
        } 


def _routes_detailed_v2(progress_recorder, reading_batch, routes, num_fix_meters, batch_readings_by_meter,
                        include_disabled_meters, token_meter_status_no_meter):
    """Versió 2 de l'app: ruta → posicions → comptadors (sense finques)."""
    context = {
        'reading_batch_id': reading_batch.id,
        'batch_readings_by_meter': batch_readings_by_meter,
        'include_telecontrol': reading_batch.include_telecontrol,
        'include_manual': reading_batch.include_manual,
        'include_disabled_meters': include_disabled_meters,
        'token_meter_status_no_meter': token_meter_status_no_meter,
        'month': reading_batch.created_at.month,
        '_config_cache': {},
        'batch_route_ids': set(routes.values_list('id', flat=True)),
    }
    # Progrés per comptador serialitzat (MeterAppSerializer el va actualitzant)
    if not routes and num_fix_meters > 0:
        total_meters = num_fix_meters
        readable_supply_points = SupplyPoint.objects.filter(
            meter__in=reading_batch.fix_meters.all(), route_position__isnull=False)
    else:
        readable_supply_points = readable_supply_points_for_mode(
            SupplyPoint.objects.filter(routes_supply_points_q(routes)), context,
        )
        total_meters = readable_supply_points.values('meter').distinct().count()
    progress_recorder.set_progress(20, 100, "Loading contracts and readings...")
    # Contractes, consums i últimes lectures en bloc, no comptador a comptador
    preload_meter_data(readable_supply_points, context)
    context.update({
        'progress_recorder': progress_recorder,
        'seen_meter_ids': set(),
        'total_meters': total_meters,
    })
    progress_recorder.set_progress(30, 100, "Serializing data...")
    if not routes and num_fix_meters > 0:
        positions = fix_meters_positions(reading_batch, context)
        route_id = random.randint(100000, 999999)
        data = [{
            'id': route_id,
            'token': f'CR-{route_id}',
            'name': 'Ruta correctiva',
            'positions': positions,
        }]
    else:
        routes = routes.order_by('name', 'id')
        # Totes les posicions del lot alhora, per agrupar les bateries repartides
        positions = batch_ordered_positions(routes, context)
        prefill_position_entries(positions, context)
        group_split_clusters(positions, context)
        data = RouteAppDetailV2Serializer(routes, many=True, context=context).data
    progress_recorder.set_progress(100, 100, "Processing completed")
    return {
        'kind': LECTURAPP_ROUTES_TASK_KIND,
        'status': 'completed',
        'data': data,
        'message': f'Successfully processed {len(data)} routes',
    }
