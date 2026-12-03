"""
Versió 2 de la LecturApp: la ruta es descarrega per posicions i cada posició
porta directament els comptadors dels seus punts de subministrament.

La finca ja no agrupa res: cada comptador porta la seva (o null) només com a
informació. La versió 1 (serializers.py, agrupada per finca) es manté tal com
és per a les apps que encara no s'han actualitzat.

Comptadors deshabilitats (només si l'app ho demana amb include_disabled_meters):
els altres comptadors de les bateries que hi ha a la posició (d'una altra ruta,
punts de baixa, inactius o sense comptador), perquè el lector vegi la bateria
sencera i sàpiga quins s'ha de saltar.
"""
from rest_framework import serializers

from service.models import Route, RoutePosition, SupplyPoint
from service.serializers.route_serializer import position_address

from .serializers import (
    DISABLED_OTHER_ROUTE,
    MeterAppSerializer,
    _meter_matches_mode,
    disabled_meter_data,
    route_readable_positions,
    supply_point_meter_entries,
)

ROUTE_PREVIEW_POSITIONS = 5

# Comptador d'un punt que és en una altra posició d'una ruta del mateix lot
DISABLED_OTHER_POSITION = 'other_position'

_SUPPLY_POINT_RELATED = (
    'meter__status', 'status', 'address', 'placement', 'cluster_nozzle__cluster',
    'route_position__route', 'property__address_street', 'property__address_street_number',
)


def _position_entries(own_points, cluster_points, context):
    """(punt, comptador, motiu) d'una posició: primer els seus punts i, després,
    els de les mateixes bateries que no hi són (motiu «d'una altra ruta» o el
    que toqui). Si un comptador és a tots dos llocs, mana el de la posició."""
    in_position_ids = {sp.id for sp in own_points}
    ordered = sorted(own_points, key=lambda sp: sp.id) + sorted(
        (sp for sp in cluster_points if sp.id not in in_position_ids), key=lambda sp: sp.id)
    return supply_point_meter_entries(ordered, in_position_ids, context)


def prefill_position_entries(positions, context):
    """Calcula d'una vegada els comptadors de totes les posicions donades (dues
    consultes en total en lloc de diverses per posició) i els desa al context."""
    cache = context.setdefault('_position_entries_cache', {})
    position_ids = [position.pk for position in positions if position.pk not in cache]
    if not position_ids:
        return
    own = list(SupplyPoint.objects.filter(route_position_id__in=position_ids).select_related(*_SUPPLY_POINT_RELATED))
    own_ids = {sp.id for sp in own}
    cluster_ids = {sp.cluster_nozzle.cluster_id for sp in own if sp.cluster_nozzle_id and sp.cluster_nozzle.cluster_id}
    siblings = list(
        SupplyPoint.objects.filter(cluster_nozzle__cluster_id__in=cluster_ids).exclude(id__in=own_ids)
        .select_related(*_SUPPLY_POINT_RELATED)
    ) if cluster_ids else []

    points_by_cluster = {}
    for sp in own + siblings:
        if sp.cluster_nozzle_id and sp.cluster_nozzle.cluster_id:
            points_by_cluster.setdefault(sp.cluster_nozzle.cluster_id, []).append(sp)
    own_by_position = {}
    for sp in own:
        own_by_position.setdefault(sp.route_position_id, []).append(sp)

    for position_id in position_ids:
        own_points = own_by_position.get(position_id, [])
        position_clusters = {sp.cluster_nozzle.cluster_id for sp in own_points
                             if sp.cluster_nozzle_id and sp.cluster_nozzle.cluster_id}
        cluster_points = [sp for cluster_id in position_clusters for sp in points_by_cluster[cluster_id]]
        cache[position_id] = _position_entries(own_points, cluster_points, context)


def _cluster_id(supply_point):
    nozzle = supply_point.cluster_nozzle if supply_point.cluster_nozzle_id else None
    return nozzle.cluster_id if nozzle else None


