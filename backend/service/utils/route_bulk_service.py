"""
Operacions massives sobre rutes: inserir posicions desplaçant les posteriors,
afegir un carrer sencer, importar rutes des d'un Excel/CSV i assignar punts de
subministrament (un a un, per finca o per bateria) a una posició de ruta.

La posició de ruta és del punt de subministrament: aquí no es llegeix ni
s'escriu mai Property.route_position.
"""
import csv
import io
import logging
import re

from django.db import transaction
from django.db.models import F, Max, Q

from coredata.models import PostalCode, Street
from service.models import Property, Route, RoutePosition, RouteZone, SupplyPoint
from service.utils.property_route_service import sync_property_tokens_with_route_position
from service.utils.route_positions_service import build_route_position_token

logger = logging.getLogger(__name__)


class RouteBulkError(ValueError):
    """Error de validació amb un missatge pensat per mostrar a l'usuari."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


# ---------------------------------------------------------------------------
# Posicions
# ---------------------------------------------------------------------------

def next_free_position(route):
    max_position = RoutePosition.objects.filter(route=route).aggregate(m=Max('position'))['m']
    return (max_position or 0) + 1


def count_positions_from(route, from_position):
    return RoutePosition.objects.filter(route=route, position__gte=from_position).count()


def shift_positions(route, from_position, count):
    """Desplaça +count les posicions >= from_position de la ruta i en
    regenera els identificadors. Retorna el nombre de posicions desplaçades."""
    if count <= 0:
        return 0
    qs = RoutePosition.objects.filter(route=route, position__gte=from_position)
    shifted_ids = list(qs.values_list('id', flat=True))
    if not shifted_ids:
        return 0
    qs.update(position=F('position') + count)
    _refresh_tokens(RoutePosition.objects.filter(id__in=shifted_ids).select_related('route'))
    return len(shifted_ids)


def _refresh_tokens(route_positions):
    to_update = []
    positions = list(route_positions)
    for route_position in positions:
        new_token = build_route_position_token(route_position)
        if new_token and route_position.token != new_token:
            route_position.token = new_token
            to_update.append(route_position)
    if to_update:
        RoutePosition.objects.bulk_update(to_update, ['token'])
    for route_position in positions:
        sync_property_tokens_with_route_position(route_position)


def delete_empty_positions(position_ids):
    """Elimina les posicions indicades que s'han quedat sense punts de
    subministrament. Retorna els ids eliminats."""
    position_ids = {pid for pid in position_ids if pid}
    if not position_ids:
        return set()
    empty_ids = set(RoutePosition.objects.filter(
        id__in=position_ids, supply_points__isnull=True,
    ).values_list('id', flat=True))
    RoutePosition.objects.filter(id__in=empty_ids).delete()
    return empty_ids


ADDRESS_FIELDS = (
    'address_street_id', 'address_street_number_id', 'address_postal_code_id',
    'address_city_id', 'latitude', 'longitude',
)


def supply_point_address_values(supply_point):
    """Adreça i coordenades per a una posició nova a partir d'un punt: l'adreça
    del punt i, per al que hi falti, la de la seva finca. Les coordenades, de la
    finca o, si no en té, del comptador."""
    prop = supply_point.property if supply_point.property_id else None
    values = {field: getattr(prop, field, None) for field in ADDRESS_FIELDS}
    address = supply_point.address if supply_point.address_id else None
    if address and address.street_id:
        values['address_street_id'] = address.street_id
        values['address_street_number_id'] = address.street_number_id
        values['address_city_id'] = address.city_id or values['address_city_id']
        postal_code = (address.postal_code or '').strip()
        if postal_code:
            postal_code_id = PostalCode.objects.filter(code=postal_code).values_list('id', flat=True).first()
            if postal_code_id:
                values['address_postal_code_id'] = postal_code_id
    meter = supply_point.meter if supply_point.meter_id else None
    if values['latitude'] is None and meter and meter.latitude is not None:
        values['latitude'] = meter.latitude
        values['longitude'] = meter.longitude
    return values


def address_values_from(source):
    """Adreça d'un punt, d'una finca, d'una bateria o d'una altra posició."""
    if source is None:
        return {}
    if isinstance(source, SupplyPoint):
        return supply_point_address_values(source)
    return {field: getattr(source, field, None) for field in ADDRESS_FIELDS}


def create_position(route, position, name=None, address_source=None, notebook=None, reader_observation=None):
    """Crea una posició de ruta copiant l'adreça de `address_source` (un punt,
    una finca, una bateria o una altra posició) si se n'indica un."""
    route_position = RoutePosition(
        route=route,
        position=position,
        name=name,
        notebook=notebook or None,
        reader_observation=reader_observation or None,
    )
    for field, value in address_values_from(address_source).items():
        setattr(route_position, field, value)
    route_position.token = build_route_position_token(route_position)
    route_position.save()
    return route_position


