"""
Informes d'evidències de la gestió SAC per a l'avaluació i l'auditoria. Cada informe
es construeix una sola vegada (títol, capçaleres, files i resum) i es dona en Excel o PDF.
"""
import logging
from collections import Counter
from dataclasses import dataclass, field
from io import BytesIO

import openpyxl
from django.conf import settings
from django.db.models import Count
from django.db.models.functions import TruncMonth
from django.template import Context, Template
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from notification.utils.incident_timeline import build_timeline
from notification.utils.incident_utils import (
    format_reference, get_closed_status_token, is_overdue,
)

logger = logging.getLogger(__name__)

# Màxim de gestions per informe: evita informes enormes que bloquegen el treballador
MAX_ROWS = 5000

REPORT_KINDS = ('registry', 'tracking', 'deadlines', 'compliance', 'indicators', 'satisfaction', 'traceability')
FORMATS = ('xlsx', 'pdf')


@dataclass
class Report:
    title: str
    headers: list
    rows: list
    summary: list = field(default_factory=list)  # [(etiqueta, valor)]
    truncated: bool = False


def _dt(value):
    return timezone.localtime(value).strftime('%d/%m/%Y %H:%M') if value else ''


def _duration(start, end):
    """Temps entre dues dates en dies i hores ('2d 3h'); buit si falta alguna."""
    if not start or not end:
        return ''
    seconds = int((end - start).total_seconds())
    sign = '-' if seconds < 0 else ''
    seconds = abs(seconds)
    days, rest = divmod(seconds, 86400)
    hours = rest // 3600
    return f"{sign}{days}d {hours}h" if days else f"{sign}{hours}h"


def _percent(part, total):
    return f"{round(part * 100 / total, 1)} %" if total else '-'


def _incidents(queryset):
    """Gestions ordenades per data de registre, amb els límits de l'informe."""
    queryset = queryset.select_related(
        'status', 'type', 'channel', 'assigned_to', 'created_by', 'contract', 'invoice', 'order_incident',
    ).order_by('created_at', 'id')
    items = list(queryset[:MAX_ROWS + 1])
    return items[:MAX_ROWS], len(items) > MAX_ROWS


def _label(name):
    """Nom d'un tipus, estat o canal en l'idioma de l'informe: els noms habituals tenen traducció."""
    return _(name) if name else ''


def _reference(incident):
    return format_reference(incident.reference)


def _user_name(user):
    return user.username if user else ''


def _registry(queryset, user):
    incidents, truncated = _incidents(queryset)
    headers = [
        _('Reference'), _('Verification code'), _('Title'), _('Type'), _('Status'), _('Channel'),
        _('Claim date'), _('Entry date'), _('Resolution date'), _('Closing date'),
        _('Assigned to'), _('Contract'), _('Description'), _('Resolution'),
    ]
    rows = [[
        i.token or '', _reference(i), i.name or '', _label(i.type.name if i.type else ''),
        _label(i.status.name if i.status else ''), _label(i.channel.name if i.channel else ''),
        _dt(i.claim_date), _dt(i.created_at), _dt(i.resolved_at), _dt(i.closed_at),
        _user_name(i.assigned_to), i.contract.token if i.contract else '', i.description or '', i.resolution or '',
    ] for i in incidents]
    return Report(_('Claims register'), headers, rows, [(_('Total managements'), len(rows))], truncated)


def _tracking(queryset, user):
    incidents, truncated = _incidents(queryset)
    headers = [
        _('Reference'), _('Title'), _('Type'), _('Status'), _('Phase'), _('Responsible'),
        _('Interactions'), _('Actions taken'),
    ]
    rows = []
    for i in incidents:
        events = [e for e in reversed(build_timeline(i, user))]
        actions = '\n'.join(
            f"{_dt(e['date'])} · {e['title']}" + (f" ({e['user']})" if e['user'] else '')
            for e in events if e['kind'] != 'created'
        )
        rows.append([
            i.token or '', i.name or '', _label(i.type.name if i.type else ''), _label(i.status.name if i.status else ''),
            i.status.get_phase_display() if i.status and i.status.phase else '', _user_name(i.assigned_to),
            sum(1 for e in events if e['kind'] == 'interaction'), actions,
        ])
    return Report(_('Follow-up report'), headers, rows, [(_('Total managements'), len(rows))], truncated)


