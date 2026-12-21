#
#
#
import re

from django.db.models import Q


def get_address_city_name(address):
    """Nom de la ciutat: la enllaçada o, en una adreça manual (fora d'Espanya), el text escrit."""
    if not address:
        return None
    return address.city.name if address.city else (address.city_name or None)


def get_address_province_name(address):
    """Nom de la província: l'enllaçada o, en una adreça manual, el text escrit (pot ser buit)."""
    if not address:
        return None
    return address.province.name if address.province else (address.province_name or None)


def get_address_country_iso(address):
    return address.country.iso_code if address and address.country else None


def get_address_postal_city(address):
    """«CP Ciutat» sense petar ni deixar «None» si la ciutat és escrita a mà o falta."""
    if not address:
        return None
    return ' '.join(filter(None, [address.postal_code, get_address_city_name(address)])) or None


def get_address_location(address):
    """«CP Ciutat, Província - País» sense deixar «None» si falta ciutat, província o país."""
    location = ' '.join(filter(None, [address.postal_code, get_address_city_name(address)]))
    province = get_address_province_name(address)
    if province:
        location = f"{location}, {province}"
    if address.country:
        location = f"{location} - {address.country}"
    return location


def normalize_address_extra(value):
    return (value or '').strip() or None

def address_extra_filter(address_extra):
    # Les adreces existents poden tenir l'ampliació a NULL, buida o amb espais als extrems
    if address_extra:
        return Q(address_extra__regex=rf'^\s*{re.escape(address_extra)}\s*$')
    return Q(address_extra__isnull=True) | Q(address_extra__regex=r'^\s*$')

def get_address_extra(address):
    return normalize_address_extra(address.address_extra) if address else None

def get_address_extra_suffix(address):
    # L'ampliació (bar, local...) va al final i separada, sense substituir l'edifici
    address_extra = get_address_extra(address)
    return f", {address_extra}" if address_extra else ''

# Blancs que retalla `str.strip()`; l'agrupació de l'OV (BTRIM) ha d'usar els mateixos
NUCLI_BLANK_CHARS = ' \t\n\r\v\f'


def normalize_nucli(value):
    return (value or '').strip() or None

NUCLI_MAX_LENGTH = 255


def clean_nucli(value):
    """Nucli normalitzat per desar-lo; si passa de la longitud del camp, error de validació
    (sense això la BD el rebutja i els camins que ho empassen deixarien el punt sense adreça)."""
    nucli = normalize_nucli(value)
    if nucli and len(nucli) > NUCLI_MAX_LENGTH:
        from rest_framework.exceptions import ValidationError

        raise ValidationError({'nucli': f'Ha de tenir com a màxim {NUCLI_MAX_LENGTH} caràcters.'})
    return nucli


def nucli_filter(nucli):
    # Igual que l'ampliació: NULL, buit o amb espais als extrems equivalen a «sense nucli»
    if nucli:
        return Q(nucli__regex=rf'^\s*{re.escape(nucli)}\s*$')
    return Q(nucli__isnull=True) | Q(nucli__regex=r'^\s*$')

def find_address(**lookup):
    """Primera adreça que coincideix amb els camps donats; el nucli es compara amb `nucli_filter`
    (NULL, buit i espais equivalen a «sense nucli»), igual que a la resta de camins de deduplicació."""
    from coredata.models import Address

    nucli = normalize_nucli(lookup.pop('nucli', None))
    return Address.objects.filter(nucli_filter(nucli), **lookup).order_by('id').first()


def get_or_create_address(**lookup):
    """Com `Address.objects.get_or_create`, però amb el criteri tolerant del nucli."""
    from coredata.models import Address

    existing = find_address(**dict(lookup))
    if existing:
        return existing, False
    lookup['nucli'] = normalize_nucli(lookup.get('nucli'))
    return Address.objects.create(**lookup), True


def get_address_nucli(address):
    return normalize_nucli(address.nucli) if address else None

def get_address_complete_without_city(address, include_extra=True):
    number_display = str(address.street_number) if address.street_number else ''
    
    floor_door = []
    if address.floor:
        floor_door.append(address.floor)
    if address.door:
        floor_door.append(address.door)
    
    return f"{str(address.street)}, {number_display if number_display else ''} {address.building if address.building else ''} {address.stair if address.stair else ''} {'-'.join(floor_door) if floor_door else ''}".strip() + (get_address_extra_suffix(address) if include_extra else '')