def _route_label(route):
    if not route:
        return None
    return {'id': route.id, 'token': route.token}


def _street_number_label(street_number):
    if not street_number:
        return ''
    return str(street_number)


# ---------------------------------------------------------------------------
# Assignació de punts a una posició
# ---------------------------------------------------------------------------

def _ids(values):
    result = []
    for value in values or []:
        try:
            result.append(int(value))
        except (TypeError, ValueError):
            raise RouteBulkError(f"Identificador no vàlid: {value}") from None
    return result


def resolve_supply_points(supply_point_ids=None, property_ids=None, cluster_ids=None):
    """Punts de subministrament indicats directament, per finca o per bateria.

    Una finca o una bateria aporta tots els seus punts (també els de baixa,
    perquè si es tornen a donar d'alta siguin a la mateixa parada)."""
    supply_point_ids = _ids(supply_point_ids)
    property_ids = _ids(property_ids)
    cluster_ids = _ids(cluster_ids)
    query = Q(pk__in=[])
    if supply_point_ids:
        query |= Q(id__in=supply_point_ids)
    if property_ids:
        query |= Q(property_id__in=property_ids)
    if cluster_ids:
        query |= Q(cluster_nozzle__cluster_id__in=cluster_ids)
    return SupplyPoint.objects.filter(query).distinct().order_by('id')


def cluster_supply_points(supply_point):
    """Punts de la mateixa bateria que el punt (inclòs ell), o només el punt."""
    cluster_id = (
        supply_point.cluster_nozzle.cluster_id
        if supply_point.cluster_nozzle_id and supply_point.cluster_nozzle else None
    )
    if not cluster_id:
        return SupplyPoint.objects.filter(id=supply_point.id)
    return SupplyPoint.objects.filter(cluster_nozzle__cluster_id=cluster_id).order_by('id')


def shared_route_position(cluster, prop):
    """La posició de ruta comuna dels punts de la bateria o, si no, de la
    finca; None si no n'hi ha o si en tenen més d'una."""
    for filters in (
        {'cluster_nozzle__cluster': cluster} if cluster else None,
        {'property': prop} if prop and prop.pk else None,
    ):
        if not filters:
            continue
        position_ids = set(
            SupplyPoint.objects.filter(**filters, route_position__isnull=False)
            .order_by().values_list('route_position_id', flat=True).distinct()[:2]
        )
        if len(position_ids) == 1:
            return RoutePosition.objects.get(id=position_ids.pop())
        if position_ids:
            return None
    return None


def join_shared_route_position(supply_point):
    """Un punt sense ruta afegit a una bateria (o a una finca) va a la parada
    que comparteixen els altres punts, si en tenen una de sola."""
    if supply_point.route_position_id:
        return supply_point.route_position
    cluster = supply_point.cluster_nozzle.cluster if supply_point.cluster_nozzle_id else None
    prop = supply_point.property if supply_point.property_id else None
    route_position = shared_route_position(cluster, prop)
    if route_position:
        SupplyPoint.objects.filter(id=supply_point.id).update(route_position=route_position)
        supply_point.route_position = route_position
    return route_position


def move_supply_points(supply_points, route_position):
    """Posa els punts a `route_position` (o els treu de ruta amb None) i
    elimina les posicions d'on surten si s'han quedat buides.
    Retorna el nombre de punts moguts."""
    supply_points = SupplyPoint.objects.filter(id__in=[sp.id for sp in supply_points]) \
        if isinstance(supply_points, (list, tuple, set)) else supply_points
    target_id = route_position.id if route_position else None
    to_move = supply_points.exclude(route_position_id=target_id) if target_id else supply_points.filter(
        route_position__isnull=False)
    previous = set(to_move.values_list('route_position_id', flat=True))
    moved = to_move.update(route_position=route_position)
    previous.discard(target_id)
    delete_empty_positions(previous)
    return moved


