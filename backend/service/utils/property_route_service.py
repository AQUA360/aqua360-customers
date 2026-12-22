import re
from django.db import transaction
from coredata.models import Street, StreetNumber
from service.models import Route, RoutePosition, SupplyPoint


# True si una instal·lació substitueix el ganxo (bloc del final del mòdul). Per
# defecte no fa res i els desplaçaments en bloc se'l poden saltar.
SYNC_PROPERTY_TOKENS_PERSONALIZED = False


def sync_property_tokens_with_route_position(route_position):
    """No-op per defecte. Es pot personalitzar per client (veure el bloc
    try/except al final del mòdul) per fer que l'identificador (token) de
    les finques d'una posició de ruta segueixi el patró número_ruta_posició.
    """
    pass

def extract_integer_from_street_number(street_number):
    if street_number is None:
        return None
    if isinstance(street_number, int):
        return street_number
    street_number_str = str(street_number)
    match = re.search(r'\d+', street_number_str)
    if match:
        return int(match.group())
    return None

def clean_street_name_for_search(street_name):
    if not street_name:
        return street_name
    clean_name = street_name.strip()
    if ',' in clean_name:
        clean_name = clean_name.split(',', 1)[0].strip()
    combined_pattern = r'^\s*(C|AV|AVENIDA|CARRER|PL|PLAZA|PG|PASSEIG|PS)[./\s]+(D\'|DE\s+|DEL\s+|DE\s+LA\s+|DE\s+LES\s+|DE\s+ELS\s+)'
    clean_name = re.sub(combined_pattern, '', clean_name, flags=re.IGNORECASE)
    if '/' in clean_name or '.' in clean_name:
        part = clean_name.split('/', 1)[1].strip() if '/' in clean_name else clean_name.split('.', 1)[1].strip()
        clean_name = part.strip()
    street_type_pattern = r'^\s*(C|AV|AVENIDA|CARRER|PL|PLAZA|PG|PASSEIG|PS)\s*[./\s]*\s*'
    clean_name = re.sub(street_type_pattern, '', clean_name, flags=re.IGNORECASE)
    preposition_pattern = r'^\s*(D\'|DE\s+|DEL\s+|DE\s+LA\s+|DE\s+LES\s+|DE\s+ELS\s+)'
    clean_name = re.sub(preposition_pattern, '', clean_name, flags=re.IGNORECASE)
    return clean_name.strip()

def _street_number_value(street_number_id):
    """Número enter d'un número de carrer, o None."""
    if not street_number_id:
        return None
    return StreetNumber.objects.filter(id=street_number_id).values_list('number', flat=True).first()


def _goes_after(neighbours, index, target_number):
    """True si el número nou va després de la parada `index` de `neighbours`
    (números en l'ordre de la ruta); False si va abans. Mana el tram on el
    número queda entre dues parades; si no n'hi ha cap, va a la banda oposada a
    la veïna que hi ha (el número és a un extrem del carrer)."""
    nearest = neighbours[index]
    previous = neighbours[index - 1] if index > 0 else None
    following = neighbours[index + 1] if index + 1 < len(neighbours) else None
    if target_number == nearest:
        return True
    if following is not None and min(nearest, following) <= target_number <= max(nearest, following):
        return True
    if previous is not None and min(previous, nearest) <= target_number <= max(previous, nearest):
        return False
    if previous is None and following is not None:
        return False
    if previous is None:
        return target_number > nearest
    return True


def _insertion_position(candidates, target_number):
    """(ruta, posició) on posar una parada nova entre les parades `candidates`
    (de rutes que passen pel mateix carrer). Es tria la parada amb el número
    més proper de la mateixa vorera (parells o senars; si no n'hi ha, de
    qualsevol) i la nova va just abans o just després, segons les seves veïnes.
    Sense número comparable, va després de la darrera parada del carrer a la
    primera ruta (per ordre d'id).

    Les parades sense posició, o a la 0 (altes antigues sense col·locar), només
    diuen quina ruta passa pel carrer: si no n'hi ha cap més, la nova va al
    final de la ruta."""
    placed = [rp for rp in candidates if rp.position]
    if not placed:
        from .route_bulk_service import next_free_position
        route = min(candidates, key=lambda rp: rp.route_id).route
        return route, next_free_position(route)
    stops = [(rp, rp.address_street_number.number if rp.address_street_number_id else None)
             for rp in placed]
    stops.sort(key=lambda item: (item[0].route_id, item[0].position, item[0].id))
    numbered = [item for item in stops if item[1] is not None]
    if target_number is None or not numbered:
        route_id = stops[0][0].route_id
        last = [rp for rp, _ in stops if rp.route_id == route_id][-1]
        return last.route, last.position + 1
    same_side = [item for item in numbered if item[1] % 2 == target_number % 2] or numbered
    nearest, _ = min(
        same_side, key=lambda item: (abs(item[1] - target_number), item[0].route_id, item[0].position))
    in_route = [item for item in same_side if item[0].route_id == nearest.route_id]
    if len(in_route) == 1:
        # Sense veïnes de la seva vorera, el sentit del tram el donen totes les parades
        in_route = [item for item in numbered if item[0].route_id == nearest.route_id]
    index = next(i for i, item in enumerate(in_route) if item[0].id == nearest.id)
    goes_after = _goes_after([number for _, number in in_route], index, target_number)
    return nearest.route, nearest.position + (1 if goes_after else 0)


