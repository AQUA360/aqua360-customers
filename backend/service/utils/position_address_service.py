"""
Adreça d'una posició de ruta a partir del que envia el selector d'adreça del
frontend (AddPartialAddress): carrer existent o nou, número existent o nou,
municipi i codi postal. Mateix format que l'adreça de la finca.
"""
from rest_framework import serializers

from coredata.models import City, PostalCode, Street, StreetNumber, StreetNumberType, StreetType
from coredata.utils.address_utils import STREET_NUMBER_FIELDS, resolve_street_number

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
    """El número compartit que correspon a les dades (resolve_street_number: mai
    se'n modifica un d'existent, es reaprofita o se'n crea un)."""
    street_number_id = data.get('address_street_number_id')
    number_data = {
        field: data[f'address_street_number_{field}']
        for field in STREET_NUMBER_FIELDS if f'address_street_number_{field}' in data
    }
    number_type = None
    if data.get('address_street_number_type'):
        number_type = StreetNumberType.objects.filter(type=data['address_street_number_type']).first()
        if number_type is None:
            return None
    current = StreetNumber.objects.filter(id=street_number_id).first() if street_number_id else None
    if not number_data and number_type is None:
        # Només l'id: el número tal com és
        return current
    if street is None and current is None:
        return None
    has_number = any(value not in (None, '') for value in number_data.values())
    if (not has_number and current is not None
            and (number_type is None or number_type.id == current.number_type_id)
            and (street is None or street.id == current.street_id)):
        # El número existent (pop_address_input envia els camps no informats
        # com a None): es conserva tal com és
        return current
    effective_type = number_type or (current.number_type if current else None)
    if effective_type is None:
        return None
    if not has_number and effective_type.type != 'SN':
        # Carrer sense número: no es crea un número buit
        return None
    return resolve_street_number(street, number_type, number_data, street_number_id=street_number_id)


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
