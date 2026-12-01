"""
Adreça d'una posició de ruta a partir del que envia el selector d'adreça del
frontend (AddPartialAddress): carrer existent o nou, número existent o nou,
municipi i codi postal. Mateix format que l'adreça de la finca.
"""
from rest_framework import serializers

from coredata.models import City, PostalCode, Street, StreetNumber, StreetNumberType, StreetType

ADDRESS_INPUT_FIELDS = {
    'address_street_id': serializers.IntegerField,
    'address_street_name': serializers.CharField,
    'address_street_type_id': serializers.IntegerField,
    'address_street_type_abbreviation': serializers.CharField,
    'address_street_number_id': serializers.IntegerField,
    'address_street_number_number': serializers.IntegerField,
    'address_street_number_number_end': serializers.IntegerField,
    'address_street_number_number_suffix': serializers.CharField,
    'address_street_number_number_end_suffix': serializers.CharField,
    'address_street_number_type': serializers.CharField,
    'address_city_id': serializers.IntegerField,
    'address_postal_code_id': serializers.IntegerField,
}


def address_input_serializer_fields():
    """Camps write-only per declarar a un serializer."""
    return {
        name: field_class(write_only=True, required=False, allow_null=True)
        for name, field_class in ADDRESS_INPUT_FIELDS.items()
    }


def pop_address_input(validated_data):
    """Treu de validated_data els camps d'adreça. Retorna None si no se n'ha
    enviat cap (l'adreça no es toca)."""
    present = {name for name in ADDRESS_INPUT_FIELDS if name in validated_data}
    if not present:
        return None
    return {name: validated_data.pop(name, None) for name in ADDRESS_INPUT_FIELDS}


def _street(data, city):
    if data.get('address_street_id'):
        return Street.objects.filter(id=data['address_street_id']).first()
    street_type = None
    if data.get('address_street_type_id'):
        street_type = StreetType.objects.filter(id=data['address_street_type_id']).first()
    elif data.get('address_street_type_abbreviation'):
        street_type = StreetType.objects.filter(abbreviation=data['address_street_type_abbreviation']).first()
    if street_type and data.get('address_street_name'):
        street, _ = Street.objects.get_or_create(name=data['address_street_name'], type=street_type, city=city)
        return street
    return None


def _street_number(data, street):
    if data.get('address_street_number_id'):
        return StreetNumber.objects.filter(id=data['address_street_number_id']).first()
    if not street or not data.get('address_street_number_type'):
        return None
    number_type = StreetNumberType.objects.filter(type=data['address_street_number_type']).first()
    if number_type is None:
        return None
    has_number = any(data.get(field) not in (None, '') for field in (
        'address_street_number_number', 'address_street_number_number_end',
        'address_street_number_number_suffix', 'address_street_number_number_end_suffix',
    ))
    if not has_number and number_type.type != 'SN':
        # Carrer sense número: no es crea un número buit
        return None
    values = {
        'street': street,
        'number_type': number_type,
        'number': data.get('address_street_number_number'),
        'number_end': data.get('address_street_number_number_end'),
        'number_suffix': data.get('address_street_number_number_suffix'),
        'number_end_suffix': data.get('address_street_number_number_end_suffix'),
    }
    # Es reaprofita el número si ja existeix al carrer
    return StreetNumber.objects.filter(**values).order_by('id').first() or StreetNumber.objects.create(**values)


def apply_address_input(route_position, data):
    """Posa a la posició l'adreça enviada (sense desar)."""
    city = City.objects.filter(id=data['address_city_id']).first() if data.get('address_city_id') else None
    postal_code = (
        PostalCode.objects.filter(id=data['address_postal_code_id']).first()
        if data.get('address_postal_code_id') else None
    )
    street = _street(data, city)
    route_position.address_city = city
    route_position.address_postal_code = postal_code
    route_position.address_street = street
    route_position.address_street_number = _street_number(data, street)
