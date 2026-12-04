from django.utils import timezone
from rest_framework import serializers
from django_filters import rest_framework as filters
from coredata.serializers import CitySerializer, PostalCodeSerializer, StreetNumberSerializer, StreetSerializer
from django.db import transaction
from service.utils.route_positions_service import route_count_total_readings, make_room_for_position, regenerate_route_position_token, refresh_shifted_positions
from service.utils.property_route_service import sync_property_tokens_with_route_position
from service.utils.route_bulk_service import address_values_from, move_supply_points, resolve_supply_points
from service.utils.position_address_service import address_input_serializer_fields, apply_address_input, pop_address_input
from ..models import ( RouteZone, RoutePosition, Route, SupplyPoint )
from django.db.models import Count, Q, Sum
from service.utils.route_scope import route_supply_points_q


def _serialize_supply_points(route_position):
    """Punts de subministrament de la posició, amb la seva finca i bateria."""
    supply_points = (
        SupplyPoint.objects.filter(route_position=route_position)
        .select_related('address', 'property', 'meter', 'cluster_nozzle__cluster', 'status', 'placement')
        .order_by('property__token', 'token', 'id')
    )
    return [
        {
            'id': sp.id,
            'token': sp.token,
            'name': sp.name,
            'is_active': sp.is_active,
            'status': sp.status.name if sp.status_id else None,
            'address': str(sp.address) if sp.address_id else None,
            'meter_code': sp.meter.code if sp.meter_id else None,
            'placement': sp.placement.name if sp.placement_id else None,
            'property': {'id': sp.property.id, 'token': sp.property.token, 'name': sp.property.name}
            if sp.property_id else None,
            'cluster': {'id': sp.cluster_nozzle.cluster.id, 'token': sp.cluster_nozzle.cluster.token,
                        'nozzle_position': sp.cluster_nozzle.position}
            if sp.cluster_nozzle_id and sp.cluster_nozzle.cluster_id else None,
        }
        for sp in supply_points
    ]


def _serialize_properties(supply_points):
    """Finques dels punts de la posició (només informatiu: la posició és dels
    punts, no de la finca)."""
    properties = {}
    for sp in supply_points:
        prop = sp['property']
        if prop and prop['id'] not in properties:
            properties[prop['id']] = {**prop, 'supply_points': []}
        if prop:
            properties[prop['id']]['supply_points'].append({'id': sp['id'], 'token': sp['token'], 'name': sp['name']})
    return list(properties.values())


def _apply_supply_points(route_position, supply_points_ids=None, property_ids=None, cluster_ids=None,
                         replace=False):
    """Posa a la posició els punts indicats i els de les finques i bateries
    indicades. Amb `replace`, els punts de la posició que no hi són es treuen
    de ruta."""
    if replace and supply_points_ids is not None:
        keep = set(resolve_supply_points(supply_points_ids, property_ids, cluster_ids).values_list('id', flat=True))
        route_position.supply_points.exclude(id__in=keep).update(route_position=None)
    if supply_points_ids or property_ids or cluster_ids:
        move_supply_points(resolve_supply_points(supply_points_ids, property_ids, cluster_ids), route_position)
    _fill_address_from_supply_points(route_position)


def _fill_address_from_supply_points(route_position):
    """Una posició sense adreça agafa la del primer dels seus punts (i les
    coordenades, si tampoc no en té)."""
    if route_position.address_street_id and route_position.latitude is not None:
        return
    first = route_position.supply_points.select_related('address', 'property', 'meter').order_by('id').first()
    if first is None:
        return
    values = address_values_from(first)
    update_fields = []
    if not route_position.address_street_id and values.get('address_street_id'):
        for field in ('address_street_id', 'address_street_number_id', 'address_postal_code_id', 'address_city_id'):
            setattr(route_position, field, values.get(field))
            update_fields.append(field)
    if route_position.latitude is None and values.get('latitude') is not None:
        route_position.latitude = values['latitude']
        route_position.longitude = values.get('longitude')
        update_fields += ['latitude', 'longitude']
    if update_fields:
        route_position.save(update_fields=update_fields)


def _apply_route_positions(route, positions_data):
    """Posa les posicions {id, position} a la ruta amb el seu número, en bloc.
    Se salten les que ja hi són amb aquest número (p. ex. les que el servidor
    ja ha desplaçat en inserir-ne una): en una ruta llarga, el desat no torna
    a escriure-les una a una."""
    wanted = {int(item['id']): item['position'] for item in positions_data}
    current = {
        rp_id: (route_id, position)
        for rp_id, route_id, position in RoutePosition.objects.filter(id__in=wanted)
        .values_list('id', 'route_id', 'position')
    }
    now = timezone.now()
    changed = [
        RoutePosition(id=rp_id, route_id=route.id, position=position, updated_at=now)
        for rp_id, position in wanted.items()
        if rp_id in current and current[rp_id] != (route.id, position)
    ]
    if changed:
        RoutePosition.objects.bulk_update(changed, ['route', 'position', 'updated_at'], batch_size=500)
        # Ident. ({token_ruta}_{posicio}) d'acord amb el número i la ruta nous
        refresh_shifted_positions(route.id, [rp.id for rp in changed])