@transaction.atomic
def assign_supply_points(supply_points, route=None, position_id=None, position=None, name=None,
                         address_source=None):
    """Assigna els punts a una posició de ruta.

    - `position_id`: una posició existent (de qualsevol ruta).
    - Si no, es crea una posició nova a `route`: al número `position`
      (desplaçant les posteriors) o al final de la ruta.
    - Sense ruta ni posició, els punts es treuen de ruta.

    Retorna (posició, nombre de punts moguts).
    """
    supply_points = list(supply_points)
    if not supply_points:
        raise RouteBulkError("No hi ha cap punt de subministrament per assignar.")

    if position_id:
        target = RoutePosition.objects.select_related('route').filter(id=position_id).first()
        if target is None:
            raise RouteBulkError("La posició de ruta no existeix.")
        if route is not None and target.route_id != route.id:
            raise RouteBulkError("La posició no és d'aquesta ruta.")
    elif route is not None:
        # Bloquejada abans de calcular el número: cap altra alta no el pot agafar
        Route.objects.select_for_update().filter(id=route.id).first()
        if position is None:
            position = next_free_position(route)
        elif position < 1:
            raise RouteBulkError("La posició ha de ser 1 o més.")
        elif RoutePosition.objects.filter(route=route, position=position).exists():
            shift_positions(route, position, 1)
        first = address_source or supply_points[0]
        label = name or str(first.property if isinstance(first, SupplyPoint) and first.property_id else first)
        target = create_position(route, position, name=label, address_source=first)
    else:
        target = None

    moved = move_supply_points(supply_points, target)
    if target is not None:
        sync_property_tokens_with_route_position(target)
    return target, moved


def set_supply_point_route(supply_point, route, position=None, position_id=None, include_cluster=False):
    """Assigna la ruta d'un punt (route=None i sense posició el treu de ruta).

    Amb `include_cluster`, s'hi mouen també els altres punts de la seva
    bateria. Si el punt ja és a la ruta i no s'indica cap posició, no es fa res.
    """
    supply_points = list(cluster_supply_points(supply_point)) if include_cluster else [supply_point]
    previous = supply_point.route_position if supply_point.route_position_id else None
    # Ja hi és (i, amb la bateria, tots els seus punts a la mateixa posició): no
    # s'ha de crear cap posició nova
    if (route is not None and not position_id and previous
            and previous.route_id == route.id and position in (None, previous.position)
            and all(sp.route_position_id == previous.id for sp in supply_points)):
        return supply_point
    assign_supply_points(supply_points, route=route, position_id=position_id, position=position)
    supply_point.refresh_from_db(fields=['route_position'])
    return supply_point


# ---------------------------------------------------------------------------
# Afegir un carrer sencer
# ---------------------------------------------------------------------------

PARITY_ALL = 'all'
PARITY_EVEN = 'even'
PARITY_ODD = 'odd'


def _to_int(value):
    if value in (None, ''):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise RouteBulkError(f"Valor numèric no vàlid: {value}") from None


def parse_add_street_params(data):
    street_id = _to_int(data.get('street_id'))
    if not street_id:
        raise RouteBulkError("Cal indicar el carrer.")
    params = {
        'street_id': street_id,
        'number_from': _to_int(data.get('number_from')),
        'number_to': _to_int(data.get('number_to')),
        'parity': data.get('parity') or PARITY_ALL,
        'order': data.get('order') or 'asc',
        'group_by': data.get('group_by') or 'number',
        'insert_at': _to_int(data.get('insert_at')),
        'assigned': data.get('assigned') or 'skip',
    }
    if params['parity'] not in (PARITY_ALL, PARITY_EVEN, PARITY_ODD):
        raise RouteBulkError("Paritat no vàlida.")
    if params['order'] not in ('asc', 'desc'):
        raise RouteBulkError("Ordre no vàlid.")
    if params['group_by'] not in ('number', 'property', 'cluster', 'supply_point'):
        raise RouteBulkError("Agrupació no vàlida.")
    if params['assigned'] not in ('skip', 'move'):
        raise RouteBulkError("Opció de punts assignats no vàlida.")
    if params['insert_at'] is not None and params['insert_at'] < 1:
        raise RouteBulkError("La posició d'inserció ha de ser 1 o més.")
    return params


