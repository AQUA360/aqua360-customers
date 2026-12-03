"""
Progrés d'un lot de lectura per posició de ruta, per al mapa del lot.

Per a cada posició amb algun comptador per llegir (el mateix criteri que la
LecturApp: punt actiu, comptador amb estat i que encaixa amb el mode del lot),
quants comptadors té i quants ja tenen lectura en aquest lot.
"""
from django.db.models import F

from billing.models import Reading
from coredata.models import ConfigProject
from service.models import RoutePosition, SupplyPoint
from service.serializers.route_serializer import position_address
from service.utils.route_scope import routes_supply_points_q

STATUS_DONE = 'done'
STATUS_PARTIAL = 'partial'
STATUS_PENDING = 'pending'


def _position_status(num_meters, num_readings):
    if num_readings >= num_meters:
        return STATUS_DONE
    return STATUS_PARTIAL if num_readings else STATUS_PENDING


def _readable_meters_by_position(reading_batch, routes):
    """{posició: {comptadors per llegir}} de les rutes del lot."""
    # Import tardà: lecturapp importa billing
    from lecturapp.serializers import readable_supply_points_for_mode

    context = {
        'include_telecontrol': reading_batch.include_telecontrol,
        'include_manual': reading_batch.include_manual,
    }
    readable = readable_supply_points_for_mode(
        SupplyPoint.objects.filter(routes_supply_points_q(routes)), context,
    ).values_list('route_position_id', 'meter_id')
    meters_by_position = {}
    for position_id, meter_id in readable:
        meters_by_position.setdefault(position_id, set()).add(meter_id)
    return meters_by_position


def _grouped_meters_by_position(reading_batch, routes):
    """{posició: {comptadors per llegir}} tal com es descarrega a l'app (v2):
    les bateries repartides es compten a la posició on s'agrupen."""
    # Import tardà: lecturapp importa billing
    from lecturapp.serializers_v2 import batch_positions_by_route, readable_meter_ids

    context = {
        'include_telecontrol': reading_batch.include_telecontrol,
        'include_manual': reading_batch.include_manual,
        'token_meter_status_no_meter': ConfigProject.objects.filter(
            token='token_meter_status_no_meter').values_list('value', flat=True).first(),
        '_config_cache': {},
    }
    return {
        position.id: readable_meter_ids(position, context)
        for positions in batch_positions_by_route(routes, context).values() for position in positions
    }


def _read_meter_ids(reading_batch, meter_ids):
    """Comptadors amb lectura en aquest lot (només les lectures originals: les
    còpies són la mateixa lectura per a altres contractes). Compta com a
    llegida una lectura amb valor o amb alerta, com l'app i batch_updates_service."""
    return set(
        Reading.objects.filter(
            batch=reading_batch, copied_from__isnull=True, is_control=False, meter_id__in=meter_ids,
        ).exclude(reading_value__isnull=True, reader_alert__isnull=True).values_list('meter_id', flat=True)
    )


def reading_batch_meter_counts(reading_batch):
    """(comptadors per llegir, comptadors llegits) del lot: els de les seves
    rutes o, si no en té, els fixats al lot. None si no té ni rutes ni
    comptadors fixats (no se'n pot saber el total)."""
    routes = list(reading_batch.routes.all())
    if routes:
        meters_by_position = _readable_meters_by_position(reading_batch, routes)
        meter_ids = set().union(*meters_by_position.values()) if meters_by_position else set()
    else:
        meter_ids = set(reading_batch.fix_meters.values_list('id', flat=True))
        if not meter_ids:
            return None
    return len(meter_ids), len(_read_meter_ids(reading_batch, meter_ids))


def reading_batch_positions_progress(reading_batch):
    """Rutes del lot, en ordre, amb les seves posicions (només les que tenen
    coordenades es poden dibuixar) i l'estat de lectura de cadascuna."""
    routes = list(reading_batch.routes.order_by('name', 'id'))
    meters_by_position = _grouped_meters_by_position(reading_batch, routes)
    all_meter_ids = set().union(*meters_by_position.values()) if meters_by_position else set()
    read_meter_ids = _read_meter_ids(reading_batch, all_meter_ids)

    positions = (
        RoutePosition.objects.filter(id__in=meters_by_position.keys())
        .select_related('address_street', 'address_street_number__number_type', 'address_city')
        .order_by(F('position').asc(nulls_last=True), 'id')
    )
    by_route = {route.id: [] for route in routes}
    without_coordinates = {route.id: 0 for route in routes}
    totals = {STATUS_DONE: 0, STATUS_PARTIAL: 0, STATUS_PENDING: 0}
    for position in positions:
        meter_ids = meters_by_position[position.id]
        num_readings = len(meter_ids & read_meter_ids)
        status = _position_status(len(meter_ids), num_readings)
        totals[status] += 1
        if position.route_id not in by_route:
            continue
        # 0,0 és un valor per defecte, no una coordenada
        if position.latitude is None or position.longitude is None or (
                position.latitude == 0 and position.longitude == 0):
            without_coordinates[position.route_id] += 1
            continue
        by_route[position.route_id].append({
            'id': position.id,
            'token': position.token,
            'position': position.position,
            'latitude': position.latitude,
            'longitude': position.longitude,
            'address': position_address(position),
            'num_meters': len(meter_ids),
            'num_readings': num_readings,
            'status': status,
        })

    return {
        'routes': [
            {
                'id': route.id,
                'name': route.name,
                'token': route.token,
                'positions': by_route[route.id],
                'without_coordinates': without_coordinates[route.id],
            }
            for route in routes
        ],
        'totals': totals,
    }
