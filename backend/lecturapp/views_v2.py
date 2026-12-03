"""
Versió 2 de la LecturApp (/lecturapp/v2/...): la ruta es descarrega per
posicions, amb els comptadors directament a cada posició. La versió 1
(views.py, per finques) continua igual per a les apps que no s'han actualitzat.

Les lectures es continuen pujant per sync-readings (va per comptador, igual a
les dues versions).
"""
import json
import logging
import random

from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone

from billing.models import Reading
from coredata.models import ConfigProject
from service.models import Cluster, RoutePosition

from .cluster_views import _serialize_cluster
from .decorators import lecturapp_auth_required
from .serializers_v2 import (
    RouteAppPreviewV2Serializer, ROUTE_PREVIEW_POSITIONS, batch_positions_by_route, fix_meters_positions,
)
from .tasks import process_reading_batch_routes_detailed
from .utils import batch_updates_service
from .utils.batch_scope_service import get_open_reading_batch, open_reading_batches, position_in_open_batch

logger = logging.getLogger(__name__)


def _batch_context(reading_batch):
    no_meter = ConfigProject.objects.filter(token='token_meter_status_no_meter').values_list('value', flat=True).first()
    return {
        'reading_batch_id': reading_batch.id,
        'include_telecontrol': reading_batch.include_telecontrol,
        'include_manual': reading_batch.include_manual,
        'token_meter_status_no_meter': no_meter,
        'batch_read_meter_ids': set(
            # Només lectures originals amb valor o alerta (el criteri de batch_updates_service)
            Reading.objects.filter(
                batch=reading_batch, copied_from__isnull=True, is_control=False, meter__isnull=False,
            )
            .exclude(reading_value__isnull=True, reader_alert__isnull=True)
            .values_list('meter_id', flat=True)
        ),
        '_config_cache': {},
    }


@lecturapp_auth_required
def reading_batch_routes(request, reading_batch_id):
    """Vista prèvia del lot: per ruta, recomptes i les primeres posicions (sense comptadors)."""
    reading_batch = get_object_or_404(open_reading_batches(), id=reading_batch_id)
    context = _batch_context(reading_batch)
    routes = reading_batch.routes.all().order_by('name', 'id')

    if not routes.exists() and reading_batch.fix_meters.exists():
        all_positions = fix_meters_positions(reading_batch, context, with_meters=False)
        data = [{
            'id': random.randint(100000, 999999),
            'name': 'Ruta correctiva',
            'token': None,
            'num_positions': len(all_positions),
            'num_meters': sum(position['num_meters'] for position in all_positions),
            'positions': all_positions[:ROUTE_PREVIEW_POSITIONS],
        }]
    else:
        context['_positions_by_route'] = batch_positions_by_route(routes, context)
        data = RouteAppPreviewV2Serializer(routes, many=True, context=context).data
    return JsonResponse(data, safe=False)


@lecturapp_auth_required
def reading_batch_routes_detailed(request, reading_batch_id):
    """Descàrrega del lot en segon pla. L'estat i el resultat es demanen al
    mateix endpoint que la versió 1 (reading-batch/routes/detailed/status/<task_id>/)."""
    include_disabled_meters = request.GET.get('include_disabled_meters') in ('1', 'true')
    if not get_open_reading_batch(reading_batch_id):
        return JsonResponse({'error': 'Reading batch not found'}, status=404)
    task = process_reading_batch_routes_detailed.delay(
        reading_batch_id, include_disabled_meters=include_disabled_meters, api_version=2)
    return JsonResponse({
        'status': 'processing',
        'message': 'Data processing started.',
        'task_id': task.id,
    }, status=202)


