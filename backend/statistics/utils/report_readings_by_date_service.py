"""
Informe CSV (Celery): lectures per rang de dates, incloses les de control.

Una fila per lectura, amb contracte, ruta i ordre. No depèn de la facturació:
serveix per als rendiments de mesos que encara no s'han facturat.
"""
import datetime
from decimal import Decimal
from io import StringIO

from django.http import HttpResponse
from django.utils.translation import gettext as _
from rest_framework import status
from rest_framework.response import Response

from billing.models import Reading
from documentmanager.utils.csv_safety import SafeCsvWriter
from service.utils.route_scope import effective_route_position
from statistics.utils.report_progress import report_progress

READINGS_BY_DATE_MAX_DAYS = 366


def _parse_date(value):
    """Accepta 'YYYY-MM-DD' o un datetime ISO (amb o sense Z); retorna date o None."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.datetime.fromisoformat(text.replace('Z', '+00:00')).date()
    except ValueError:
        return None


def _fmt_date(value):
    return value.strftime('%d/%m/%Y') if value else ''


def _fmt_decimal(value):
    if value is None:
        return ''
    return str(value).replace('.', ',') if isinstance(value, Decimal) else str(value)


def _yes_no(value):
    return _('Sí') if value else _('No')


def readings_by_date_csv_headers():
    return [
        _('Explotació'),
        _('Token contracte'),
        _('Titular'),
        _('Ruta'),
        _('Nom ruta'),
        _('Ordre'),
        _('Comptador'),
        _('Data lectura'),
        _('Valor lectura'),
        _('Consum'),
        _('Dies de consum'),
        _('Control'),
        _('Estimada'),
        _('Tancament'),
    ]


def readings_by_date_queryset(start_date, end_date, exploitation_id=None):
    qs = Reading.objects.filter(
        is_active=True,
        reading_date__range=(start_date, end_date),
    )
    if exploitation_id:
        qs = qs.filter(supply_point__connection__exploitation_id=exploitation_id)
    return qs.select_related(
        'contract__holder',
        'meter',
        'supply_point__connection__exploitation',
        'supply_point__route_position__route',
    ).order_by('reading_date', 'contract_id', 'id')


def build_readings_by_date_csv_bytes(start_date, end_date, exploitation_id=None, progress_callback=None):
    qs = readings_by_date_queryset(start_date, end_date, exploitation_id)

    buffer = StringIO()
    buffer.write('﻿')
    writer = SafeCsvWriter(buffer, delimiter=';')
    writer.writerow(readings_by_date_csv_headers())

    total = qs.count() if progress_callback else 0
    for idx, r in enumerate(qs.iterator(chunk_size=2000), start=1):
        if progress_callback:
            progress_callback(idx, total)
        sp = r.supply_point
        expl = sp.connection.exploitation if sp and sp.connection else None
        rp = effective_route_position(sp)
        route = rp.route if rp else None
        holder = r.contract.holder if r.contract else None
        if rp and rp.position is not None:
            order = str(rp.position)
        elif rp and rp.token:
            order = str(rp.token).strip()
        else:
            order = ''
        writer.writerow([
            expl.name if expl else '',
            r.contract.token if r.contract and r.contract.token else '',
            f"{holder.name or ''} {holder.surname or ''}".strip() if holder else '',
            route.token if route and route.token else '',
            route.name if route and route.name else '',
            order,
            r.meter.code if r.meter else '',
            _fmt_date(r.reading_date),
            _fmt_decimal(r.reading_value),
            _fmt_decimal(r.calculated_value),
            r.consumption_days if r.consumption_days is not None else '',
            _yes_no(r.is_control),
            _yes_no(r.is_estimated),
            _yes_no(r.is_close),
        ])

    return buffer.getvalue().encode('utf-8')


def generate_readings_by_date_report(request, black_fill=None, white_bold_font=None, task=None):
    from statistics.views.reports_views import save_report

    name = request.data.get('name', '') or 'Lectures per dates'
    type_id = request.data.get('type_id', None)
    exploitation_id = request.data.get('exploitation_id', None)
    if exploitation_id in ('', 'all'):
        exploitation_id = None

    date_range = request.data.get('date_range', None)
    if date_range and len(date_range) >= 2:
        start_date, end_date = _parse_date(date_range[0]), _parse_date(date_range[1])
    else:
        start_date = _parse_date(request.data.get('start_date'))
        end_date = _parse_date(request.data.get('end_date')) or start_date
    if start_date is None or end_date is None:
        return Response(
            {"error": _("A date range is required.")}, status=status.HTTP_400_BAD_REQUEST
        ), None, None
    if end_date < start_date:
        start_date, end_date = end_date, start_date
    if (end_date - start_date).days + 1 > READINGS_BY_DATE_MAX_DAYS:
        return Response(
            {"error": _("The date range can't exceed %(days)s days.") % {'days': READINGS_BY_DATE_MAX_DAYS}},
            status=status.HTTP_400_BAD_REQUEST,
        ), None, None

    body = build_readings_by_date_csv_bytes(
        start_date,
        end_date,
        exploitation_id,
        progress_callback=(lambda current, total: report_progress(task, current, total, every=2000)) if task else None,
    )
    filename = f"readings_by_date_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"

    document_id = save_report(
        content=body, filename=filename, name=name, type_id=type_id,
        start_date=start_date, end_date=end_date,
    )

    response = HttpResponse(body, content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response, document_id, filename
