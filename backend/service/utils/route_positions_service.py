from ..models import Route, RoutePosition, SupplyPoint
from coredata.models import ConfigProject
from django.db.models import Count, Sum, F, Value, CharField
from django.db.models.functions import Cast, Concat
from . import property_route_service
from .property_route_service import sync_property_tokens_with_route_position
from .route_scope import route_supply_points_q


def build_route_position_token(route_position):
    """Retorna l'Ident. que li correspon a una posició de ruta segons el
    seu ordre: {token_ruta}_{posicio} (p.ex. 888_1)."""
    if not route_position or not route_position.route_id:
        return route_position.token if route_position else None
    return f"{route_position.route.token}_{route_position.position or 0}"


def regenerate_route_position_token(route_position):
    """Manté l'Ident. (token) de la posició de ruta sincronitzat amb el seu
    ordre actual. S'ha de cridar sempre que la posició canvia (reordenació),
    no en la creació inicial (el frontend ja l'assigna en crear-la)."""
    new_token = build_route_position_token(route_position)
    if new_token and route_position.token != new_token:
        route_position.token = new_token
        route_position.save(update_fields=['token'])


def refresh_shifted_positions(route_id, position_ids):
    """Després de canviar el número de moltes posicions d'una ruta amb un
    update() en bloc: regenera l'Ident. ({token_ruta}_{posicio}) de totes amb
    una sola consulta i, només si la instal·lació té el ganxo personalitzat,
    el crida per a cada posició."""
    if not route_id or not position_ids:
        return
    route_token = Route.objects.filter(id=route_id).values_list('token', flat=True).first()
    shifted = RoutePosition.objects.filter(id__in=position_ids, route_id=route_id)
    shifted.update(token=Concat(
        Value(f"{route_token}_"),
        Cast(F('position'), output_field=CharField()),
        output_field=CharField(),
    ))
    if property_route_service.SYNC_PROPERTY_TOKENS_PERSONALIZED:
        for route_position in shifted.select_related('route').order_by('-position', '-id'):
            sync_property_tokens_with_route_position(route_position)


def make_room_for_position(route_id, position, exclude_id=None):
    """Deixa lliure el número `position` d'una ruta: si és ocupat, desplaça +1
    el bloc de posicions consecutives que comença en aquest número (només fins
    al primer forat; la resta no es mou). Les posicions desplaçades
    regeneren l'Ident. i passen pel ganxo de personalització de les finques.
    El desplaçament es fa en bloc (poques consultes encara que la ruta sigui
    llarga i no tingui forats).

    La ruta queda bloquejada fins al final de la transacció, perquè una alta
    alhora no calculi el mateix número.

    S'ha de cridar dins una transacció. Retorna els ids desplaçats."""
    if not route_id or position is None:
        return []
    Route.objects.select_for_update().filter(id=route_id).first()
    candidates = RoutePosition.objects.filter(route_id=route_id, position__gte=position)
    if exclude_id:
        candidates = candidates.exclude(id=exclude_id)

    block, expected = [], position
    for position_id, current in candidates.order_by('position', 'id').values_list('id', 'position').iterator():
        if current == expected:
            block.append(position_id)
            expected = current + 1
        elif block and current == expected - 1:
            # Número repetit dins el bloc: també es desplaça
            block.append(position_id)
        else:
            break

    if block:
        RoutePosition.objects.filter(id__in=block).update(position=F('position') + 1)
        refresh_shifted_positions(route_id, block)
    return block

def route_count_total_readings(route):
    return SupplyPoint.objects.filter(route_supply_points_q(route)).count()