def position_address(route_position):
    """Adreça llegible de la posició: carrer i número, i municipi."""
    street = ' '.join(filter(None, [
        getattr(route_position.address_street, 'name', None),
        str(route_position.address_street_number) if route_position.address_street_number_id else None,
    ]))
    city = getattr(route_position.address_city, 'name', None)
    return ', '.join(filter(None, [street, city])) or None


class _SupplyPointsRepresentationMixin:
    def add_supply_points(self, representation, instance):
        representation['address'] = position_address(instance)
        supply_points = _serialize_supply_points(instance)
        representation['supply_points'] = supply_points
        representation['properties'] = _serialize_properties(supply_points)
        return representation


class RouteZoneSerializer(serializers.ModelSerializer):
    class Meta:
        model = RouteZone
        fields = '__all__'

class RoutePositionListSerializer(_SupplyPointsRepresentationMixin, serializers.ModelSerializer):
    route_id = serializers.IntegerField(write_only=True,
        required=False,
        allow_null=True)

    class Meta:
        model = RoutePosition
        fields = '__all__'

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['name'] = instance.name
        self.add_supply_points(representation, instance)

        route = instance.route

        if route:
            representation['route'] = {
                'id': route.id,
                'name': route.name,
                'token': route.token
            }
            if route.route_zone:
                representation['route']['route_zone'] = {
                    'id': route.route_zone.id,
                    'name': route.route_zone.name,
                    'token': route.route_zone.token
                }
        
        return representation

class RoutePositionSerializer(_SupplyPointsRepresentationMixin, serializers.ModelSerializer):
    # write: els punts de la posició. Les finques i bateries hi afegeixen tots
    # els seus punts.
    property_ids = serializers.ListField(
        child=serializers.IntegerField(),
        write_only=True,
        required=False,
        allow_null=True
    )
    route_id = serializers.IntegerField(write_only=True, 
        required=False, 
        allow_null=True)
    supply_points_ids = serializers.ListField(
        child=serializers.IntegerField(),
        write_only=True,
        required=False, 
        allow_null=True
    )
    cluster_ids = serializers.ListField(
        child=serializers.IntegerField(),
        write_only=True,
        required=False,
        allow_null=True
    )
    position_num = serializers.IntegerField(write_only=True, 
        required=False, 
        allow_null=True)

    class Meta:
        model = RoutePosition
        fields = '__all__'

    def get_fields(self):
        # Adreça de la posició (mateix format que la de la finca)
        fields = super().get_fields()
        fields.update(address_input_serializer_fields())
        return fields

    def create(self, validated_data):
        supply_points_ids = validated_data.pop('supply_points_ids', None)
        property_ids = validated_data.pop('property_ids', None)
        cluster_ids = validated_data.pop('cluster_ids', None)
        validated_data.pop('position_num', None)
        route_id = validated_data.pop('route_id', None)
        address = pop_address_input(validated_data)

        route_position = RoutePosition(**validated_data)
        if address is not None:
            apply_address_input(route_position, address)

        with transaction.atomic():
            # Número ja ocupat: aquesta s'hi insereix i les següents corren un número
            if route_id and route_position.position is not None:
                make_room_for_position(route_id, route_position.position)
            route_position.save()

            if route_id and route_id != 0:
                route = Route.objects.get(id=route_id)
                if route:
                    route.positions.add(route_position)
                    route.save()

        _apply_supply_points(route_position, supply_points_ids, property_ids, cluster_ids)

        if property_ids or supply_points_ids or cluster_ids:
            sync_property_tokens_with_route_position(route_position)

        return route_position
    
    def update(self, instance, validated_data):
        supply_points_ids = validated_data.pop('supply_points_ids', None)
        property_ids = validated_data.pop('property_ids', None)
        cluster_ids = validated_data.pop('cluster_ids', None)

        # Acceptem tant 'position' (enviat pel front normalment) com 'position_num' per trigger de canvi
        new_position = validated_data.pop('position_num', None)
        if new_position is None:
            new_position = validated_data.get('position', None)
        
        route_id = validated_data.pop('route_id', None)
        address = pop_address_input(validated_data)
        
        # Eliminem 'id' de validated_data si hi és, ja que és un camp del model en Meta.fields
        validated_data.pop('id', None)
        
        old_position = instance.position
        old_route_id = instance.route.id if instance.route else None

        # Actualitzem camps directes
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if address is not None:
            apply_address_input(instance, address)

        if route_id:
            route = Route.objects.filter(id=route_id).first()
            if route:
                instance.route = route
        
        # Si la posició ha canviat o se'ns demana explícitament (new_position)
        # Executem la lògica de reordenació si tenim ruta
        position_changed = new_position is not None and (new_position != old_position or route_id != old_route_id)
        with transaction.atomic():
            if position_changed:
                instance.position = new_position
                if instance.route:
                    # Número ja ocupat: aquesta s'hi insereix i les següents corren un número
                    make_room_for_position(instance.route.id, new_position, exclude_id=instance.id)

            instance.save()

        if position_changed:
            regenerate_route_position_token(instance)

        # Amb supply_points_ids, la posició queda exactament amb aquests punts
        # (més els de les finques i bateries indicades): els que es desmarquen
        # es treuen de ruta. Sense, només s'hi afegeixen finques o bateries.
        _apply_supply_points(instance, supply_points_ids, property_ids, cluster_ids, replace=True)

        sync_property_tokens_with_route_position(instance)

        return instance
    
    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['name'] = instance.name

        route = instance.route

        if route:
            representation['route'] = {
                'id': route.id,
                'name': route.name,
                'token': route.token
            }
            if route.route_zone:
                representation['route']['route_zone'] = {
                    'id': route.route_zone.id,
                    'name': route.route_zone.name,
                    'token': route.route_zone.token
                }
                
        representation['address_street'] = StreetSerializer(instance.address_street).data if instance.address_street else None
        representation['address_street_number'] = StreetNumberSerializer(instance.address_street_number).data if instance.address_street_number else None
        representation['address_city'] = CitySerializer(instance.address_city).data if instance.address_city else None
        representation['address_postal_code'] = PostalCodeSerializer(instance.address_postal_code).data if instance.address_postal_code else None
        self.add_supply_points(representation, instance)

        return representation
    