def _number_matches(number, params):
    filtered = params['number_from'] is not None or params['number_to'] is not None or params['parity'] != PARITY_ALL
    if number is None:
        # Els punts sense número només entren si no es filtra per número.
        return not filtered
    if params['number_from'] is not None and number < params['number_from']:
        return False
    if params['number_to'] is not None and number > params['number_to']:
        return False
    if params['parity'] == PARITY_EVEN and number % 2 != 0:
        return False
    if params['parity'] == PARITY_ODD and number % 2 == 0:
        return False
    return True


def _supply_point_street_number(supply_point):
    """Número de carrer del punt: el de la seva adreça o, si no en té, el de la
    finca."""
    address = supply_point.address if supply_point.address_id else None
    if address and address.street_id:
        return address.street_number
    prop = supply_point.property if supply_point.property_id else None
    return prop.address_street_number if prop else None


def supply_points_on_street(street, number=None, number_suffix=None):
    """Punts actius d'un carrer: per la seva adreça o, si no en tenen, per la
    de la finca. Amb `number` (i `number_suffix`), només els d'aquell número."""
    query = Q(address__street=street) | Q(
        Q(address__isnull=True) | Q(address__street__isnull=True),
        property__address_street=street,
    )
    qs = SupplyPoint.objects.filter(query, is_active=True).select_related(
        'address__street_number', 'property__address_street_number', 'route_position__route',
        'cluster_nozzle__cluster', 'meter',
    ).distinct()
    if number is None:
        return list(qs)
    suffix = (number_suffix or '').strip().lower()
    result = []
    for sp in qs:
        street_number = _supply_point_street_number(sp)
        if not street_number or street_number.number != number:
            continue
        if suffix and (street_number.number_suffix or '').strip().lower() != suffix:
            continue
        result.append(sp)
    return result


def _supply_point_label(supply_point):
    return {
        'id': supply_point.id,
        'token': supply_point.token,
        'name': supply_point.name,
        'property_token': supply_point.property.token if supply_point.property_id else None,
        'cluster_token': (
            supply_point.cluster_nozzle.cluster.token
            if supply_point.cluster_nozzle_id and supply_point.cluster_nozzle.cluster_id else None
        ),
        'meter_code': supply_point.meter.code if supply_point.meter_id else None,
        'address': str(supply_point.address) if supply_point.address_id else None,
    }


def build_add_street_plan(route, params):
    street = Street.objects.filter(id=params['street_id']).first()
    if not street:
        raise RouteBulkError("El carrer no existeix.")

    supply_points = []
    for sp in supply_points_on_street(street):
        street_number = _supply_point_street_number(sp)
        if _number_matches(street_number.number if street_number else None, params):
            supply_points.append((sp, street_number))

    def sort_key(item):
        sp, sn = item
        number = sn.number if sn and sn.number is not None else None
        return (
            number is None,
            number if number is not None else 0,
            (sn.number_suffix or '') if sn else '',
            (sp.property.token or '') if sp.property_id else '',
            sp.token or '',
            sp.id,
        )

    supply_points.sort(key=sort_key)
    if params['order'] == 'desc':
        # Els punts sense número queden sempre al final.
        numbered = [i for i in supply_points if not sort_key(i)[0]]
        supply_points = numbered[::-1] + [i for i in supply_points if sort_key(i)[0]]

    groups = []
    group_index = {}
    for sp, street_number in supply_points:
        group_by = params['group_by']
        if group_by == 'number' and street_number:
            key = ('n', street_number.id)
        elif group_by == 'property' and sp.property_id:
            key = ('p', sp.property_id)
        elif group_by == 'cluster' and sp.cluster_nozzle_id and sp.cluster_nozzle.cluster_id:
            key = ('c', sp.cluster_nozzle.cluster_id)
        elif group_by == 'number' and sp.property_id:
            key = ('p', sp.property_id)
        else:
            key = ('s', sp.id)
        if key not in group_index:
            group_index[key] = len(groups)
            label = f"{street} {_street_number_label(street_number)}".strip()
            groups.append({'label': label, 'supply_points': []})
        groups[group_index[key]]['supply_points'].append(sp)

    insert_at = params['insert_at']
    start = insert_at if insert_at is not None else next_free_position(route)
    totals = {'positions': 0, 'supply_points': 0, 'moved': 0, 'skipped': 0}
    plan_positions = []
    position = start
    for group in groups:
        items = []
        for sp in group['supply_points']:
            current_route = sp.route_position.route if sp.route_position_id and sp.route_position else None
            if current_route and current_route.id == route.id:
                action = 'skip'
            elif current_route and params['assigned'] == 'skip':
                action = 'skip'
            elif current_route:
                action = 'move'
            else:
                action = 'add'
            items.append({'supply_point': sp, 'action': action, 'current_route': current_route})
        active = [i for i in items if i['action'] != 'skip']
        totals['skipped'] += len(items) - len(active)
        group_position = None
        if active:
            group_position = position
            position += 1
            totals['positions'] += 1
            totals['supply_points'] += len(active)
            totals['moved'] += sum(1 for i in active if i['action'] == 'move')
        plan_positions.append({'position': group_position, 'label': group['label'], 'items': items})

    shift = count_positions_from(route, start) if insert_at is not None and totals['positions'] else 0
    return {
        'route': route,
        'street': street,
        'insert_at': start,
        'shift': shift,
        'positions': plan_positions,
        'totals': totals,
    }