def _deadlines(queryset, user):
    incidents, truncated = _incidents(queryset)
    headers = [
        _('Reference'), _('Type'), _('Claim date'), _('Entry date'), _('First response'),
        _('Resolution date'), _('Closing date'), _('Time to first response'),
        _('Time to resolution'), _('Time to closing'),
    ]
    rows = [[
        i.token or '', _label(i.type.name if i.type else ''), _dt(i.claim_date), _dt(i.created_at),
        _dt(i.first_response_at), _dt(i.resolved_at), _dt(i.closed_at),
        _duration(i.created_at, i.first_response_at), _duration(i.created_at, i.resolved_at),
        _duration(i.created_at, i.closed_at),
    ] for i in incidents]
    answered = [i for i in incidents if i.first_response_at]
    summary = [(_('Total managements'), len(rows)), (_('With first response'), len(answered))]
    if answered:
        average = sum((i.first_response_at - i.created_at).total_seconds() for i in answered) / len(answered)
        summary.append((_('Average time to first response'), f"{round(average / 3600, 1)} h"))
    return Report(_('Deadlines report'), headers, rows, summary, truncated)


def _compliance(queryset, user):
    incidents, truncated = _incidents(queryset)
    closed_token = get_closed_status_token()
    now = timezone.now()
    headers = [
        _('Reference'), _('Type'), _('Entry date'), _('Due date'), _('Closing date'),
        _('Result'), _('Delay'),
    ]
    rows, on_time, late, overdue_pending, no_term = [], 0, 0, 0, 0
    for i in incidents:
        if not i.due_at:
            result, delay = _('No deadline'), ''
            no_term += 1
        elif i.closed_at:
            if i.closed_at <= i.due_at:
                result, delay = _('On time'), ''
                on_time += 1
            else:
                result, delay = _('Out of time'), _duration(i.due_at, i.closed_at)
                late += 1
        elif is_overdue(i, closed_token, now):
            result, delay = _('Pending overdue'), _duration(i.due_at, now)
            overdue_pending += 1
        else:
            result, delay = _('Pending on time'), ''
        rows.append([i.token or '', _label(i.type.name if i.type else ''), _dt(i.created_at), _dt(i.due_at),
                     _dt(i.closed_at), result, delay])
    closed_with_term = on_time + late
    summary = [
        (_('Total managements'), len(rows)), (_('Closed on time'), on_time),
        (_('Closed out of time'), late), (_('Pending overdue (count)'), overdue_pending),
        (_('No deadline'), no_term), (_('Deadline compliance'), _percent(on_time, closed_with_term)),
    ]
    return Report(_('Compliance report'), headers, rows, summary, truncated)


def _indicators(queryset, user):
    queryset = queryset.order_by()
    total = queryset.count()
    closed_token = get_closed_status_token()
    closed = queryset.filter(status__token=closed_token).count()
    headers = [_('Indicator'), _('Value'), _('Managements'), _('Percentage')]
    rows = []

    def block(title, items):
        for label, count in items:
            rows.append([title, label, count, _percent(count, total)])

    block(_('By type'), [(_label(r['type__name']) or _('No type'), r['n']) for r in
                           queryset.values('type__name').annotate(n=Count('id')).order_by('-n')])
    block(_('By channel'), [(_label(r['channel__name']) or _('No channel'), r['n']) for r in
                           queryset.values('channel__name').annotate(n=Count('id')).order_by('-n')])
    block(_('By status'), [(_label(r['status__name']) or _('No status'), r['n']) for r in
                           queryset.values('status__name', 'status__position').annotate(n=Count('id'))
                           .order_by('status__position')])
    block(_('By registration month'), [(r['month'].strftime('%m/%Y'), r['n']) for r in
                                     queryset.annotate(month=TruncMonth('created_at')).values('month')
                                     .annotate(n=Count('id')).order_by('month')])
    summary = [(_('Total managements'), total), (_('Closed'), closed), (_('Open'), total - closed)]
    return Report(_('Indicators report'), headers, rows, summary)