def _route_candidates(address_values):
    """(parades de ruta amb una adreça semblant, número de carrer a comparar).
    Primer les del mateix carrer i població; si no n'hi ha, les d'un carrer amb
    un nom semblant (sense número: no és comparable)."""
    street_id = address_values.get('address_street_id')
    city_id = address_values.get('address_city_id')
    if not street_id or not city_id:
        return [], None
    base = RoutePosition.objects.filter(
        address_city_id=city_id, route__isnull=False
    ).select_related('route', 'address_street_number')
    candidates = list(base.filter(address_street_id=street_id))
    if candidates:
        return candidates, extract_integer_from_street_number(
            _street_number_value(address_values.get('address_street_number_id')))
    street = Street.objects.filter(id=street_id).first()
    clean_name = clean_street_name_for_search(street.name) if street else None
    if not clean_name:
        return [], None
    return list(base.filter(address_street__name__icontains=clean_name)), None


def _find_route_insertion(address_values):
    """On posar un punt nou segons les adreces semblants: (ruta, posició) o
    None."""
    candidates, target_number = _route_candidates(address_values)
    return _insertion_position(candidates, target_number) if candidates else None


def _find_locked_route_insertion(address_values):
    """Com `_find_route_insertion`, amb les rutes candidates bloquejades fins al
    final de la transacció: dues altes alhora no poden calcular la mateixa
    posició. Es bloquegen per ordre d'id per evitar bloquejos creuats i les
    parades es tornen a llegir un cop bloquejades."""
    candidates, _ = _route_candidates(address_values)
    route_ids = {rp.route_id for rp in candidates}
    if not route_ids:
        return None
    list(Route.objects.select_for_update().filter(id__in=route_ids).order_by('id'))
    candidates, target_number = _route_candidates(address_values)
    candidates = [rp for rp in candidates if rp.route_id in route_ids]
    return _insertion_position(candidates, target_number) if candidates else None


def auto_assign_route_to_supply_points(supply_points, address_values):
    """Els punts sense posició de ruta van a una posició nova d'una ruta que
    ja passa pel mateix carrer, al costat de les parades de números veïns (la
    mateixa parada per a tots). L'Ident. de la posició segueix el seu ordre a
    la ruta. Retorna la posició creada o None."""
    from .route_positions_service import build_route_position_token, make_room_for_position
    pending_ids = [sp.id for sp in supply_points if not sp.route_position_id]
    if not pending_ids:
        return None
    with transaction.atomic():
        insertion = _find_locked_route_insertion(address_values)
        if not insertion:
            return None
        # Una altra petició pot haver assignat els punts mentre s'esperava la ruta
        pending_ids = list(SupplyPoint.objects.select_for_update().filter(
            id__in=pending_ids, route_position__isnull=True).values_list('id', flat=True))
        if not pending_ids:
            return None
        route, position = insertion
        make_room_for_position(route.id, position)
        new_rp = RoutePosition(position=position, route=route, **address_values)
        new_rp.token = build_route_position_token(new_rp)
        new_rp.save()
        SupplyPoint.objects.filter(id__in=pending_ids).update(route_position=new_rp)
    sync_property_tokens_with_route_position(new_rp)
    return new_rp


def auto_assign_route_to_property(property_obj):
    """Els punts de la finca sense ruta van a una ruta que ja passa pel seu
    carrer. La finca no es modifica."""
    supply_points = list(property_obj.supply_points.filter(route_position__isnull=True))
    address_values = {
        'address_street_id': property_obj.address_street_id,
        'address_street_number_id': property_obj.address_street_number_id,
        'address_city_id': property_obj.address_city_id,
        'address_postal_code_id': property_obj.address_postal_code_id,
        'latitude': property_obj.latitude,
        'longitude': property_obj.longitude,
    }
    return auto_assign_route_to_supply_points(supply_points, address_values)


def auto_assign_route_to_supply_point(supply_point):
    """Si el punt no té ruta, el posa a una ruta que ja passa pel seu carrer."""
    if supply_point.route_position_id:
        return supply_point.route_position
    from service.utils.route_bulk_service import supply_point_address_values
    new_rp = auto_assign_route_to_supply_points(
        [supply_point], supply_point_address_values(supply_point))
    if new_rp is not None:
        # El punt s'ha desat amb update(): la instància també ha de tenir la posició
        supply_point.route_position = new_rp
    return new_rp


# AVÍS PERSONALITZACIÓ: el *_personalized.py que es carrega aquí no és en aquest
# repositori, sinó que és una còpia pròpia d'algunes instal·lacions. Si canvies una
# funció que pot substituir, revisa'n també les còpies: el canvi d'aquí no els arriba.
# Permet personalitzar per client: si existeix property_route_service_personalized,
# s'usa la seva sync_property_tokens_with_route_position en lloc de la d'aquest mòdul.
try:
    from service.utils import property_route_service_personalized
    if hasattr(property_route_service_personalized, 'sync_property_tokens_with_route_position'):
        sync_property_tokens_with_route_position = property_route_service_personalized.sync_property_tokens_with_route_position
        SYNC_PROPERTY_TOKENS_PERSONALIZED = True
except ImportError:
    pass