def serialize_add_street_plan(plan):
    return {
        'insert_at': plan['insert_at'],
        'shift': plan['shift'],
        'positions': [
            {
                'position': group['position'],
                'label': group['label'],
                'supply_points': [
                    {
                        **_supply_point_label(item['supply_point']),
                        'current_route': _route_label(item['current_route']),
                        'action': item['action'],
                    }
                    for item in group['items']
                ],
            }
            for group in plan['positions']
        ],
        'totals': plan['totals'],
    }


@transaction.atomic
def apply_add_street_plan(plan):
    route = plan['route']
    groups = [g for g in plan['positions'] if g['position'] is not None]
    if not groups:
        return {'created_positions': 0, 'assigned_supply_points': 0, 'moved': 0,
                'skipped': plan['totals']['skipped']}

    if plan['shift']:
        shift_positions(route, plan['insert_at'], len(groups))

    assigned = 0
    for group in groups:
        active = [i['supply_point'] for i in group['items'] if i['action'] != 'skip']
        route_position = create_position(route, group['position'], name=group['label'], address_source=active[0])
        # Les posicions d'on surten els punts no queden buides a l'altra ruta.
        move_supply_points(active, route_position)
        assigned += len(active)
        sync_property_tokens_with_route_position(route_position)

    return {
        'created_positions': len(groups),
        'assigned_supply_points': assigned,
        'moved': plan['totals']['moved'],
        'skipped': plan['totals']['skipped'],
    }


# ---------------------------------------------------------------------------
# Importació de rutes (Excel / CSV)
# ---------------------------------------------------------------------------

IMPORT_COLUMNS = [
    'route_token', 'route_name', 'route_zone', 'position', 'property_token',
    'supply_point_token', 'street', 'street_number', 'notebook', 'reader_observation',
]

IMPORT_COLUMN_HELP = {
    'route_token': "Identificador de la ruta (obligatori). Si no existeix, es crea.",
    'route_name': "Nom de la ruta (només per a rutes noves).",
    'route_zone': "Identificador o nom de la zona (només per a rutes noves).",
    'position': "Número de posició. Les files amb la mateixa ruta i posició van a la mateixa parada.",
    'property_token': "Identificador de la finca: hi van tots els seus punts de subministrament.",
    'supply_point_token': "Identificador del punt de subministrament: només aquest punt va a la posició.",
    'street': "Carrer (identificador o nom), si no s'indica finca ni punt: hi van els punts del carrer (i número).",
    'street_number': "Número del carrer, amb 'street'.",
    'notebook': "Llibreta de la posició.",
    'reader_observation': "Observació per al lector.",
}

COLUMN_ALIASES = {
    'ruta': 'route_token', 'route': 'route_token', 'nom_ruta': 'route_name', 'zona': 'route_zone',
    'posicio': 'position', 'posició': 'position', 'finca': 'property_token', 'property': 'property_token',
    'punt': 'supply_point_token', 'supply_point': 'supply_point_token', 'punt_subministrament': 'supply_point_token',
    'carrer': 'street', 'numero': 'street_number', 'número': 'street_number', 'llibreta': 'notebook',
    'observacio': 'reader_observation', 'observació': 'reader_observation',
}

