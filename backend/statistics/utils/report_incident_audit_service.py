"""
Informes d'evidències del servei d'atenció al client (SAC) per a l'avaluació i l'auditoria
(registre, seguiment, terminis, compliment, indicadors, satisfacció i traçabilitat).
Fan servir els mateixos informes que la llista de gestions, però es llancen des de la pantalla
d'informes: queden desats com a document i es llisten amb la resta, en Excel o en PDF.
"""
import datetime
import traceback

from django.conf import settings
from django.db.models import Q
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from notification.models import Incident
from notification.utils.incident_reports import REPORT_KINDS, build_report, build_workbook, render_pdf
from statistics.utils.report_advanced_billing_service import parse_date
from statistics.utils.report_pdf_service import get_pdf_export_options, without_pdf_export
from statistics.views.reports_views import save_report

# function_name de l'informe disponible -> tipus d'informe de les gestions
AUDIT_REPORT_FUNCTIONS = {f'incident_audit_{kind}_report': kind for kind in REPORT_KINDS}


def _generate_audit_report(kind, request, task=None):
    try:
        date_range = request.data.get('date_range')
        name = request.data.get('name') or kind
        type_id = request.data.get('type_id')
        exploitation_id = request.data.get('exploitation_id')
        if not date_range or len(date_range) < 2:
            return None, None, None
        start_date = parse_date(date_range[0], make_aware=True)
        end_date = parse_date(date_range[1], make_aware=True)
        if not start_date or not end_date:
            return None, None, None
        # Límit exclusiu: l'inici del dia següent a la data final
        end_limit = timezone.make_aware(datetime.datetime.combine(end_date.date() + datetime.timedelta(days=1), datetime.time.min))

        incidents = Incident.objects.filter(is_active=True, created_at__gte=start_date, created_at__lt=end_limit)
        if exploitation_id and exploitation_id != 'all':
            # Mateixes rutes que incident_exploitation: contracte, punt de subministrament o agrupació
            incidents = incidents.filter(
                Q(contract__supply_point_default__connection__exploitation_id=exploitation_id)
                | Q(supply_point__connection__exploitation_id=exploitation_id)
                | Q(cluster__connection__exploitation_id=exploitation_id)
            )

        report = build_report(kind, incidents)
        with translation.override(settings.LANGUAGE_CODE):
            params = {_('From'): start_date.strftime('%d/%m/%Y'), _('To'): end_date.strftime('%d/%m/%Y')}
        if exploitation_id and exploitation_id != 'all':
            from service.models import Exploitation
            exploitation = Exploitation.objects.filter(id=exploitation_id).first()
            with translation.override(settings.LANGUAGE_CODE):
                params[_('Exploitation')] = exploitation.name if exploitation else exploitation_id
        stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        if get_pdf_export_options() is not None:
            # Els informes ja generen el seu PDF (apaïsat, amb el resum i les dades de l'extracció): el
            # conversor genèric d'Excel a PDF no pot amb textos llargs dins de moltes columnes
            with without_pdf_export():
                document_id = save_report(content=render_pdf(report, None, params), filename=f'report_sac_{kind}_{stamp}.pdf',
                                          name=name, type_id=type_id, start_date=start_date, end_date=end_date)
            return None, document_id, f'report_sac_{kind}_{stamp}.pdf'
        filename = f'report_sac_{kind}_{stamp}.xlsx'
        document_id = save_report(content=build_workbook(report, None, params), filename=filename, name=name,
                                  type_id=type_id, start_date=start_date, end_date=end_date)
        return None, document_id, filename
    except Exception:
        print(f"Error in incident audit report {kind}")
        traceback.print_exc()
        return None, None, None


def _make_generator(kind):
    def generator(request, black_fill, white_bold_font, task=None):
        return _generate_audit_report(kind, request, task)
    generator.__name__ = f'generate_incident_audit_{kind}_report'
    return generator


AUDIT_GENERATORS = {function_name: _make_generator(kind) for function_name, kind in AUDIT_REPORT_FUNCTIONS.items()}