def get_address_complete_with_city(address):
    number_display = str(address.street_number) if address.street_number else ''
    
    floor_door = []
    if address.floor:
        floor_door.append(address.floor)
    if address.door:
        floor_door.append(address.door)
    
    address_extra_suffix = get_address_extra_suffix(address)
    nucli = get_address_nucli(address)

    #check if country is Spain or if Address is from SupplyPoint class
    if (address.country and address.country.iso_code == 'ES'):
        address_line = f"{str(address.street)}, {number_display if number_display else ''} {address.building if address.building else ''} {address.stair if address.stair else ''} {'-'.join(floor_door if floor_door else [''])}"
        if address_extra_suffix:
            address_line = address_line.rstrip() + address_extra_suffix
        if nucli:
            address_line = f"{address_line.rstrip()}, {nucli}"
        return f"{address_line}, {address.city}".strip()
    else:
        if address.postal_code:
            postal_code = address.postal_code
        else:
            postal_code = ''
        if address.city:
            city = address.city.name
        else:
            city = ''
        if address.country:
            country = address.country.name
        else:
            country = ''
            
        address_line = f"{address.street}{', ' + str(number_display) if number_display else ''} {address.stair if address.stair else ''} {'-'.join(floor_door)}"
        if address_extra_suffix:
            address_line = address_line.rstrip() + address_extra_suffix
        if nucli:
            address_line = f"{address_line.rstrip()} - {nucli}"
        return f"{address_line} - {postal_code} - {city} - {country}".strip()


def get_address_destination(address):
    if not address:
        return None

    parts = []
    if address.building:
        parts.append(str(address.building).strip())
    if address.stair:
        parts.append(str(address.stair).strip())

    floor_door = []
    if address.floor:
        floor_door.append(str(address.floor).strip())
    if address.door:
        floor_door.append(str(address.door).strip())
    if floor_door:
        parts.append('-'.join(floor_door))

    result = ' '.join(parts).strip()
    return result or None

STREET_NUMBER_FIELDS = ('number', 'number_end', 'number_suffix', 'number_end_suffix')
_STREET_NUMBER_INT_FIELDS = ('number', 'number_end')


def _clean_street_number_value(field, value):
    if value is None or (isinstance(value, str) and value.strip() == ''):
        return None
    if field in _STREET_NUMBER_INT_FIELDS:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    return str(value).strip()


def resolve_street_number(street, number_type, data=None, street_number_id=None):
    """Retorna el número de carrer que correspon a les dades rebudes sense modificar-ne cap d'existent.

    Els números (`StreetNumber`) es comparteixen entre adreces de punts, persones, finques,
    comptadors i bateries: editar-ne un canviaria l'adreça de tots. Si `street_number_id`
    ja correspon a aquestes dades es reaprofita; si no, se'n busca un d'igual o se'n crea un.
    Els camps que no arriben a `data` es mantenen com els del número de `street_number_id`.
    """
    from coredata.models import StreetNumber

    data = data or {}
    current = StreetNumber.objects.filter(id=street_number_id).first() if street_number_id else None
    if street is None:
        street = current.street if current else None
    if number_type is None and current:
        number_type = current.number_type

    values = {}
    for field in STREET_NUMBER_FIELDS:
        raw = data.get(field) if field in data else (getattr(current, field) if current else None)
        values[field] = _clean_street_number_value(field, raw)

    if current and current.street_id == street.id and current.number_type_id == (number_type.id if number_type else None) \
            and all(_clean_street_number_value(f, getattr(current, f)) == values[f] for f in STREET_NUMBER_FIELDS):
        return current

    filters = Q(street=street, number_type=number_type)
    for field, value in values.items():
        if value is None:
            filters &= Q(**{f'{field}__isnull': True}) | (Q(**{field: ''}) if field not in _STREET_NUMBER_INT_FIELDS else Q(pk__in=[]))
        else:
            filters &= Q(**{field: value})
    existing = StreetNumber.objects.filter(filters).order_by('id').first()
    if existing:
        return existing
    return StreetNumber.objects.create(street=street, number_type=number_type, **values)