def group_split_clusters(positions, context):
    """Bateries repartides entre posicions del mateix lot (p. ex. dues
    posicions amb el mateix número): tots els seus comptadors llegibles es
    mostren junts a la posició que en té més (a igualtat, la primera del lot).
    A les altres posicions surten deshabilitats amb el motiu «es llegeix a una
    altra posició». `positions`, en l'ordre del lot, amb les entrades ja al
    context (prefill_position_entries)."""
    cache = context['_position_entries_cache']
    order = {position.pk: index for index, position in enumerate(positions)}
    positions_by_id = {position.pk: position for position in positions}
    # Comptadors llegibles de cada bateria, per posició
    readable_by_cluster = {}
    for position in positions:
        for supply_point, meter, reason in cache[position.pk]:
            cluster_id = _cluster_id(supply_point)
            if reason is None and cluster_id:
                readable_by_cluster.setdefault(cluster_id, {}).setdefault(position.pk, set()).add(meter.id)

    # Entrada llegible de cada comptador a la seva posició d'origen: és la que es
    # trasllada (amb el seu punt, observació i contracte)
    readable_entry = {
        meter.id: (supply_point, meter, None)
        for position in positions for supply_point, meter, reason in cache[position.pk] if reason is None
    }
    read_at = context.setdefault('_read_at_position', {})
    for per_position in readable_by_cluster.values():
        if len(per_position) < 2:
            continue
        main_id = max(per_position, key=lambda position_id: (len(per_position[position_id]), -order[position_id]))
        moved = set().union(*(ids for position_id, ids in per_position.items() if position_id != main_id))
        for meter_id in moved:
            read_at[meter_id] = positions_by_id[main_id]
        for position_id in per_position:
            if position_id == main_id:
                # Els de la bateria que es llegeixen a les altres posicions passen
                # aquí amb l'entrada llegible d'origen (no amb un altre punt que
                # comparteixi el comptador)
                cache[position_id] = [
                    readable_entry[meter.id] if meter.id in moved else (sp, meter, reason)
                    for sp, meter, reason in cache[position_id]
                ]
            else:
                cache[position_id] = [
                    (sp, meter, DISABLED_OTHER_POSITION if meter.id in moved else reason)
                    for sp, meter, reason in cache[position_id]
                ]


def has_readable_meters(position, context):
    return any(reason is None for _, _, reason in position_meter_entries(position, context))


def position_meter_entries(position, context):
    """(punt, comptador, motiu) de la posició (vegeu _position_entries). Desat
    al context per no repetir-ho; prefill_position_entries ho fa per a tota una
    ruta de cop."""
    cache = context.setdefault('_position_entries_cache', {})
    if position.pk not in cache:
        prefill_position_entries([position], context)
    return cache[position.pk]


def readable_meter_ids(position, context):
    return {meter.id for _, meter, reason in position_meter_entries(position, context) if reason is None}


def meter_property(supply_point):
    """La finca del punt, només com a informació (o None)."""
    prop = supply_point.property if supply_point else None
    if prop is None:
        return None
    return {
        'id': prop.id,
        'name': prop.name,
        'address_complete': ' '.join(
            str(part) for part in (prop.address_street, prop.address_street_number) if part) or None,
    }


def serialize_position_meters(entries, context):
    """Comptadors per a l'app: els llegibles amb totes les dades i, si l'app ho
    demana, els deshabilitats amb les mínimes."""
    if not context.get('include_disabled_meters'):
        entries = [entry for entry in entries if entry[2] is None]
    readable = [(supply_point, meter) for supply_point, meter, reason in entries if reason is None]
    meter_context = {
        **context,
        'supply_point_by_meter': {meter.id: supply_point for supply_point, meter in readable},
    }
    serialized = {
        item['id']: item
        for item in MeterAppSerializer([meter for _, meter in readable], many=True, context=meter_context).data
    }
    meters = []
    for supply_point, meter, reason in entries:
        if reason is None:
            data = {
                **serialized[meter.id], 'is_readable': True, 'disabled_reason': None,
                'other_route_token': None, 'other_position_token': None,
            }
        else:
            data = disabled_meter_data(supply_point, meter, reason, context)
            if reason == DISABLED_OTHER_POSITION:
                # Bateria repartida: el comptador s'ha agrupat a una altra posició
                target = context['_read_at_position'][meter.id]
                data['other_route_token'] = target.route.token if target.route_id else None
                data['other_position_token'] = target.token
            elif reason == DISABLED_OTHER_ROUTE and supply_point.route_position_id and \
                    supply_point.route_position.route_id in context.get('batch_route_ids', ()):
                # L'altra posició és d'una ruta del mateix lot: el comptador sí
                # que es llegeix en aquest lot, però allà
                data['disabled_reason'] = DISABLED_OTHER_POSITION
        data['supply_point_id'] = supply_point.id
        data['property'] = meter_property(supply_point)
        meters.append(data)
    return meters


def position_base_data(position):
    return {
        'id': position.id,
        'token': position.token,
        'position': position.position,
        'name': position.name,
        'notebook': position.notebook,
        'reader_observation': position.reader_observation,
        'latitude': position.latitude,
        'longitude': position.longitude,
        'address': position_address(position),
    }


def _read_meter_ids(context):
    """Comptadors amb lectura al lot."""
    by_meter = context.get('batch_readings_by_meter')
    if by_meter is not None:
        return set(by_meter.keys())
    return context.get('batch_read_meter_ids', set())


class RoutePositionAppV2Serializer(serializers.ModelSerializer):
    """Posició amb tots els seus comptadors (descàrrega del lot)."""

    class Meta:
        model = RoutePosition
        fields = ['id']

    def to_representation(self, instance):
        entries = position_meter_entries(instance, self.context)
        readable_ids = {meter.id for _, meter, reason in entries if reason is None}
        data = position_base_data(instance)
        data['num_meters'] = len(readable_ids)
        data['num_readings'] = len(readable_ids & _read_meter_ids(self.context))
        data['meters'] = serialize_position_meters(entries, self.context)
        return data


