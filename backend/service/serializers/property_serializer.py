from rest_framework import serializers
from django_filters import rest_framework as filters
from coredata.models import City, PostalCode, Street, StreetNumber, StreetNumberType, StreetType
from coredata.serializers import StreetSerializer, StreetNumberSerializer, PostalCodeSerializer, CitySerializer
from ..models import ( Property, Route )
from ..utils.property_route_service import auto_assign_route_to_property
from ..utils.route_bulk_service import assign_supply_points
from coredata.utils.name_utils import generate_token, check_token_exists

def property_routes(prop):
    """Posicions de ruta dels punts de la finca (la ruta és dels punts)."""
    supply_points = (
        prop.supply_points.filter(route_position__isnull=False)
        .select_related('route_position__route').order_by('route_position__route__token', 'route_position__position', 'id')
    )
    positions = {}
    for sp in supply_points:
        rp = sp.route_position
        if rp.id not in positions:
            route = rp.route if rp.route_id else None
            positions[rp.id] = {
                'route_id': route.id if route else None,
                'route_token': route.token if route else None,
                'route_name': route.name if route else None,
                'position_id': rp.id,
                'position': rp.position,
                'position_token': rp.token,
                'supply_points': [],
            }
        positions[rp.id]['supply_points'].append({'id': sp.id, 'token': sp.token})
    return list(positions.values())


def _assign_property_route(prop, route_id):
    """Amb una ruta indicada, tots els punts de la finca van a una posició
    nova al final de la ruta."""
    route = Route.objects.get(id=route_id)
    supply_points = list(prop.supply_points.all())
    if supply_points:
        assign_supply_points(supply_points, route=route, address_source=prop, name=str(prop))