class RoutePositionAppSerializer(serializers.ModelSerializer):
    class Meta:
        model = RoutePosition
        fields = '__all__'

class PositionUpdateSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    position = serializers.IntegerField()

class RouteSerializer(serializers.ModelSerializer):
    route_zone = RouteZoneSerializer(required=False, allow_null=True)
    route_zone_id = serializers.IntegerField(required=False, allow_null=True)
    
    position_ids_to_add = serializers.ListField(
        child=PositionUpdateSerializer(),
        write_only=True
    )
    position_ids_to_remove = serializers.ListField(
        child=serializers.IntegerField(),
        write_only=True
    )
    class Meta:
        model = Route
        fields = '__all__'

    def create(self, validated_data):
        position_ids_to_add = validated_data.pop('position_ids_to_add', None)
        position_ids_to_remove = validated_data.pop('position_ids_to_remove', None)
        route_zone_id = validated_data.pop('route_zone_id', None)

        route = Route.objects.create(**validated_data)
        
        if route_zone_id:
            zone = RouteZone.objects.get(id=route_zone_id)
            route.route_zone = zone

        if position_ids_to_add:
            _apply_route_positions(route, position_ids_to_add)
                    
        if position_ids_to_remove:
            for position_id in position_ids_to_remove:
                position = RoutePosition.objects.get(id=position_id)
                if position:
                    route.positions.remove(position)

        route.save()
        return route

    def update(self, instance, validated_data):
        route_zone_id = validated_data.pop('route_zone_id', None)
        position_ids_to_add = validated_data.pop('position_ids_to_add', None)
        position_ids_to_remove = validated_data.pop('position_ids_to_remove', None)
        if route_zone_id:
            zone = RouteZone.objects.get(id=route_zone_id)
            instance.route_zone = zone

        # Primer la ruta: refresh_shifted_positions agafa el token de la ruta
        # desat, i ha de ser el nou si també canvia
        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        instance.save()

        if position_ids_to_add:
            _apply_route_positions(instance, position_ids_to_add)

        if position_ids_to_remove:
            for position_id in position_ids_to_remove:
                position = RoutePosition.objects.get(id=position_id)
                if position:
                    instance.positions.remove(position)

        return instance
    
    def to_representation(self, instance):
        representation = super().to_representation(instance)
        return representation

class RouteListSerializer(serializers.ModelSerializer):
    zone_name = serializers.CharField(source='route_zone.name', read_only=True)
    num_total_readings = serializers.SerializerMethodField()
    num_telecontrol_readings = serializers.SerializerMethodField()

    class Meta:
        model = Route
        fields = [
            'id',
            'token',
            'created_at',
            'name',
            'zone_name',
            'num_total_readings',
            'num_telecontrol_readings'
        ]

    def get_num_total_readings(self, obj):
        return SupplyPoint.objects.filter(route_supply_points_q(obj)).count()

    def get_num_telecontrol_readings(self, obj):
        return (
            SupplyPoint.objects.filter(route_supply_points_q(obj))
            .filter(meter__isnull=False, meter__has_remote_reading=True, meter__force_manual_reading=False)
            .distinct()
            .count()
        )
