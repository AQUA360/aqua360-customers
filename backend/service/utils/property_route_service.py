import re
from coredata.models import Street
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

def _find_nearby_route_position(street_id, city_id):
    """Una posició d'una ruta al mateix carrer i població (o, si no n'hi ha,
    a un carrer amb un nom semblant)."""
    if not street_id or not city_id:
        return None
    nearby_rp = RoutePosition.objects.filter(
        address_street_id=street_id,
        address_city_id=city_id,
        route__isnull=False
    ).select_related('route').first()
    if nearby_rp:
        return nearby_rp
    street = Street.objects.filter(id=street_id).first()
    clean_name = clean_street_name_for_search(street.name) if street else None
    if not clean_name:
        return None
    return RoutePosition.objects.filter(
        address_street__name__icontains=clean_name,
        address_city_id=city_id,
        route__isnull=False
    ).select_related('route').first()


def auto_assign_route_to_supply_points(supply_points, address_values, label):
    """Els punts sense posició de ruta van a una posició nova d'una ruta que
    ja passa pel mateix carrer (la mateixa parada per a tots). Retorna la
    posició creada o None."""
    pending_ids = [sp.id for sp in supply_points if not sp.route_position_id]
    if not pending_ids:
        return None
    nearby_rp = _find_nearby_route_position(
        address_values.get('address_street_id'), address_values.get('address_city_id'))
    if not nearby_rp:
        return None
    route = nearby_rp.route
    new_rp = RoutePosition.objects.create(
        position=0,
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
