"""Normalització de la data de les lectures d'un lot (pas 3).

Algunes explotacions volen que les lectures preses uns dies abans o després
d'una data (p. ex. el dia 1 del trimestre) quedin datades just en aquella
data, perquè els períodes facturats tinguin sempre els mateixos dies.

L'usuari ho llança des del pas 3 del lot, quan ja hi ha totes les lectures,
i primer en veu la previsualització. Hi ha dues formes:
- Marge de dies: les lectures a `margin_days` dies o menys de l'inici de cicle
  més proper del facturador de la ruta del punt (`period_type` i
  `initial_month`; sense facturador, trimestral des de gener) passen a aquell dia.
- Data concreta: totes les lectures del lot passen a la data triada, sense marge.

En tots dos casos una lectura només es mou si:
- encara no té factura definitiva i no és de tancament, inicial ni de control,
- ni la data actual ni la nova no són futures,
- ni la lectura ni la següent del comptador no són en cap facturació ni facturades
  (de la següent se'n recalculen els dies),
- entre la data actual i la nova no hi ha cap altra lectura del comptador
  (no pot saltar per sobre de l'anterior ni de la següent).
Les còpies de la lectura (comptador general) es mouen juntes. La data real
es guarda a `original_reading_date`.
"""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from billing.models import Invoice, Reading
from billing.utils.biller_period_service import cycle_containing, cycle_dates
from billing.utils.reading_filters import BILLED_READING_FILTER, PENDING_READING_FILTER
from billing.utils.reading_service import get_reading_copy_group
from service.models import Meter, SupplyPoint
from service.utils.route_scope import effective_route

DEFAULT_MARGIN_DAYS = 5

STATUS_MOVE = 'move'
STATUS_FUTURE = 'future'
STATUS_CONFLICT = 'conflict'


def nearest_cycle_start(reading_date, period_type=None, initial_month=None):
    """Inici de cicle més proper a `reading_date` (el del seu cicle o el del següent)."""
    cycle = cycle_containing(reading_date, period_type, initial_month)
    start, end = cycle_dates(cycle)
    next_start = end + timedelta(days=1)
    if (next_start - reading_date).days < (reading_date - start).days:
        return next_start
    return start


