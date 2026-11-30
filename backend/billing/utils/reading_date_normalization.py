"""Normalització de la data de les lectures d'un lot.

Algunes explotacions volen que les lectures preses uns dies abans o després
de l'inici d'un cicle de facturació (p. ex. el dia 1 del trimestre) quedin
datades just a l'inici del cicle, perquè els períodes facturats tinguin
sempre els mateixos dies.

El cicle és el del facturador de la ruta del punt de subministrament
(`period_type` i `initial_month`); sense facturador, el trimestral que
comença al gener. Una lectura només es mou si:
- és a `margin_days` dies o menys de l'inici d'un cicle,
- encara no té factura definitiva i no és de tancament, inicial ni de control,
- la data nova no és futura,
- entre la data actual i la nova no hi ha cap altra lectura del comptador
  (no pot saltar per sobre de l'anterior ni de la següent).
Les còpies de la lectura (comptador general) es mouen juntes.
"""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from billing.models import Reading
from billing.utils.biller_period_service import cycle_containing, cycle_dates
from billing.utils.reading_filters import PENDING_READING_FILTER
from billing.utils.reading_service import get_reading_copy_group
from service.utils.route_scope import effective_route

DEFAULT_MARGIN_DAYS = 5
MAX_MARGIN_DAYS = 15


def nearest_cycle_start(reading_date, period_type=None, initial_month=None):
    """Inici de cicle més proper a `reading_date` (el del seu cicle o el del següent)."""
    cycle = cycle_containing(reading_date, period_type, initial_month)
    start, end = cycle_dates(cycle)
    next_start = end + timedelta(days=1)
    if (next_start - reading_date).days < (reading_date - start).days:
        return next_start
    return start


def _biller_of(reading):
    route = effective_route(reading.supply_point) if reading.supply_point_id else None
    return route.biller if route and route.biller_id else None


def normalized_reading_date(reading, margin_days):
    """Data normalitzada de la lectura, o None si no s'ha de moure."""
    if not reading.reading_date:
        return None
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


def clamp_margin_days(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return DEFAULT_MARGIN_DAYS
    return max(0, min(value, MAX_MARGIN_DAYS))


def normalize_batch_reading_dates(batch, margin_days=None):
    """Normalitza la data de les lectures pendents del lot.

    Retorna {'normalized', 'skipped_future', 'skipped_conflict'}. Els consums
    i les alertes els recalcula el processament del lot (pas 3 → 4).
    """
    if margin_days is None:
        margin_days = batch.normalize_reading_dates_margin
    margin_days = clamp_margin_days(margin_days)
    result = {'normalized': 0, 'skipped_future': 0, 'skipped_conflict': 0}
    if margin_days == 0:
        return result

    today = timezone.localdate()
    readings = batch.readings.filter(
        is_active=True,
        is_control=False,
        is_initial=False,
        is_close=False,
        copied_from__isnull=True,
        reading_date__isnull=False,
    ).filter(PENDING_READING_FILTER).select_related(
        'previous_reading',
        'supply_point__route_position__route__biller',
        'supply_point__property__route_position__route__biller',
    ).distinct()

    for reading in readings:
        new_date = normalized_reading_date(reading, margin_days)
        if new_date is None:
            continue
        if new_date > today:
            result['skipped_future'] += 1
            continue

        members = [reading] + list(get_reading_copy_group(reading).select_related('previous_reading'))
        group_ids = [m.id for m in members]
        pending_ids = set(
            Reading.objects.filter(PENDING_READING_FILTER, id__in=group_ids).values_list('id', flat=True)
        )
        if (
            len(pending_ids) != len(group_ids)
            or _blocking_reading_exists(reading, group_ids, new_date)
            or any(_previous_not_before(m, new_date) for m in members)
        ):
            result['skipped_conflict'] += 1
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
        result['normalized'] += 1

    return result
