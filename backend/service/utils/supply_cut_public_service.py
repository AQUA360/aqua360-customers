"""Dades públiques dels talls de subministrament (endpoint de l'OV i Excel de la pantalla de talls).

Una sola font: `build_public_rows` dona les files que es publiquen, i només hi surt el que
és públic (motiu, estat, dates, explotacions i adreces com a carrer i rang de números).
Mai titulars, contractes, identificadors de punts de subministrament ni coordenades.
"""
from datetime import timedelta

from django.conf import settings
from django.db.models import Prefetch
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy

from service.models import SupplyPoint
from service.utils.supply_cut_service import public_supply_cuts

# Mateixes columnes i mateix ordre a l'API i a l'Excel.
PUBLIC_FIELDS = (
    'id',
    'cause',
    'status',
    'date_start',
    'date_end',
    'date_end_label',
    'exec_start',
    'affected_supply_points',
    'affected_connections',
    'exploitations',
    'addresses',
    'partial_addresses',
)

# Capçaleres de l'Excel (traduïdes en generar-lo).
PUBLIC_COLUMN_LABELS = {
    'id': gettext_lazy('Cut'),
    'cause': gettext_lazy('Cause'),
    'status': gettext_lazy('Status'),
    'date_start': gettext_lazy('Forecast start'),
    'date_end': gettext_lazy('Forecast end'),
    'date_end_label': gettext_lazy('Forecast end (note)'),
    'exec_start': gettext_lazy('Actual start'),
    'affected_supply_points': gettext_lazy('Affected supply points'),
    'affected_connections': gettext_lazy('Affected connections'),
    'exploitations': gettext_lazy('Exploitations'),
    'addresses': gettext_lazy('Addresses'),
    'partial_addresses': gettext_lazy('Partial addresses'),
}


def public_supply_cuts_queryset(exploitation_id=None, exploitation_token=None):
    """Talls públics amb els punts, adreces i explotacions ja carregats (sense N+1)."""
    points = SupplyPoint.objects.select_related(
        'address__street__type', 'address__street__city', 'address__street_number', 'connection__exploitation',
    )
    return public_supply_cuts(exploitation_id, exploitation_token).prefetch_related(
        Prefetch('supply_points', queryset=points, to_attr='_public_points')
    )


class InvalidExploitation(ValueError):
    pass


def parse_exploitation_id(raw):
    """Id d'explotació del paràmetre de la petició: None si és buit, InvalidExploitation si no és un enter.

    `str.isdigit()` accepta caràcters com «²» que `int()` no pot convertir (donaria un 500).
    """
    raw = (raw or '').strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        raise InvalidExploitation(raw)


def restrict_to_recent_window(queryset, now=None):
    """Només els talls que han començat en els últims `PUBLIC_SUPPLY_CUTS_DAYS` dies.

    Finestra fixa de la vista pública (no és cap paràmetre de la petició). Es fa servir
    l'inici efectiu (exec_start, després date_start, després created_at, com `effective_start`).
    Un tall iniciat fa més temps no es publica encara que continuï actiu; els futurs sí.
    """
    oldest_start = (now or timezone.now()) - timedelta(days=settings.PUBLIC_SUPPLY_CUTS_DAYS)
    return queryset.annotate(
        _effective_start=Coalesce('exec_start', 'date_start', 'created_at'),
    ).filter(_effective_start__gte=oldest_start)


def _street_label(street):
    abbreviation = street.type.abbreviation if street.type and street.type.abbreviation else ''
    name = (street.name or '').strip()
    return f'{abbreviation}. {name}' if abbreviation and name else name


def public_addresses(points):
    """Carrer i rang de números dels punts, sense pis, porta, escala ni edifici.

    Un carrer per línia: «Tipus. Nom min-max» (o el número sol si són iguals, o només el
    carrer si cap punt té número). S'ometen els punts sense carrer.
    """
    # Per identitat del carrer (id), no per etiqueta: dos carrers del mateix nom a municipis
    # diferents no s'han de fusionar en un sol rang.
    streets = {}
    for point in points:
        address = point.address
        street = address.street if address else None
        label = _street_label(street) if street else ''
        if not label:
            continue
        entry = streets.setdefault(street.id, {'label': label, 'qualifier': _street_qualifier(street), 'numbers': set()})
        street_number = address.street_number
        if street_number is not None:
            entry['numbers'].update(n for n in (street_number.number, street_number.number_end) if n is not None)

    # Si dues etiquetes coincideixen dins el mateix tall, es distingeixen amb el municipi (o name_2).
    label_counts = {}
    for entry in streets.values():
        label_counts[entry['label']] = label_counts.get(entry['label'], 0) + 1

    lines = []
    for entry in streets.values():
        label = entry['label']
        if label_counts[label] > 1 and entry['qualifier']:
            label = f"{label} ({entry['qualifier']})"
        numbers = entry['numbers']
        if not numbers:
            lines.append(label)
        elif min(numbers) == max(numbers):
            lines.append(f'{label} {min(numbers)}')
        else:
            lines.append(f'{label} {min(numbers)}-{max(numbers)}')
    return sorted(lines)


def _street_qualifier(street):
    city = street.city.name if street.city and street.city.name else ''
    return city or (street.name_2 or '').strip()


def public_exploitations(points):
    found = {}
    for point in points:
        exploitation = point.connection.exploitation if point.connection else None
        if exploitation is not None:
            found[exploitation.id] = exploitation.name
    return [{'id': pk, 'name': name} for pk, name in sorted(found.items(), key=lambda item: ((item[1] or ''), item[0]))]


def _has_unrepresented_connections(connec_ids, points):
    if not isinstance(connec_ids, list):
        return False
    represented = {
        str(point.connection.code_gis) for point in points
        if point.connection and point.connection.code_gis
    }
    return any(str(connec_id) not in represented for connec_id in connec_ids)


def public_row(supply_cut):
    points = getattr(supply_cut, '_public_points', None)
    if points is None:
        points = list(supply_cut.supply_points.select_related(
            'address__street__type', 'address__street__city', 'address__street_number',
            'connection__exploitation'))
    connec_ids = supply_cut.giswater_connec_ids
    affected_connections = len(connec_ids) if isinstance(connec_ids, list) else None
    return {
        'id': supply_cut.id,
        'cause': supply_cut.cause.name if supply_cut.cause else None,
        'status': supply_cut.status.name if supply_cut.status else None,
        'date_start': supply_cut.date_start,
        'date_end': supply_cut.date_end,
        'date_end_label': None if supply_cut.date_end else gettext('No forecast end date'),
        'exec_start': supply_cut.exec_start,
        'affected_supply_points': len(points),
        'affected_connections': affected_connections,
        'exploitations': public_exploitations(points),
        'addresses': public_addresses(points),
        # Alguna connexió de Giswater no està representada als punts de Customers.
        'partial_addresses': _has_unrepresented_connections(connec_ids, points),
    }


def build_public_rows(supply_cuts):
    return [public_row(supply_cut) for supply_cut in supply_cuts]