class RoutePositionPreviewV2Serializer(serializers.ModelSerializer):
    """Posició sense comptadors, per a la vista prèvia del lot."""

    class Meta:
        model = RoutePosition
        fields = ['id']

    def to_representation(self, instance):
        readable_ids = readable_meter_ids(instance, self.context)
        data = position_base_data(instance)
        data['num_meters'] = len(readable_ids)
        data['num_readings'] = len(readable_ids & _read_meter_ids(self.context))
        return data


def batch_ordered_positions(routes, context):
    """Posicions llegibles de totes les rutes, en l'ordre de la descàrrega."""
    return [position for route in routes for position in _ordered_readable_positions(route, context)]


def batch_positions_by_route(routes, context):
    """{ruta: [posicions]} del lot tal com es descarrega: totes les posicions
    alhora, amb les bateries repartides agrupades i sense les que s'han quedat
    sense res per llegir."""
    positions = batch_ordered_positions(routes, context)
    prefill_position_entries(positions, context)
    group_split_clusters(positions, context)
    by_route = {route.id: [] for route in routes}
    for position in positions:
        if has_readable_meters(position, context):
            by_route[position.route_id].append(position)
    return by_route


def _ordered_readable_positions(route, context):
    return route_readable_positions(route, context).select_related(
        'address_street', 'address_street_number', 'address_city',
    ).order_by('position', 'id')


class RouteAppDetailV2Serializer(serializers.ModelSerializer):
    """Ruta amb totes les posicions que tenen algun comptador per llegir."""
    positions = serializers.SerializerMethodField()

    class Meta:
        model = Route
        fields = ['id', 'name', 'token', 'positions']

    def get_positions(self, obj):
        positions = list(_ordered_readable_positions(obj, self.context))
        prefill_position_entries(positions, self.context)
        # Les que s'han quedat sense res per llegir (bateria agrupada a una altra)
        positions = [position for position in positions if has_readable_meters(position, self.context)]
        return RoutePositionAppV2Serializer(positions, many=True, context=self.context).data


class RouteAppPreviewV2Serializer(serializers.ModelSerializer):
    """Ruta per a la vista prèvia: recomptes i les primeres posicions."""
    positions = serializers.SerializerMethodField()
    num_positions = serializers.SerializerMethodField()
    num_meters = serializers.SerializerMethodField()

    class Meta:
        model = Route
        fields = ['id', 'name', 'token', 'num_positions', 'num_meters', 'positions']

    def _positions(self, obj):
        # Agrupat de tot el lot (batch_positions_by_route), com la descàrrega
        return self.context['_positions_by_route'].get(obj.id, [])

    def get_positions(self, obj):
        positions = self._positions(obj)[:ROUTE_PREVIEW_POSITIONS]
        return RoutePositionPreviewV2Serializer(positions, many=True, context=self.context).data

    def get_num_positions(self, obj):
        return len(self._positions(obj))

    def get_num_meters(self, obj):
        return len(set().union(*(readable_meter_ids(position, self.context) for position in self._positions(obj))))


def fix_meters_positions(reading_batch, context, with_meters=True, limit=None):
    """Lot de comptadors fixats (sense rutes): els comptadors agrupats per la
    posició del seu punt. Els que no tenen posició no s'envien."""
    include_telecontrol = bool(context.get('include_telecontrol', False))
    include_manual = bool(context.get('include_manual', True))
    no_meter_token = context.get('token_meter_status_no_meter')

    positions = {}
    meters_by_position = {}
    for meter in reading_batch.fix_meters.select_related('status').prefetch_related(
            'supply_points__route_position__address_street',
            'supply_points__route_position__address_street_number',
            'supply_points__route_position__address_city',
            'supply_points__property__address_street',
            'supply_points__property__address_street_number',
            'supply_points__cluster_nozzle__cluster',
            'supply_points__address', 'supply_points__placement').order_by('id'):
        supply_point = next((sp for sp in meter.supply_points.all() if sp.route_position_id), None)
        if supply_point is None:
            continue
        if not meter.status or meter.status.token in (no_meter_token, '-1'):
            continue
        if not _meter_matches_mode(meter, include_telecontrol, include_manual):
            continue
        position = supply_point.route_position
        if position.id not in positions:
            if limit is not None and len(positions) >= limit:
                continue
            positions[position.id] = position
            meters_by_position[position.id] = []
        meters_by_position[position.id].append((supply_point, meter, None))

    read_ids = _read_meter_ids(context)
    result = []
    for position_id, position in sorted(positions.items(), key=lambda item: (item[1].position or 0, item[0])):
        entries = meters_by_position[position_id]
        meter_ids = {meter.id for _, meter, _ in entries}
        data = position_base_data(position)
        data['num_meters'] = len(meter_ids)
        data['num_readings'] = len(meter_ids & read_ids)
        if with_meters:
            data['meters'] = serialize_position_meters(entries, context)
        result.append(data)
    return result
