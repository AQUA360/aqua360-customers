import re
from django.db import transaction
from coredata.models import Street, StreetNumber
from service.models import RoutePosition, SupplyPoint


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


def _insertion_position(candidates, target_number):
    """(ruta, posició) on posar una parada nova entre les parades `candidates`
    (de rutes que passen pel mateix carrer). Es tria la parada amb el número
    més proper i la nova va just abans o just després, segons el sentit en què
    la ruta recorre el carrer. Sense número comparable, va després de la
    darrera parada del carrer a la primera ruta (per ordre d'id)."""
    stops = [(rp, rp.address_street_number.number if rp.address_street_number_id else None)
             for rp in candidates]
    stops.sort(key=lambda item: (item[0].route_id, item[0].position, item[0].id))
    numbered = [item for item in stops if item[1] is not None]
    if target_number is None or not numbered:
        route_id = stops[0][0].route_id
        last = [rp for rp, _ in stops if rp.route_id == route_id][-1]
        return last.route, last.position + 1
    nearest, nearest_number = min(
        numbered, key=lambda item: (abs(item[1] - target_number), item[0].route_id, item[0].position))
    same_route = [number for rp, number in numbered if rp.route_id == nearest.route_id]
    descending = len(same_route) > 1 and same_route[-1] < same_route[0]
    goes_after = (target_number >= nearest_number) != descending
    return nearest.route, nearest.position + (1 if goes_after else 0)


def _find_route_insertion(address_values):
    """On posar un punt nou segons les adreces semblants: (ruta, posició) o
    None. Primer les parades del mateix carrer i població; si no n'hi ha, les
    d'un carrer amb un nom semblant."""
    street_id = address_values.get('address_street_id')
    city_id = address_values.get('address_city_id')
    if not street_id or not city_id:
        return None
    base = RoutePosition.objects.filter(
        address_city_id=city_id, route__isnull=False, position__isnull=False
    ).select_related('route', 'address_street_number')
    candidates = list(base.filter(address_street_id=street_id))
    target_number = None
    if candidates:
        target_number = extract_integer_from_street_number(
            _street_number_value(address_values.get('address_street_number_id')))
    else:
        street = Street.objects.filter(id=street_id).first()
        clean_name = clean_street_name_for_search(street.name) if street else None
        if not clean_name:
            return None
        candidates = list(base.filter(address_street__name__icontains=clean_name))
        if not candidates:
            return None
    return _insertion_position(candidates, target_number)


def auto_assign_route_to_supply_points(supply_points, address_values, label):
    """Els punts sense posició de ruta van a una posició nova d'una ruta que
    ja passa pel mateix carrer, al costat de les parades de números veïns (la
    mateixa parada per a tots). Retorna la posició creada o None."""
    from .route_positions_service import make_room_for_position
    pending_ids = [sp.id for sp in supply_points if not sp.route_position_id]
    if not pending_ids:
        return None
    insertion = _find_route_insertion(address_values)
    if not insertion:
        return None
    route, position = insertion
    with transaction.atomic():
        make_room_for_position(route.id, position)
        new_rp = RoutePosition.objects.create(
            position=position,
            route=route,
            token=f"{route.token}/{label}",
            **address_values,
        )
        SupplyPoint.objects.filter(id__in=pending_ids, route_position__isnull=True).update(route_position=new_rp)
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
    return auto_assign_route_to_supply_points(
        supply_points, address_values, property_obj.token or property_obj.id)


def auto_assign_route_to_supply_point(supply_point):
    """Si el punt no té ruta, el posa a una ruta que ja passa pel seu carrer."""
    if supply_point.route_position_id:
        return supply_point.route_position
    from service.utils.route_bulk_service import supply_point_address_values
    new_rp = auto_assign_route_to_supply_points(
        [supply_point], supply_point_address_values(supply_point), supply_point.token or supply_point.id)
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