MODE_APPEND = 'append'
MODE_REPLACE = 'replace'


def _normalize_header(value):
    key = re.sub(r'\s+', '_', str(value or '').strip().lower())
    return COLUMN_ALIASES.get(key, key)


def _cell_str(value):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _read_raw_rows(name, content):
    if name.endswith('.xlsx') or name.endswith('.xlsm'):
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        sheet = workbook.worksheets[0]
        raw_rows = [[_cell_str(c) for c in row] for row in sheet.iter_rows(values_only=True)]
    elif name.endswith('.xls'):
        import pandas as pd
        frame = pd.read_excel(io.BytesIO(content), header=None, dtype=object)
        raw_rows = [[_cell_str(None if pd.isna(c) else c) for c in row] for row in frame.values.tolist()]
    else:  # .csv o .txt
        try:
            text = content.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = content.decode('latin-1')
        sample = text[:4096]
        delimiter = ';' if sample.count(';') >= sample.count(',') else ','
        raw_rows = [[_cell_str(c) for c in row] for row in csv.reader(io.StringIO(text), delimiter=delimiter)]
    return raw_rows


def read_import_file(uploaded_file):
    """Retorna una llista de (número de fila, dict) amb les columnes normalitzades."""
    name = (getattr(uploaded_file, 'name', '') or '').lower()
    content = uploaded_file.read()
    if not name.endswith(('.xlsx', '.xlsm', '.xls', '.csv', '.txt')):
        raise RouteBulkError("Format no suportat. Fes servir .xlsx, .xls o .csv.")
    try:
        raw_rows = _read_raw_rows(name, content)
    except Exception:
        # El detall de l'error de lectura només va al log, no a la resposta.
        logger.exception("No s'ha pogut llegir el fitxer d'importació de rutes")
        raise RouteBulkError("No s'ha pogut llegir el fitxer. Comprova que no estigui malmès.") from None

    if not raw_rows:
        raise RouteBulkError("El fitxer és buit.")
    headers = [_normalize_header(h) for h in raw_rows[0]]
    if 'route_token' not in headers:
        raise RouteBulkError("Falta la columna obligatòria 'route_token'.")
    rows = []
    for index, raw in enumerate(raw_rows[1:], start=2):
        if not any(raw):
            continue
        row = {header: (raw[i] if i < len(raw) else '') for i, header in enumerate(headers) if header}
        rows.append((index, row))
    return rows


def build_import_template():
    from openpyxl import Workbook
    from openpyxl.styles import Font

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Rutes'
    sheet.append(IMPORT_COLUMNS)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for column in sheet.columns:
        sheet.column_dimensions[column[0].column_letter].width = 22
    help_sheet = workbook.create_sheet('Instruccions')
    help_sheet.append(['Columna', 'Descripció'])
    for cell in help_sheet[1]:
        cell.font = Font(bold=True)
    for column in IMPORT_COLUMNS:
        help_sheet.append([column, IMPORT_COLUMN_HELP[column]])
    help_sheet.append([])
    help_sheet.append(['Mode afegir', "Les posicions del fitxer s'afegeixen al final de cada ruta, en l'ordre de la columna position."])
    help_sheet.append(['Mode substituir', "Es buiden les rutes del fitxer i es creen les posicions amb els números indicats."])
    help_sheet.column_dimensions['A'].width = 22
    help_sheet.column_dimensions['B'].width = 100
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def _find_street(value):
    streets = list(Street.objects.filter(token=value)[:2])
    if not streets:
        streets = list(Street.objects.filter(name__iexact=value)[:2])
    if len(streets) > 1:
        return None, f"Hi ha més d'un carrer '{value}'; fes servir l'identificador."
    if not streets:
        return None, f"Carrer '{value}' no trobat."
    return streets[0], None


def _find_zone(value):
    if not value:
        return None
    return (RouteZone.objects.filter(token=value, is_active=True).first()
            or RouteZone.objects.filter(name__iexact=value, is_active=True).first())


