"""
La posició de ruta passa a ser només del punt de subministrament.

Fins ara un punt sense posició pròpia seguia la de la seva finca
(Property.route_position). Aquest script copia la posició de la finca a tots
els punts (actius i de baixa) que no en tenen, de manera que la ruta de cada
punt queda exactament igual que abans. També omple l'adreça i les coordenades
de les posicions que no en tenen amb les de la seva finca.

Property.route_position no s'esborra: queda com a còpia històrica i el codi ja
no la llegeix ni l'escriu.

S'executa sencer en una transacció (run_pending_scripts): si algun punt queda
sense la posició de la seva finca, falla, no es desa res i el desplegament
s'atura.
"""
from django.core.management.color import color_style
from django.db import connection

style = color_style()


FILL_POSITION_ADDRESS = """
    UPDATE service_routeposition rp
    SET address_street_id = p.address_street_id,
        address_street_number_id = p.address_street_number_id,
        address_postal_code_id = COALESCE(rp.address_postal_code_id, p.address_postal_code_id),
        address_city_id = COALESCE(rp.address_city_id, p.address_city_id)
    FROM (
        SELECT DISTINCT ON (route_position_id)
               route_position_id, address_street_id, address_street_number_id,
               address_postal_code_id, address_city_id
        FROM service_property
        WHERE route_position_id IS NOT NULL AND address_street_id IS NOT NULL
        ORDER BY route_position_id, id
    ) p
    WHERE p.route_position_id = rp.id
      AND rp.address_street_id IS NULL
"""

FILL_POSITION_COORDINATES = """
    UPDATE service_routeposition rp
    SET latitude = p.latitude,
        longitude = p.longitude
    FROM (
        SELECT DISTINCT ON (route_position_id) route_position_id, latitude, longitude
        FROM service_property
        WHERE route_position_id IS NOT NULL AND latitude IS NOT NULL AND longitude IS NOT NULL
          AND NOT (latitude = 0 AND longitude = 0)
        ORDER BY route_position_id, id
    ) p
    WHERE p.route_position_id = rp.id
      -- Sense parell complet (o 0,0, el valor per defecte): es copia el de la finca
      AND (rp.latitude IS NULL OR rp.longitude IS NULL OR (rp.latitude = 0 AND rp.longitude = 0))
"""

COPY_PROPERTY_POSITION = """
    UPDATE service_supplypoint sp
    SET route_position_id = p.route_position_id
    FROM service_property p
    WHERE sp.property_id = p.id
      AND sp.route_position_id IS NULL
      AND p.route_position_id IS NOT NULL
"""

PENDING = """
    SELECT COUNT(*)
    FROM service_supplypoint sp
    JOIN service_property p ON p.id = sp.property_id
    WHERE sp.route_position_id IS NULL
      AND p.route_position_id IS NOT NULL
"""


def run():
    with connection.cursor() as cursor:
        cursor.execute(FILL_POSITION_ADDRESS)
        addresses = cursor.rowcount
        cursor.execute(FILL_POSITION_COORDINATES)
        coordinates = cursor.rowcount
        cursor.execute(COPY_PROPERTY_POSITION)
        copied = cursor.rowcount
        cursor.execute(PENDING)
        pending = cursor.fetchone()[0]
    if pending:
        raise RuntimeError(
            f"{pending} punts de subministrament no han rebut la posició de ruta de la seva finca."
        )
    print(style.SUCCESS(
        f"Posicions de ruta: {copied} punts han rebut la posició de la finca; "
        f"{addresses} posicions amb adreça i {coordinates} amb coordenades de la finca."
    ))