@lecturapp_auth_required
def position_clusters(request, position_id):
    """GET: bateries dels punts de la posició, amb les seves dades i la llista
    de fotos (sense imatges). Les fotos es demanen com a la versió 1."""
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    if not position_in_open_batch(position_id):
        return JsonResponse({'error': 'Position not found'}, status=404)
    clusters = Cluster.objects.filter(
        is_active=True, nozzles__supply_points__route_position_id=position_id,
    ).distinct().select_related(
        'status', 'address_street', 'address_street_number', 'address_city',
    ).prefetch_related('nozzles').order_by('token', 'id')
    return JsonResponse({'results': [_serialize_cluster(cluster) for cluster in clusters]})


@lecturapp_auth_required
def position_observation(request, position_id):
    """PATCH: desa l'observació per al lector de la posició i/o la ubicació
    GPS presa pel lector. No accepta cap altre camp, perquè una app amb dades
    velles no pugui tornar a escriure el número o l'Ident. d'una posició que
    s'ha desplaçat. La ubicació només s'aplica si la posició no en té (no
    trepitja la que s'hagi posat des del Customers)."""
    if request.method != 'PATCH':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    if not position_in_open_batch(position_id):
        return JsonResponse({'error': 'Position not found'}, status=404)
    try:
        body = json.loads(request.body or b'{}')
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({'error': 'Invalid JSON'}, status=400)
    has_observation = isinstance(body, dict) and 'reader_observation' in body
    has_location = isinstance(body, dict) and ('latitude' in body or 'longitude' in body)
    if not has_observation and not has_location:
        return JsonResponse({'error': 'reader_observation or latitude/longitude is required'}, status=400)

    observation = body.get('reader_observation') if has_observation else None
    if has_observation and observation is not None and not isinstance(observation, str):
        return JsonResponse({'error': 'reader_observation must be a string or null'}, status=400)

    location = None
    if has_location:
        latitude, longitude = body.get('latitude'), body.get('longitude')
        valid = all(
            isinstance(value, (int, float)) and not isinstance(value, bool) for value in (latitude, longitude)
        ) and -90 <= latitude <= 90 and -180 <= longitude <= 180 and not (latitude == 0 and longitude == 0)
        if not valid:
            return JsonResponse({'error': 'latitude and longitude must be valid coordinates'}, status=400)
        location = (float(latitude), float(longitude))

    position = get_object_or_404(RoutePosition, id=position_id)
    if has_observation:
        position.reader_observation = observation
        position.save(update_fields=['reader_observation', 'updated_at'])
    location_applied = False
    if location:
        # Escriptura condicional: només si encara no té ubicació en el moment
        # d'escriure (una altra petició o el Customers la poden haver posat
        # mentrestant). No en té si li falta algun dels dos valors o si és 0,0
        # (valor per defecte, no una coordenada); (0, 2) sí que és una ubicació
        location_applied = bool(
            RoutePosition.objects.filter(id=position.id)
            .filter(Q(latitude__isnull=True) | Q(longitude__isnull=True) | Q(latitude=0, longitude=0))
            .update(latitude=location[0], longitude=location[1], updated_at=timezone.now())
        )
        position.refresh_from_db(fields=['latitude', 'longitude'])
    return JsonResponse({
        'id': position.id,
        'reader_observation': position.reader_observation,
        'latitude': position.latitude,
        'longitude': position.longitude,
        'location_applied': location_applied,
    })


@lecturapp_auth_required
def reading_batch_updates(request, reading_batch_id):
    """GET: estat actual de les lectures, l'estat dels comptadors i les
    observacions d'un lot assignat (vegeu utils/batch_updates_service.py).
    Amb ?version=<el darrer rebut>, si no ha canviat res només torna
    {"changed": false}; si ha canviat, només el que és diferent d'aquella
    versió ("partial": true) o, si ja no es recorda, l'estat sencer."""
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    reading_batch = get_object_or_404(open_reading_batches(), id=reading_batch_id)
    return JsonResponse(batch_updates_service.reading_batch_updates_response(
        reading_batch, _batch_context(reading_batch), request.GET.get('version') or None,
    ))
