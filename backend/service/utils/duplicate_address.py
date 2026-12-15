"""Cerca d'escomeses i sol·licituds d'escomesa a la mateixa adreça exacta (avís no bloquejant).

Adreça exacta = mateix carrer, número i municipi, i el mateix detall: l'ampliació (`address_extra`)
de l'escomesa o edifici/escala/pis/porta de la sol·licitud. NULL, buit i espais equivalen a «sense».
Els números S/N no avisen mai, perquè no identifiquen una adreça concreta.
"""
import re

from django.db.models import Q

from coredata.models import StreetNumber
from coredata.utils.address_utils import address_extra_filter, normalize_address_extra
from service.models import Connection, ConnectionRequest

MAX_DUPLICATES = 5
# Estats que ja no compten: escomesa tapada; sol·licitud rebutjada o instal·lada (comparats com a text)
CLOSED_CONNECTION_STATUS_TOKENS = ('3',)
CLOSED_REQUEST_STATUS_TOKENS = ('-1', '1')
REQUEST_DETAIL_FIELDS = ('building', 'stair', 'floor', 'door')


def _text_filter(field, value):
    # Igual que `address_extra_filter`, però per a qualsevol camp de text
    if value:
        return Q(**{f'{field}__regex': rf'^\s*{re.escape(value)}\s*$'})
    return Q(**{f'{field}__isnull': True}) | Q(**{f'{field}__regex': r'^\s*$'})


def _matching_number_ids(street_number):
    """Ids dels números iguals a l'indicat: el mateix id i els que tenen els mateixos valors."""
    filters = Q(street_id=street_number.street_id, number_type_id=street_number.number_type_id)
    for field in ('number', 'number_end', 'number_suffix', 'number_end_suffix'):
        value = getattr(street_number, field)
        if isinstance(value, str):
            value = value.strip() or None
        if field in ('number', 'number_end'):
            filters &= Q(**{field: value}) if value is not None else Q(**{f'{field}__isnull': True})
        else:
            filters &= _text_filter(field, value)
    ids = set(StreetNumber.objects.filter(filters).values_list('id', flat=True))
    ids.add(street_number.id)
    return ids


def _to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _address_complete(instance, extra=None):
    text = str(instance.address_street) if instance.address_street_id else ''
    if instance.address_street_number_id:
        text += ", " + str(instance.address_street_number)
    return f"{text} {extra}" if extra else text


def find_duplicate_addresses(params, kind, exclude_connection_id=None, exclude_request_id=None,
                             include_connections=True, include_requests=True):
    """`params`: dict amb street, street_number, postal_code, city (ids) i address_extra (kind='connection')
    o building/stair/floor/door (kind='request'). Retorna {'count', 'duplicates'} (màxim MAX_DUPLICATES).
    `include_*`: només es consulten els models que l'usuari pot llegir."""
    empty = {'count': 0, 'duplicates': []}
    street_id = _to_int(params.get('street'))
    number_id = _to_int(params.get('street_number'))
    if not street_id or not number_id:
        return empty
    street_number = StreetNumber.objects.select_related('number_type').filter(id=number_id, street_id=street_id).first()
    if not street_number or (street_number.number_type and street_number.number_type.type == 'SN'):
        return empty

    address_filter = Q(address_street_id=street_id, address_street_number_id__in=_matching_number_ids(street_number))
    for param, field in (('city', 'address_city_id'), ('postal_code', 'address_postal_code_id')):
        value = _to_int(params.get(param))
        if value:
            address_filter &= Q(**{field: value})

    if kind == 'connection':
        extra = normalize_address_extra(params.get('address_extra'))
        details = {}
        connection_filter = address_extra_filter(extra)
        request_has_detail = bool(extra)
    else:
        details = {name: normalize_address_extra(params.get(name)) for name in REQUEST_DETAIL_FIELDS}
        connection_filter = None
        request_has_detail = any(details.values())
        extra = None

    connections = Connection.objects.filter(address_filter, is_active=True).exclude(
        status__token__in=CLOSED_CONNECTION_STATUS_TOKENS)
    requests = ConnectionRequest.objects.filter(address_filter, is_active=True, connection__isnull=True).exclude(
        status__token__in=CLOSED_REQUEST_STATUS_TOKENS)

    if kind == 'connection':
        connections = connections.filter(connection_filter)
        # La sol·licitud no té ampliació: només coincideix si l'escomesa tampoc en té i la sol·licitud no té detall
        requests = requests.none() if request_has_detail else _without_request_detail(requests)
    else:
        # L'escomesa no té edifici/escala/pis/porta: només coincideix si la sol·licitud no en té
        connections = connections.none() if request_has_detail else connections.filter(address_extra_filter(None))
        for name, value in details.items():
            requests = requests.filter(_text_filter(f'address_{name}', value))

    exclude_connection_id = _to_int(exclude_connection_id)
    exclude_request_id = _to_int(exclude_request_id)
    if exclude_connection_id:
        connections = connections.exclude(id=exclude_connection_id)
        requests = requests.exclude(connection_id=exclude_connection_id)
    if exclude_request_id:
        requests = requests.exclude(id=exclude_request_id)
        connections = connections.exclude(connectionrequest__id=exclude_request_id)

    if not include_connections:
        connections = connections.none()
    if not include_requests:
        requests = requests.none()

    connections = connections.select_related('exploitation', 'address_street', 'address_street_number').distinct().order_by('id')
    requests = requests.select_related('exploitation', 'address_street', 'address_street_number').order_by('id')

    duplicates = []
    for item in connections[:MAX_DUPLICATES]:
        duplicates.append(_serialize(item, 'connection', _address_complete(item, normalize_address_extra(item.address_extra))))
    for item in requests[:MAX_DUPLICATES]:
        duplicates.append(_serialize(item, 'request', _address_complete(item)))
    count = connections.count() + requests.count()
    return {'count': count, 'duplicates': duplicates[:MAX_DUPLICATES]}


def _without_request_detail(requests):
    for name in REQUEST_DETAIL_FIELDS:
        requests = requests.filter(_text_filter(f'address_{name}', None))
    return requests


def _serialize(item, kind, address_complete):
    return {
        'id': item.id,
        'token': item.token,
        'kind': kind,
        'exploitation_name': item.exploitation.name if item.exploitation_id else None,
        'address_complete': address_complete,
    }