def clamp_margin_days(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return DEFAULT_MARGIN_DAYS
    return max(0, value)


def _biller_of(reading):
    route = effective_route(reading.supply_point) if reading.supply_point_id else None
    return route.biller if route and route.biller_id else None


def normalized_reading_date(reading, margin_days, target_date=None):
    """Data normalitzada de la lectura, o None si no s'ha de moure.

    Amb `target_date`, la lectura va a aquella data sense mirar el marge.
    """
    if not reading.reading_date:
        return None
    if target_date is not None:
        return None if target_date == reading.reading_date else target_date
    biller = _biller_of(reading)
    target = nearest_cycle_start(
        reading.reading_date,
        getattr(biller, 'period_type', None),
        getattr(biller, 'initial_month', None),
    )
    if target == reading.reading_date:
        return None
    if abs((target - reading.reading_date).days) > margin_days:
        return None
    return target


def _blocking_reading_exists(reading, group_ids, new_date):
    """Hi ha una altra lectura del comptador entre la data actual i la nova."""
    low, high = sorted([reading.reading_date, new_date])
    others = Reading.objects.filter(
        is_active=True,
        is_control=False,
        reading_date__range=(low, high),
    ).exclude(id__in=group_ids)
    if reading.meter_id:
        others = others.filter(meter_id=reading.meter_id)
    else:
        others = others.filter(supply_point_id=reading.supply_point_id)
    return others.exists()


def _previous_not_before(member, new_date):
    previous = member.previous_reading
    return bool(previous and previous.reading_date and previous.reading_date >= new_date)


def _next_readings(group_ids):
    """Lectures que tenen alguna lectura del grup com a anterior."""
    return Reading.objects.filter(previous_reading_id__in=group_ids).exclude(id__in=group_ids)


def _has_conflict(reading, members, new_date):
    """El moviment trencaria l'ordre de lectures del comptador o tocaria lectures facturades."""
    group_ids = [m.id for m in members]
    # Una lectura ja assignada a una facturació la pot estar calculant (i desant) la facturació.
    if any(m.billing_id for m in members):
        return True
    pending = Reading.objects.filter(PENDING_READING_FILTER, id__in=group_ids).values('id').distinct().count()
    if pending != len(group_ids):
        return True
    if _blocking_reading_exists(reading, group_ids, new_date):
        return True
    if any(_previous_not_before(m, new_date) for m in members):
        return True
    # Els dies de consum de la lectura següent canvien: no pot estar facturada ni en una facturació.
    next_readings = _next_readings(group_ids)
    return (
        next_readings.filter(billing__isnull=False).exists()
        or next_readings.filter(BILLED_READING_FILTER).exists()
    )


def _meter_key(reading):
    return ('meter', reading.meter_id) if reading.meter_id else ('supply_point', reading.supply_point_id)


def _batch_candidates(batch):
    return batch.readings.filter(
        is_active=True,
        is_control=False,
        is_initial=False,
        is_close=False,
        copied_from__isnull=True,
        reading_date__isnull=False,
    ).filter(PENDING_READING_FILTER).select_related(
        'contract',
        'previous_reading',
        'supply_point__route_position__route__biller',
        'supply_point__property__route_position__route__biller',
    ).distinct().order_by('reading_date', 'id')


def plan_batch_reading_dates(batch, margin_days, target_date=None):
    """Lectures del lot que la normalització mouria, sense canviar res.

    Retorna una llista de {'reading', 'members', 'new_date', 'status'}.
    """
    margin_days = clamp_margin_days(margin_days)
    if target_date is None and margin_days == 0:
        return []
    today = timezone.localdate()
    plan = []
    # Dates ja assignades a cada comptador dins del pla: dues lectures no poden acabar al mateix dia.
    reserved = set()
    for reading in _batch_candidates(batch):
        new_date = normalized_reading_date(reading, margin_days, target_date)
        if new_date is None:
            continue
        members = [reading]
        if reading.reading_date > today or new_date > today:
            status = STATUS_FUTURE
        else:
            members += list(get_reading_copy_group(reading).select_related('previous_reading'))
            key = (_meter_key(reading), new_date)
            if key in reserved or _has_conflict(reading, members, new_date):
                status = STATUS_CONFLICT
            else:
                status = STATUS_MOVE
                reserved.add(key)
        plan.append({'reading': reading, 'members': members, 'new_date': new_date, 'status': status})
    return plan


def _lock_meters(items):
    """Bloqueja els comptadors (o punts sense comptador) afectats, en ordre estable."""
    members = [m for item in items for m in item['members']]
    meter_ids = sorted({m.meter_id for m in members if m.meter_id})
    sp_ids = sorted({m.supply_point_id for m in members if not m.meter_id and m.supply_point_id})
    list(Meter.objects.select_for_update().filter(id__in=meter_ids).order_by('id').values_list('id', flat=True))
    list(SupplyPoint.objects.select_for_update().filter(id__in=sp_ids).order_by('id').values_list('id', flat=True))


def _lock_readings_and_invoices(ids):
    """Bloqueja les lectures del grup, les següents i les seves factures.

    Vincular una lectura a una factura o fer definitiva una factura ja vinculada
    espera aquests bloquejos: la comprovació de «no facturada» que es fa després
    no pot quedar obsoleta abans d'escriure.
    """
    locked_ids = sorted(set(ids) | set(_next_readings(ids).values_list('id', flat=True)))
    list(Reading.objects.select_for_update().filter(id__in=locked_ids).order_by('id').values_list('id', flat=True))
    list(
        Invoice.objects.select_for_update(of=('self',))
        .filter(readings__id__in=locked_ids).order_by('id').values_list('id', flat=True)
    )


def apply_reading_date_plan(plan):
    """Aplica els moviments `move` del pla. Cada lectura (amb les còpies), atòmica.

    Amb els comptadors bloquejats, torna a comprovar cada moviment contra l'estat
    actual: si ja no es pot fer, el marca com a conflicte i no el desa.
    """
    moves = [item for item in plan if item['status'] == STATUS_MOVE]
    moved = 0
    with transaction.atomic():
        _lock_meters(moves)
        for item in moves:
            new_date = item['new_date']
            ids = [m.id for m in item['members']]
            _lock_readings_and_invoices(ids)
            fresh = {r.id: r for r in Reading.objects.select_related('previous_reading').filter(id__in=ids)}
            reading = fresh.get(item['reading'].id)
            members = [fresh[i] for i in ids if i in fresh]
            if (
                reading is None
                or len(members) != len(ids)
                or reading.reading_date != item['reading'].reading_date
                or _has_conflict(reading, members, new_date)
            ):
                item['status'] = STATUS_CONFLICT
                continue
            with transaction.atomic():
                for member in members:
                    if member.original_reading_date is None:
                        member.original_reading_date = member.reading_date
                    member.reading_date = new_date
                    previous = member.previous_reading
                    if previous and previous.reading_date:
                        member.consumption_days = (new_date - previous.reading_date).days
                    member.save(update_fields=[
                        'reading_date', 'original_reading_date', 'consumption_days', 'updated_at',
                    ])
                # La lectura següent comptava els dies des de la data antiga.
                for next_reading in _next_readings(ids).filter(reading_date__isnull=False):
                    next_reading.consumption_days = (next_reading.reading_date - new_date).days
                    next_reading.save(update_fields=['consumption_days', 'updated_at'])
            moved += 1
    return moved


def serialize_plan_item(item):
    reading = item['reading']
    return {
        'id': reading.id,
        'contract': reading.contract.token if reading.contract_id else None,
        'reading_value': reading.reading_value,
        'is_estimated': reading.is_estimated,
        'reading_date': reading.reading_date,
        'new_date': item['new_date'],
        'status': item['status'],
        'copies': len(item['members']) - 1,
    }