def build_import_plan(rows, mode):
    if mode not in (MODE_APPEND, MODE_REPLACE):
        raise RouteBulkError("Mode no vàlid.")

    route_tokens = {row.get('route_token') for _, row in rows if row.get('route_token')}
    routes = {r.token: r for r in Route.objects.filter(token__in=route_tokens, is_active=True)}
    property_tokens = {row.get('property_token') for _, row in rows if row.get('property_token')}
    supply_point_tokens = {row.get('supply_point_token') for _, row in rows if row.get('supply_point_token')}

    properties_by_token = {}
    for prop in Property.objects.filter(token__in=property_tokens, is_active=True):
        properties_by_token.setdefault(prop.token, []).append(prop)
    supply_points_by_token = {}
    for sp in (SupplyPoint.objects.filter(token__in=supply_point_tokens, is_active=True)
               .select_related('route_position__route', 'property')):
        supply_points_by_token.setdefault(sp.token, []).append(sp)

    plan_rows = []
    new_routes = {}
    seen_supply_points = {}
    position_keys = set()

    for row_number, row in rows:
        route_token = row.get('route_token', '')
        position_raw = row.get('position', '')
        entry = {
            'row': row_number,
            'route_token': route_token,
            'position': None,
            'target': '',
            'status': 'ok',
            'action': 'none',
            'message': '',
            'supply_points': [],
            'address_source': None,
            'data': row,
        }
        plan_rows.append(entry)
        messages = []
        warn = False

        def error(message):
            entry['status'] = 'error'
            entry['message'] = message

        if not route_token:
            error("Falta l'identificador de la ruta.")
            continue
        try:
            entry['position'] = _to_int(position_raw)
        except ValueError:
            error(f"Posició no vàlida: {position_raw}")
            continue
        if entry['position'] is not None and entry['position'] < 1:
            error("La posició ha de ser 1 o més.")
            continue

        if row.get('supply_point_token'):
            token = row['supply_point_token']
            entry['target'] = f"punt {token}"
            found = supply_points_by_token.get(token, [])
            if not found:
                error(f"Punt de subministrament '{token}' no trobat.")
                continue
            if len(found) > 1:
                error(f"Hi ha més d'un punt de subministrament '{token}'.")
                continue
            sps = found
        elif row.get('property_token'):
            token = row['property_token']
            entry['target'] = f"finca {token}"
            found = properties_by_token.get(token, [])
            if not found:
                error(f"Finca '{token}' no trobada.")
                continue
            if len(found) > 1:
                error(f"Hi ha més d'una finca '{token}'.")
                continue
            entry['address_source'] = found[0]
            sps = list(SupplyPoint.objects.filter(property=found[0], is_active=True)
                       .select_related('route_position__route', 'property').order_by('id'))
            if not sps:
                error(f"La finca '{token}' no té punts de subministrament actius.")
                continue
        elif row.get('street'):
            street, street_error = _find_street(row['street'])
            if street_error:
                error(street_error)
                continue
            number_raw = row.get('street_number', '')
            entry['target'] = f"{street} {number_raw}".strip()
            number = suffix = None
            if number_raw:
                match = re.match(r'^\s*(\d+)\s*(.*)$', number_raw)
                if not match:
                    error(f"Número de carrer no vàlid: {number_raw}")
                    continue
                number, suffix = int(match.group(1)), match.group(2).strip()
            sps = supply_points_on_street(street, number, suffix)
            if not sps:
                error(f"No hi ha punts de subministrament a {entry['target']}.")
                continue
        else:
            error("Cal indicar una finca, un punt de subministrament o un carrer.")
            continue

        duplicated = [sp for sp in sps if sp.id in seen_supply_points]
        if duplicated:
            error(f"El punt {duplicated[0].token or duplicated[0].id} ja apareix a la fila "
                  f"{seen_supply_points[duplicated[0].id]}.")
            continue
        for sp in sps:
            seen_supply_points[sp.id] = row_number
        entry['supply_points'] = sps
        moved = [sp for sp in sps if sp.route_position_id and sp.route_position.route_id
                 and sp.route_position.route.token != route_token]
        entry['action'] = 'move' if moved else 'add'
        if moved:
            messages.append(f"Es mouran {len(moved)} punts d'una altra ruta.")
            warn = True

        # La ruta nova es crea amb la primera fila vàlida que la fa servir:
        # les files amb error no creen rutes.
        if route_token not in routes and route_token not in new_routes:
            zone_value = row.get('route_zone', '')
            zone = _find_zone(zone_value)
            if zone_value and not zone:
                messages.append(f"Zona '{zone_value}' no trobada: la ruta es crearà sense zona.")
                warn = True
            new_routes[route_token] = {'name': row.get('route_name') or route_token, 'zone': zone}
            entry['action'] = 'create_route'
            messages.insert(0, "Es crearà la ruta.")

        position_keys.add((route_token, entry['position'] if entry['position'] is not None else ('row', row_number)))
        entry['status'] = 'warning' if warn else 'ok'
        entry['message'] = ' '.join(messages)

    valid = [r for r in plan_rows if r['status'] != 'error']
    totals = {
        'rows': len(plan_rows),
        'ok': sum(1 for r in plan_rows if r['status'] == 'ok'),
        'warnings': sum(1 for r in plan_rows if r['status'] == 'warning'),
        'errors': sum(1 for r in plan_rows if r['status'] == 'error'),
        'new_routes': len(new_routes),
        'positions': len(position_keys),
        'supply_points': sum(len(r['supply_points']) for r in valid),
    }
    return {'mode': mode, 'rows': plan_rows, 'routes': routes, 'new_routes': new_routes, 'totals': totals}