def _satisfaction(queryset, user):
    queryset = queryset.filter(type__is_customer_service=True)
    incidents, truncated = _incidents(queryset)
    headers = [_('Reference'), _('Type'), _('Resolution date'), _('Rating'), _('Rating date'), _('Comment')]
    rows = [[
        i.token or '', _label(i.type.name if i.type else ''), _dt(i.resolved_at or i.closed_at),
        i.rating if i.rating else '', _dt(i.rated_at), i.rating_comment or '',
    ] for i in incidents if i.resolved_at or i.closed_at]
    rated = [i.rating for i in incidents if i.rating]
    resolved = len(rows)
    distribution = Counter(rated)
    summary = [
        (_('Resolved managements'), resolved), (_('Rated'), len(rated)),
        (_('Rating rate'), _percent(len(rated), resolved)),
        (_('Average rating'), f"{round(sum(rated) / len(rated), 2)} / 5" if rated else '-'),
    ] + [(f"{n} ★", distribution.get(n, 0)) for n in range(5, 0, -1)]
    return Report(_('Satisfaction report'), headers, rows, summary, truncated)


def _traceability(queryset, user):
    incidents, truncated = _incidents(queryset)
    headers = [_('Reference'), _('Date'), _('Event'), _('Detail'), _('User')]
    rows = []
    for i in incidents:
        for event in reversed(build_timeline(i, user)):
            rows.append([i.token or '', _dt(event['date']), event['title'], event['detail'] or '', event['user'] or ''])
    return Report(_('Document traceability'), headers, rows,
                  [(_('Managements'), len(incidents)), (_('Events'), len(rows))], truncated)


BUILDERS = {
    'registry': _registry, 'tracking': _tracking, 'deadlines': _deadlines, 'compliance': _compliance,
    'indicators': _indicators, 'satisfaction': _satisfaction, 'traceability': _traceability,
}


def build_report(kind, queryset, user=None):
    """Construeix l'informe amb els textos en l'idioma de l'instal·lació."""
    with translation.override(settings.LANGUAGE_CODE):
        return BUILDERS[kind](queryset, user)


def _meta(user, query_params):
    """Dades de l'extracció per a l'auditoria: quan, qui i amb quins filtres."""
    with translation.override(settings.LANGUAGE_CODE):
        meta = [(_('Extraction date'), timezone.localtime().strftime('%d/%m/%Y %H:%M:%S')),
                (_('User'), user.username if user else '')]
        meta += [(key, str(value)) for key, value in (query_params or {}).items()
                 if value not in (None, '') and key not in ('report', 'file_format')]
        return meta


def build_workbook(report, user=None, query_params=None):
    """Llibre d'Excel de l'informe: les dades, i un full amb el resum i les dades de l'extracció."""
    from statistics.views.reports_views import add_row, adjust_column_widths, black_fill, white_bold_font

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = report.title[:31]
    row = add_row(sheet, 0, report.headers, fill=black_fill, font=white_bold_font)
    for values in report.rows:
        row = add_row(sheet, row, values)
    adjust_column_widths(sheet)
    with translation.override(settings.LANGUAGE_CODE):
        info = workbook.create_sheet(title=_('Summary and extraction')[:31])
        info_row = 0
        for label, value in report.summary + _meta(user, query_params):
            info_row = add_row(info, info_row, [label, value])
        if report.truncated:
            info_row = add_row(info, info_row, [_('Warning'), _('Only the first %(n)s managements are included; narrow the filters.') % {'n': MAX_ROWS}])
    adjust_column_widths(info)
    return workbook


def render_xlsx(report, user=None, query_params=None):
    buffer = BytesIO()
    build_workbook(report, user, query_params).save(buffer)
    return buffer.getvalue()


