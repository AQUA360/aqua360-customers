"""
Actualitzacions d'un lot ja assignat a la LecturApp.

Mentre té connexió, l'app demana de tant en tant l'estat dels camps que poden
canviar sense tocar l'estructura del lot:
- la lectura de cada comptador en aquest lot (feta des del Customers, una altra
  app o una importació),
- si el comptador encara es pot llegir (estat del comptador o del punt),
- les observacions del lector (del punt i de la posició).

Els canvis d'estructura (rutes, posicions o comptadors nous) no hi són: per
veure'ls cal tornar a assignar el lot.

Cada estat té un `version` (resum del contingut). Si l'app envia el mateix
`version`, no cal tornar-li res; si n'envia un d'anterior que encara és a la
cache, només se li tornen els comptadors i les posicions que han canviat des
d'aleshores; si no, l'estat sencer.
"""
import hashlib
import json

from django.core.cache import cache

from billing.models import Reading
from service.models import RoutePosition, SupplyPoint
from service.utils.route_scope import routes_supply_points_q

from lecturapp.serializers import supply_point_meter_entries


def _reading_data(reading):
    if reading is None:
        return None
    return {
        'id': reading.id,
        'value': float(reading.reading_value) if reading.reading_value is not None else None,
        'date': reading.reading_date.isoformat() if reading.reading_date else None,
        'reader_alert': {'id': reading.reader_alert_id, 'name': reading.reader_alert.name}
        if reading.reader_alert_id else None,
        'origin': reading.origin,
    }


def reading_batch_updates(reading_batch, context):
    """Estat actual dels comptadors i les posicions del lot (vegeu el mòdul)."""
    routes = list(reading_batch.routes.all())
    if routes:
        supply_points = SupplyPoint.objects.filter(routes_supply_points_q(routes), meter__isnull=False)
    else:
        supply_points = SupplyPoint.objects.filter(meter__in=reading_batch.fix_meters.all())
    supply_points = supply_points.select_related('meter__status', 'status').order_by('id')

    # Mateix criteri que la descàrrega: motiu pel qual no es pot llegir (None si es pot)
    entries = supply_point_meter_entries(list(supply_points), None, context)
    meter_ids = [meter.id for _, meter, _ in entries]

    readings = {}
    for reading in (
        # Només lectures originals i reals: ni còpies per a altres contractes, ni de
        # control, ni files sense valor ni alerta (no marquen el comptador com a llegit)
        Reading.objects.filter(
            batch=reading_batch, copied_from__isnull=True, is_control=False, meter_id__in=meter_ids,
        )
        .exclude(reading_value__isnull=True, reader_alert__isnull=True)
        .select_related('reader_alert').order_by('id')
    ):
        readings.setdefault(reading.meter_id, reading)

    meters = [
        {
            'id': meter.id,
            'readable': reason is None,
            'disabled_reason': reason,
            'reader_observation': supply_point.reader_observation or None,
            'reading': _reading_data(readings.get(meter.id)),
        }
        for supply_point, meter, reason in entries
    ]

    position_ids = {supply_point.route_position_id for supply_point, _, _ in entries if supply_point.route_position_id}
    positions = [
        {'id': position_id, 'reader_observation': observation or None}
        for position_id, observation in RoutePosition.objects.filter(id__in=position_ids)
        .order_by('id').values_list('id', 'reader_observation')
    ]

    data = {'meters': meters, 'positions': positions}
    version = hashlib.sha1(json.dumps(data, sort_keys=True).encode('utf-8')).hexdigest()
    return version, data


# Quant de temps es recorda cada versió enviada per poder-ne fer la diferència
VERSION_CACHE_SECONDS = 24 * 60 * 60


def _hash(item):
    return hashlib.sha1(json.dumps(item, sort_keys=True).encode('utf-8')).hexdigest()[:16]


def _item_hashes(data):
    """{'meters': {id: hash}, 'positions': {id: hash}}: el que cal recordar
    d'una versió per saber després què ha canviat (molt més petit que l'estat)."""
    return {key: {item['id']: _hash(item) for item in data[key]} for key in ('meters', 'positions')}


def _cache_key(reading_batch_id, version):
    return f'lecturapp:batch_updates:{reading_batch_id}:{version}'


def reading_batch_updates_response(reading_batch, context, known_version=None):
    """Resposta de l'endpoint d'actualitzacions: res si l'app ja té la versió
    actual, només el que ha canviat si coneixem la seva versió, o l'estat sencer."""
    version, data = reading_batch_updates(reading_batch, context)
    if known_version == version:
        return {'changed': False, 'version': version}

    hashes = _item_hashes(data)
    cache.set(_cache_key(reading_batch.id, version), hashes, VERSION_CACHE_SECONDS)

    previous = cache.get(_cache_key(reading_batch.id, known_version)) if known_version else None
    if previous is None:
        return {'changed': True, 'partial': False, 'version': version, **data}

    diff = {
        key: [item for item in data[key] if previous[key].get(item['id']) != hashes[key][item['id']]]
        for key in ('meters', 'positions')
    }
    return {'changed': True, 'partial': True, 'version': version, **diff}