def serialize_import_plan(plan):
    return {
        'rows': [
            {
                'row': r['row'],
                'route_token': r['route_token'],
                'position': r['position'],
                'target': r['target'],
                'status': r['status'],
                'action': r['action'],
                'message': r['message'],
            }
            for r in plan['rows']
        ],
        'totals': plan['totals'],
    }


def _clear_route(route):
    """Buida una ruta (mode substituir): treu els punts de les seves posicions
    i les elimina."""
    positions = RoutePosition.objects.filter(route=route)
    SupplyPoint.objects.filter(route_position__in=positions).update(route_position=None)
    positions.delete()


@transaction.atomic
def apply_import_plan(plan):
    routes = dict(plan['routes'])
    routes_created = 0
    for token, data in plan['new_routes'].items():
        routes[token] = Route.objects.create(token=token, name=data['name'], route_zone=data['zone'])
        routes_created += 1

    valid = [r for r in plan['rows'] if r['status'] != 'error']
    by_route = {}
    for entry in valid:
        by_route.setdefault(entry['route_token'], []).append(entry)

    positions_created = 0
    supply_points_assigned = 0

    for token, entries in by_route.items():
        route = routes[token]
        if plan['mode'] == MODE_REPLACE and token not in plan['new_routes']:
            _clear_route(route)

        # Agrupa per posició mantenint l'ordre del fitxer; les files sense
        # posició són cadascuna una parada pròpia, després de les numerades.
        groups = {}
        for entry in entries:
            key = entry['position'] if entry['position'] is not None else ('row', entry['row'])
            groups.setdefault(key, []).append(entry)
        numbered = sorted([k for k in groups if not isinstance(k, tuple)])
        unnumbered = [k for k in groups if isinstance(k, tuple)]

        if plan['mode'] == MODE_REPLACE:
            assigned_numbers = {k: k for k in numbered}
            next_number = (max(numbered) if numbered else 0) + 1
        else:
            next_number = next_free_position(route)
            assigned_numbers = {}
            for k in numbered:
                assigned_numbers[k] = next_number
                next_number += 1
        for k in unnumbered:
            assigned_numbers[k] = next_number
            next_number += 1

        for key in numbered + unnumbered:
            group = groups[key]
            first = group[0]
            route_position = create_position(
                route,
                assigned_numbers[key],
                name=first['target'] or None,
                address_source=first['address_source'] or first['supply_points'][0],
                notebook=first['data'].get('notebook'),
                reader_observation=first['data'].get('reader_observation'),
            )
            positions_created += 1
            supply_points = [sp for e in group for sp in e['supply_points']]
            # Les posicions d'on surten els punts s'eliminen si queden buides.
            move_supply_points(supply_points, route_position)
            supply_points_assigned += len(supply_points)
            sync_property_tokens_with_route_position(route_position)

    return {
        'routes_created': routes_created,
        'positions_created': positions_created,
        'supply_points_assigned': supply_points_assigned,
        'skipped': plan['totals']['errors'],
    }