class PropertySerializer(serializers.ModelSerializer):
    address_street = StreetSerializer(required=False, allow_null=True)
    address_street_number = StreetNumberSerializer(required=False, allow_null=True)
    address_postal_code = PostalCodeSerializer(required=False, allow_null=True)
    address_city = CitySerializer(required=False, allow_null=True)

    address_street_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    address_street_name = serializers.CharField(write_only=True, required=False, allow_null=True)
    address_street_type_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    address_street_type_abbreviation = serializers.CharField(write_only=True, required=False, allow_null=True)


    address_street_number_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    address_street_number_number = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    address_street_number_number_end = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    address_street_number_number_suffix = serializers.CharField(write_only=True, required=False, allow_null=True)
    address_street_number_number_end_suffix = serializers.CharField(write_only=True, required=False, allow_null=True)
    address_street_number_type = serializers.CharField(write_only=True, required=False, allow_null=True)

    address_postal_code_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    address_city_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    route = serializers.IntegerField(write_only=True, required=False, allow_null=True)


    supply_points = serializers.SerializerMethodField()
    routes = serializers.SerializerMethodField()
    class Meta:
        model = Property
        # route_position: còpia històrica, la ruta és dels punts.
        exclude = ('route_position',)

    def validate_address_city(self, value):
        if value is None:
            return None
        try:
            city = City.objects.get(id=value)
        except City.DoesNotExist:
            raise serializers.ValidationError(f"City with id {value} does not exist.")
        return city
    def validate_address_postal_code(self, value):
        if value is None:
            return None
        try:
            postal_code = PostalCode.objects.get(id=value)
        except PostalCode.DoesNotExist:
            raise serializers.ValidationError(f"PostalCode with id {value} does not exist.")
        return postal_code

    def create(self, validated_data):
        route_id = validated_data.pop('route', None)
        street_id = validated_data.pop('address_street_id', None)
        street_name = validated_data.pop('address_street_name', None)
        street_type_id = validated_data.pop('address_street_type_id', None)
        street_type_abbreviation = validated_data.pop('address_street_type_abbreviation', None)

        street_number_id = validated_data.pop('address_street_number_id', None)
        street_number_number = validated_data.pop('address_street_number_number', None)
        street_number_number_end = validated_data.pop('address_street_number_number_end', None)
        street_number_number_suffix = validated_data.pop('address_street_number_number_suffix', None)
        street_number_number_end_suffix = validated_data.pop('address_street_number_number_end_suffix', None)
        street_number_type = validated_data.pop('address_street_number_type', None)

        city_id = validated_data.pop('address_city_id', None)
        postal_code_id = validated_data.pop('address_postal_code_id', None)
        
        city = None
        postal_code = None

        if city_id:
            city = City.objects.get(id=city_id)
        if postal_code_id:
            postal_code = PostalCode.objects.get(id=postal_code_id)

        street = None
        street_type = None

        if street_id:
            street = Street.objects.get(id=street_id)
        else:
            if street_type_id:
                street_type = StreetType.objects.get(id=street_type_id)
            elif street_type_abbreviation:
                street_type = StreetType.objects.get(abbreviation=street_type_abbreviation)
            
            if street_type:
                street, _ = Street.objects.get_or_create(
                    name=street_name,
                    type=street_type,
                    city=city
                )

        street_number = None
        if street_number_type:
            number_type = StreetNumberType.objects.get(type=street_number_type)
            if number_type:
                if street_number_id:
                    street_number = StreetNumber.objects.get(id=street_number_id)
                else:
                    street_number = StreetNumber.objects.create(
                        street=street,
                        number=street_number_number,
                        number_end=street_number_number_end,
                        number_suffix=street_number_number_suffix,
                        number_end_suffix=street_number_number_end_suffix,
                        number_type=number_type
                    )

        if not validated_data.get('token'):
            prop_token = generate_token(Property, args=['PROPN'])
            validated_data['token'] = check_token_exists(prop_token, Property)

        if not validated_data.get('name'):
            validated_data['name'] = (str(street) + ' ' + str(street_number) + ' ' + (str(postal_code.code) if postal_code else '')).strip()


        property = Property.objects.create(
            address_street = street,
            address_street_number = street_number,
            address_city = city,
            address_postal_code = postal_code,
            **validated_data
        )

        # Una finca nova encara no té punts: la ruta es posa als punts quan
        # s'hi afegeixen.
        if route_id:
            _assign_property_route(property, route_id)

        return property

    def update(self, instance, validated_data):
        route_id = validated_data.pop('route', None)
        street_id = validated_data.pop('address_street_id', None)
        street_name = validated_data.pop('address_street_name', None)
        street_type_id = validated_data.pop('address_street_type_id', None)
        street_type_abbreviation = validated_data.pop('address_street_type_abbreviation', None)

        street_number_id = validated_data.pop('address_street_number_id', None)
        street_number_number = validated_data.pop('address_street_number_number', None)
        street_number_number_end = validated_data.pop('address_street_number_number_end', None)
        street_number_number_suffix = validated_data.pop('address_street_number_number_suffix', None)
        street_number_number_end_suffix = validated_data.pop('address_street_number_number_end_suffix', None)
        street_number_type = validated_data.pop('address_street_number_type', None)

        city_id = validated_data.pop('address_city_id', None)
        postal_code_id = validated_data.pop('address_postal_code_id', None)

        city = None
        postal_code = None

        if city_id:
            city = City.objects.get(id=city_id)
        if postal_code_id:
            postal_code = PostalCode.objects.get(id=postal_code_id)

        instance.address_city = city
        instance.address_postal_code = postal_code

        if street_id:
            street = Street.objects.get(id=street_id)
            if street:
                instance.address_street = street
            else:
                instance.address_street = None
        else:
            street_type = None
            if street_type_id:
                street_type = StreetType.objects.get(id=street_type_id)
            elif street_type_abbreviation:
                street_type = StreetType.objects.get(abbreviation=street_type_abbreviation)
            
            if street_type:
                street, _ = Street.objects.get_or_create(
                    name=street_name,
                    type=street_type,
                    city=city
                )
                instance.address_street = street


        if street_number_id:
            street_number = StreetNumber.objects.get(id=street_number_id)
            if street_number:
                instance.address_street_number = street_number
            else:
                instance.address_street_number = None
        elif street_number_type:
            number_type = StreetNumberType.objects.get(type=street_number_type)
            if number_type:
                street_number = StreetNumber.objects.create(
                    street=instance.address_street,
                    number=street_number_number,
                    number_end=street_number_number_end,
                    number_suffix=street_number_number_suffix,
                    number_end_suffix=street_number_number_end_suffix,
                    number_type=number_type
                )
                instance.address_street_number = street_number

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        
        instance.save()
        if route_id:
            _assign_property_route(instance, route_id)
        else:
            auto_assign_route_to_property(instance)

        return instance

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['address'] = str(instance.address_street) + ' ' + str(instance.address_street_number)
        return representation
    def get_routes(self, obj):
        return property_routes(obj)

    def get_supply_points(self, obj):
        from .supply_point_serializer import SupplyPointListSerializer  # Local import to avoid circular import
        supply_points = obj.supply_points.all()
        return SupplyPointListSerializer(supply_points, many=True).data

class PropertyListSerializer(serializers.ModelSerializer):
    """Ruta: la del primer punt de la finca que en té (la ruta és dels punts)."""
    city = serializers.CharField(source='address_city.name', read_only=True)
    total_supply_points = serializers.SerializerMethodField()
    route = serializers.SerializerMethodField()
    
    class Meta:
        model = Property
        fields = [
            'id',
            'token',
            'name',
            'created_at',
            'city',
            'cadastral',
            'total_supply_points',
            'route',
        ]
    def get_total_supply_points(self, obj):
        return obj.supply_points.count()
    def _routes(self, obj):
        cache = self.context.setdefault('_property_routes', {})
        if obj.id not in cache:
            cache[obj.id] = property_routes(obj)
        return cache[obj.id]

    def get_route(self, obj):
        routes = self._routes(obj)
        if routes and routes[0]['route_id']:
            return {
                'id': routes[0]['route_id'],
                'name': routes[0]['route_name'],
                'token': routes[0]['route_token'],
            }
        return None
    def to_representation(self, instance):
        representation = super().to_representation(instance)
        representation['address'] = str(instance.address_street) + ' ' + str(instance.address_street_number)
        return representation