PDF_TEMPLATE = """
<html><head><meta charset="utf-8"><style>
@page { size: a4 landscape; margin: 1.2cm; }
body { font-family: Helvetica, Arial, sans-serif; font-size: 7pt; color: #222; }
h1 { font-size: 13pt; margin: 0 0 4px 0; }
p { margin: 2px 0; }
table { width: 100%; border-collapse: collapse; }
th { text-align: left; background: #333; color: #fff; padding: 3px; font-size: 7pt; }
td { padding: 3px; border-bottom: 1px solid #ddd; vertical-align: top; }
.summary td { border: none; padding: 1px 6px 1px 0; font-size: 8pt; }
.muted { color: #666; }
</style></head><body>
<h1>{{ title }}</h1>
<p class="muted">{% for label, value in meta %}{{ label }}: {{ value }}{% if not forloop.last %} · {% endif %}{% endfor %}</p>
{% if truncated %}<p><b>{{ truncated }}</b></p>{% endif %}
{% if summary %}<table class="summary">{% for label, value in summary %}<tr><td width="30%"><b>{{ label }}</b></td><td>{{ value }}</td></tr>{% endfor %}</table><br/>{% endif %}
<table repeat="1">
<thead><tr>{% for header, width in headers %}<th width="{{ width }}%">{{ header }}</th>{% endfor %}</tr></thead>
<tbody>{% for row in rows %}<tr>{% for value in row %}<td>{{ value|default_if_none:""|linebreaksbr }}</td>{% endfor %}</tr>{% endfor %}</tbody>
</table>
</body></html>
"""


PDF_MAX_CELL_LENGTH = 600


def _shorten(value):
    text = str(value)
    return text if len(text) <= PDF_MAX_CELL_LENGTH else text[:PDF_MAX_CELL_LENGTH].rstrip() + '…'


def _column_widths(headers, rows):
    """(capçalera, % d'amplada) per columna: més ample on el contingut és més llarg, entre 7 i 40 punts de pes."""
    weights = []
    for index, header in enumerate(headers):
        lengths = [len(str(row[index])) for row in rows[:200] if index < len(row)]
        typical = sum(lengths) / len(lengths) if lengths else 0
        # Mai més estreta que la seva capçalera (la paraula més llarga), ni més ample de 40
        longest_word = max((len(word) for word in str(header).split()), default=0)
        weights.append(min(max(longest_word * 1.1, typical, 7), 40))
    total = sum(weights) or 1
    # Text amb punt decimal, perquè el locale de l'idioma no el converteixi en coma
    return [(header, f'{weight * 100 / total:.1f}') for header, weight in zip(headers, weights)]


def render_pdf(report, user=None, query_params=None):
    from communication.utils.communication_service import _create_pdf_with_table_rowheight_retry

    with translation.override(settings.LANGUAGE_CODE):
        truncated = (_('Only the first %(n)s managements are included; narrow the filters.') % {'n': MAX_ROWS}
                     if report.truncated else '')
        # Una columna sencera buida es quedaria sense amplada al PDF: les cel·les buides porten un guió.
        # Els textos molt llargs es retallen perquè una fila no pot ser més alta que la pàgina
        rows = [['-' if value in (None, '') else _shorten(value) for value in row] for row in report.rows]
        html = Template(PDF_TEMPLATE).render(Context({
            'title': report.title, 'headers': _column_widths(report.headers, rows), 'summary': report.summary,
            'rows': rows,
            'meta': _meta(user, query_params), 'truncated': truncated,
        }))
    buffer = BytesIO()
    status = _create_pdf_with_table_rowheight_retry(html, buffer)
    if status.err:
        raise RuntimeError("Error generating the incident report PDF")
    return buffer.getvalue()


def render_report(kind, fmt, queryset, user=None, query_params=None):
    """Retorna (bytes, extensió) de l'informe en el format demanat."""
    report = build_report(kind, queryset, user)
    if fmt == 'pdf':
        return render_pdf(report, user, query_params), 'pdf'
    return render_xlsx(report, user, query_params), 'xlsx'
