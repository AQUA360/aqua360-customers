"""Relació de talls efectuats: l'informe intern amb les dades dels abonats afectats.

A diferència dels talls públics (`supply_cut_public_service`), porta titular, NIF i adreça.
Hi surten els talls actius i els que s'han iniciat i acabat avui.
"""
from datetime import datetime, time

from django.db.models import Prefetch, Q
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy

from contract.models import Contract
from coredata.models import ConfigProject
from service.models import SupplyCut, SupplyPoint
from service.utils.supply_cut_service import (
    ACTIVE_STATUS_TOKEN,
    FINISHED_STATUS_TOKEN,
    effective_start,
)

REPORT_COLUMN_LABELS = (
    gettext_lazy('Current holder'),
    gettext_lazy('Tax ID'),
    gettext_lazy('Address'),
    gettext_lazy('Contract number'),
    gettext_lazy('Cut date'),
    gettext_lazy('Cause'),
    gettext_lazy('Cut today'),
)


def carried_out_cuts(now=None):
    """Talls efectuats: els actius, més els acabats que han començat avui.

    Els planificats i els cancel·lats no s'han arribat a fer i els que estan en revisió
    no tenen un estat fiable: no hi surten.
    """
    today = timezone.localdate(now)
    start_of_today = timezone.make_aware(datetime.combine(today, time.min))
    return (
        SupplyCut.objects
        .filter(is_active=True, requires_review=False)
        .annotate(_effective_start=Coalesce('exec_start', 'date_start', 'created_at'))
        .filter(
            Q(status__token=ACTIVE_STATUS_TOKEN)
            | Q(status__token=FINISHED_STATUS_TOKEN, _effective_start__gte=start_of_today)
        )
    )


def _current_contract(point, active_status_token):
    """El contracte vigent del punt: el d'estat actiu i, si no n'hi ha, l'últim actiu.

    Mateix criteri que `supply_reopen_service.active_contract`, sobre les dades ja carregades.
    """
    contracts = {c.id: c for c in point._report_contracts + point._report_default_contracts}
    if not contracts:
        return None
    return max(
        contracts.values(),
        key=lambda c: (bool(c.status and c.status.token == active_status_token), c.id),
    )


def build_report_rows(exploitation_id=None, now=None):
    """Una fila per tall i punt de subministrament, primer els d'avui i després per data."""
    config = ConfigProject.objects.filter(token='contract_active_token').first()
    active_status_token = config.value if config else None
    contracts = Contract.objects.filter(is_active=True).select_related('holder', 'status')

    points = SupplyPoint.objects.select_related(
        'address__street__type', 'address__street_number__number_type', 'address__city', 'address__country',
    )
    if exploitation_id is not None:
        points = points.filter(connection__exploitation_id=exploitation_id)
    points = points.prefetch_related(
        Prefetch('contracts', queryset=contracts, to_attr='_report_contracts'),
        Prefetch('default_contracts', queryset=contracts, to_attr='_report_default_contracts'),
    )
    cuts = carried_out_cuts(now).select_related('cause').prefetch_related(
        Prefetch('supply_points', queryset=points, to_attr='_report_points')
    )

    today = timezone.localdate(now)
    rows = []
    for cut in cuts:
        start = effective_start(cut)
        cut_date = timezone.localtime(start).date() if start else None
        for point in cut._report_points:
            contract = _current_contract(point, active_status_token)
            holder = contract.holder if contract else None
            rows.append({
                'name': f"{holder.name or ''} {holder.surname or ''}".strip() if holder else '',
                'tax_id': (holder.token or '') if holder else '',
                'address': str(point.address) if point.address else '',
                'contract': (contract.token or '') if contract else '',
                'cut_date': cut_date,
                'cause': (cut.cause.name or '') if cut.cause else '',
                'is_today': cut_date == today,
            })
    rows.sort(key=lambda row: row['address'])
    rows.sort(key=lambda row: row['cut_date'] or today, reverse=True)
    return rows


def report_values(row):
    """Els valors d'una fila, en l'ordre de `REPORT_COLUMN_LABELS`."""
    return [
        row['name'],
        row['tax_id'],
        row['address'],
        row['contract'],
        row['cut_date'].strftime('%d/%m/%Y') if row['cut_date'] else '',
        row['cause'],
        gettext('Yes') if row['is_today'] else gettext('No'),
    ]
