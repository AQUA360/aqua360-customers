"""
Utilitats de les incidències (gestió SAC).

L'aplicació dona les eines; cada client decideix com les fa servir: terminis,
avisos, escalats, pauses i justificant es configuren per tipus o per
estat i, si no es configuren, no fan res.
"""
import datetime
import logging
import uuid

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from coredata.models import ConfigProject
from coredata.utils.working_days import add_working_days, count_working_days, subtract_working_days
from notification.models import Incident, IncidentType, Notification

logger = logging.getLogger(__name__)

NOTIFICATION_MODULE = 'incident'
NOTIFICATION_ENTITY = 'incidents'
DEFAULT_RETENTION_YEARS = 5


def get_config(token, default=None):
    """Return a ConfigProject value or the default when it is missing or empty."""
    config = ConfigProject.objects.filter(token=token).first()
    return config.value if config and config.value not in (None, '') else default


def get_closed_status_token():
    """Return the token of the incident status that means closed."""
    return get_config('incident_status_closed_token', '2')


def incident_exploitation(incident):
    """Explotació de la incidència (per als festius propis de l'explotació)."""
    for path in (
        ('contract', 'supply_point_default', 'connection', 'exploitation'),
        ('supply_point', 'connection', 'exploitation'),
        ('cluster', 'connection', 'exploitation'),
    ):
        value = incident
        for attr in path:
            value = getattr(value, attr, None)
            if value is None:
                break
        if value is not None:
            return value
    return None


def _end_of_day(date):
    """Final del dia en hora local: els terminis en dies vencen a la mitjanit."""
    return timezone.make_aware(datetime.datetime.combine(date, datetime.time(23, 59, 59)))


def shift(moment, amount, unit, exploitation=None, backwards=False):
    """Mou una data i hora la quantitat indicada en la unitat del termini."""
    if unit == IncidentType.UNIT_HOURS:
        delta = datetime.timedelta(hours=amount)
        return moment - delta if backwards else moment + delta
    if unit == IncidentType.UNIT_NATURAL_DAYS:
        delta = datetime.timedelta(days=amount)
        return moment - delta if backwards else moment + delta
    local = timezone.localtime(moment)
    move = subtract_working_days if backwards else add_working_days
    date = move(local.date(), amount, exploitation)
    return timezone.make_aware(datetime.datetime.combine(date, local.time().replace(tzinfo=None)))


def compute_due_at(incident_type, start, exploitation=None):
    """
    Data límit segons el termini del tipus a partir de start (data i hora de
    registre). Retorna None si el tipus no té termini.
    """
    if not incident_type or incident_type.due_term is None or start is None:
        return None
    if incident_type.due_unit == IncidentType.UNIT_HOURS:
        return start + datetime.timedelta(hours=incident_type.due_term)
    start_date = timezone.localtime(start).date()
    if incident_type.due_unit == IncidentType.UNIT_NATURAL_DAYS:
        return _end_of_day(start_date + datetime.timedelta(days=incident_type.due_term))
    return _end_of_day(add_working_days(start_date, incident_type.due_term, exploitation))


def pending_incidents(queryset=None):
    """Restrict a queryset to active incidents that are not closed."""
    if queryset is None:
        queryset = Incident.objects.all()
    return queryset.filter(is_active=True).exclude(status__token=get_closed_status_token())


def is_overdue(incident, closed_token=None, now=None):
    """Pendent, sense pausa i amb la data límit passada."""
    if not incident.due_at or incident.paused_at:
        return False
    if incident.due_at >= (now or timezone.now()):
        return False
    closed_token = closed_token if closed_token is not None else get_closed_status_token()
    return not (incident.status and incident.status.token == closed_token)


# --- Avisos ---------------------------------------------------------------

def _notify(user_ids, name, description, incident=None):
    """Create one in-app notification per user, linked to the incident when given."""
    for user_id in {user_id for user_id in user_ids if user_id}:
        Notification.objects.create(
            token=str(uuid.uuid4()),
            name=name,
            description=description,
            module=NOTIFICATION_MODULE,
            entity=NOTIFICATION_ENTITY,
            object_id=str(incident.id) if incident else None,
            is_active=True,
            user_id=user_id,
        )


def _label(incident):
    return incident.name or incident.token or '-'


def _format_due(incident):
    local = timezone.localtime(incident.due_at)
    if incident.type and incident.type.due_unit == IncidentType.UNIT_HOURS:
        return local.strftime('%d/%m/%Y %H:%M')
    return local.strftime('%d/%m/%Y')


def notify_assignment(incident):
    """Un cop confirmada la transacció, avisa l'usuari assignat de la incidència."""
    if not incident.assigned_to_id:
        return

    def _send():
        """Create the assignment notification for the incident assignee."""
        with translation.override(settings.LANGUAGE_CODE):
            description = _("You have been assigned the incident %(incident)s") % {'incident': _label(incident)}
            if incident.due_at:
                description += ' ' + _("(due %(date)s)") % {'date': _format_due(incident)}
            _notify([incident.assigned_to_id], _("Incident assigned"), description, incident)

    transaction.on_commit(_send)


def notify_due_incidents(today=None):
    """
    Crea una notificació per usuari assignat amb les seves incidències pendents
    que vencen avui o ja han vençut. Retorna el nombre de notificacions.
    """
    today = today or timezone.localdate()
    incidents = pending_incidents().filter(
        assigned_to__isnull=False, due_at__isnull=False, paused_at__isnull=True,
        due_at__lte=_end_of_day(today),
    ).order_by('due_at')

    by_user = {}
    for incident in incidents:
        by_user.setdefault(incident.assigned_to_id, []).append(incident)

    with translation.override(settings.LANGUAGE_CODE):
        for user_id, user_incidents in by_user.items():
            text = ', '.join(_label(i) for i in user_incidents[:5])
            if len(user_incidents) > 5:
                text += ' ' + _("and %(count)s more") % {'count': len(user_incidents) - 5}
            if len(user_incidents) == 1:
                description = _("You have a pending incident due: %(incidents)s") % {'incidents': text}
            else:
                description = _("You have %(count)s pending incidents due: %(incidents)s") % {
                    'count': len(user_incidents), 'incidents': text,
                }
            # Amb una sola incidència la notificació l'obre directament
            _notify([user_id], _("Pending incidents"), description,
                    user_incidents[0] if len(user_incidents) == 1 else None)
    return len(by_user)


def escalation_recipients(incident_type):
    """Users to notify when an incident of this type is escalated."""
    user_ids = set()
    if incident_type.escalation_user_id:
        user_ids.add(incident_type.escalation_user_id)
    if incident_type.escalation_group_id:
        user_ids.update(
            incident_type.escalation_group.user_set.filter(is_active=True).values_list('id', flat=True)
        )
    return user_ids


def check_incident_deadlines(now=None):
    """
    Revisa els terminis de les incidències pendents i envia, un sol cop cadascun:
    l'avís previ al venciment (a l'assignat), l'escalat després del venciment
    (a l'usuari o grup del tipus) i l'avís de pausa massa llarga (a l'assignat).
    """
    now = now or timezone.now()
    result = {'warned': 0, 'escalated': 0, 'pause_warned': 0}
    incidents = pending_incidents().select_related(
        'type', 'status', 'type__escalation_group',
        'contract__supply_point_default__connection__exploitation',
        'supply_point__connection__exploitation', 'cluster__connection__exploitation',
    )

    with translation.override(settings.LANGUAGE_CODE):
        # Només les que encara poden generar un avís o un escalat
        for incident in incidents.filter(due_at__isnull=False, paused_at__isnull=True).filter(
            Q(warned_at__isnull=True, type__warning_before__isnull=False, assigned_to__isnull=False)
            | Q(escalated_at__isnull=True, type__escalation_after__isnull=False)
        ):
            incident_type = incident.type
            if not incident_type:
                continue
            exploitation = None
            if incident_type.due_unit == IncidentType.UNIT_BUSINESS_DAYS:
                exploitation = incident_exploitation(incident)

            if incident_type.warning_before is not None and not incident.warned_at and incident.assigned_to_id:
                if now >= shift(incident.due_at, incident_type.warning_before, incident_type.due_unit, exploitation, backwards=True):
                    _notify([incident.assigned_to_id], _("Incident about to expire"),
                            _("The incident %(incident)s is due %(date)s") % {
                                'incident': _label(incident), 'date': _format_due(incident)},
                            incident)
                    Incident.objects.filter(pk=incident.pk).update(warned_at=now)
                    result['warned'] += 1

            if incident_type.escalation_after is not None and not incident.escalated_at:
                if now >= shift(incident.due_at, incident_type.escalation_after, incident_type.due_unit, exploitation):
                    recipients = escalation_recipients(incident_type)
                    if recipients:
                        _notify(recipients, _("Incident escalated"),
                                _("The incident %(incident)s is overdue since %(date)s") % {
                                    'incident': _label(incident), 'date': _format_due(incident)},
                                incident)
                    Incident.objects.filter(pk=incident.pk).update(escalated_at=now)
                    result['escalated'] += 1

        for incident in incidents.filter(paused_at__isnull=False, pause_warned_at__isnull=True,
                                         status__max_pause_days__isnull=False):
            days = count_working_days(timezone.localtime(incident.paused_at).date(), timezone.localdate(now),
                                      incident_exploitation(incident))
            if days > incident.status.max_pause_days:
                _notify([incident.assigned_to_id or incident.created_by_id], _("Incident paused for too long"),
                        _("The incident %(incident)s has been in %(status)s for %(days)s business days") % {
                            'incident': _label(incident), 'status': incident.status.name, 'days': days},
                        incident)
                Incident.objects.filter(pk=incident.pk).update(pause_warned_at=now)
                result['pause_warned'] += 1
    return result


# --- Pausa i tancament (es criden des del senyal de canvi d'estat) ---------

def apply_status_change(instance, previous_status, now=None):
    """
    Ajusta la incidència al canvi d'estat: data de tancament, inici i fi de la
    pausa del termini (en sortir de la pausa, la data límit s'allarga el temps
    que ha estat aturada) i, si es reobre, permet tornar a avisar.
    """
    now = now or timezone.now()
    closed_token = get_closed_status_token()
    new_status = instance.status

    if new_status and new_status.token == closed_token:
        instance.closed_at = now
        # Si no s'havia informat la resolució real, coincideix amb el tancament
        if not instance.resolved_at:
            instance.resolved_at = now
    elif previous_status and previous_status.token == closed_token:
        instance.closed_at = None
        instance.resolved_at = None

    pauses_now = bool(new_status and new_status.pauses_due)
    if pauses_now and not instance.paused_at:
        instance.paused_at = now
    elif not pauses_now and instance.paused_at:
        if instance.due_at:
            unit = instance.type.due_unit if instance.type else IncidentType.UNIT_NATURAL_DAYS
            if unit == IncidentType.UNIT_BUSINESS_DAYS:
                days = count_working_days(timezone.localtime(instance.paused_at).date(), timezone.localdate(now),
                                          incident_exploitation(instance))
                instance.due_at = shift(instance.due_at, days, unit, incident_exploitation(instance))
            else:
                instance.due_at = instance.due_at + (now - instance.paused_at)
            # Amb una data límit nova, els avisos es poden tornar a enviar
            instance.warned_at = None
            instance.escalated_at = None
        instance.paused_at = None
        instance.pause_warned_at = None


REFERENCE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
REFERENCE_LENGTH = 10


def generate_reference():
    """Referència alfanumèrica aleatòria i única (sense caràcters ambigus), per verificar els justificants."""
    import secrets
    while True:
        reference = ''.join(secrets.choice(REFERENCE_ALPHABET) for _ in range(REFERENCE_LENGTH))
        if not Incident.objects.filter(reference=reference).exists():
            return reference


def format_reference(reference):
    """Referència agrupada per llegir-la millor: ABCDE-FGHJK."""
    if not reference:
        return ''
    half = len(reference) // 2
    return f"{reference[:half]}-{reference[half:]}"


def is_customer_service(incident):
    return bool(incident.type and incident.type.is_customer_service)


def record_first_response(incident, when=None):
    """Desa la primera resposta (primer informe o trucada sortint) si encara no en té."""
    if incident and not incident.first_response_at:
        Incident.objects.filter(pk=incident.pk, first_response_at__isnull=True).update(
            first_response_at=when or timezone.now()
        )


# --- Retenció ---------------------------------------------------------------

def retention_years():
    try:
        return int(get_config('incident_retention_years', DEFAULT_RETENTION_YEARS))
    except (TypeError, ValueError):
        return DEFAULT_RETENTION_YEARS


def retention_limit(now=None):
    """Data a partir de la qual les incidències encara són dins del període de retenció."""
    now = now or timezone.now()
    try:
        return now.replace(year=now.year - retention_years())
    except ValueError:
        # 29 de febrer
        return now.replace(year=now.year - retention_years(), day=28)


def within_retention(incident):
    return bool(incident.created_at and incident.created_at >= retention_limit())


# --- Justificant de registre a l'abonat ------------------------------------

def recipient_email(incident):
    """Correu de contacte de la incidència o, si no en té, el de comunicacions del contracte."""
    if incident.contact_email:
        return incident.contact_email
    contract = incident.contract
    if contract and contract.person_contact_email and contract.person_contact_email.email:
        return contract.person_contact_email.email
    return None


def render_text(text, incident):
    """Substitueix les variables {referencia}, {titol}, {data}, {data_limit}, {tall_causa} i {tall_previsio}."""
    if not text:
        return ''
    cut = incident.supply_cut
    values = {
        'referencia': incident.token or '',
        'titol': incident.name or '',
        'data': timezone.localtime(incident.created_at).strftime('%d/%m/%Y %H:%M') if incident.created_at else '',
        'data_limit': _format_due(incident) if incident.due_at else '',
        'tall_causa': cut.cause.name if cut and cut.cause else '',
        'tall_previsio': timezone.localtime(cut.date_end).strftime('%d/%m/%Y %H:%M') if cut and cut.date_end else '',
    }
    for key, value in values.items():
        text = text.replace('{' + key + '}', value)
    return text


RECEIPT_TEMPLATE_NAME = "incident_receipt_template.html"

# Esdeveniments de la cronologia que són visibles per al ciutadà al justificant:
# les interaccions i els canvis d'estat, no les notes internes ni els canvis de camp.
RECEIPT_TIMELINE_KINDS = ('created', 'status', 'call', 'communication_sent', 'interaction', 'closed')


def _receipt_company(incident):
    """Empresa del justificant: la del contracte (amb diverses empreses), la de l'explotació o la per defecte."""
    from service.models import Company
    from service.utils.contract_company import get_contract_company

    exploitation = incident_exploitation(incident)
    return (
        get_contract_company(incident.contract)
        or (exploitation.company if exploitation else None)
        or Company.objects.filter(is_default=True).first()
    )


def _receipt_texts(company):
    """Peu de factura i llei de protecció de dades de l'empresa, en l'idioma actiu (amb el text base de reserva)."""
    if not company:
        return None, None
    language = translation.get_language()

    def pick(related_name, field, base):
        translated = getattr(company, related_name).filter(language=language).values_list(field, flat=True).first()
        return translated or base or None

    return (
        pick('invoice_footer_text_i18n', 'invoice_footer_text', company.invoice_footer_text),
        pick('data_protection_law_text_i18n', 'data_protection_law_text', company.data_protection_law_text),
    )


def _receipt_timeline(incident):
    """Cronologia de la incidència per al justificant, de la més antiga a la més recent."""
    from notification.utils.incident_timeline import build_timeline

    events = [event for event in build_timeline(incident) if event['kind'] in RECEIPT_TIMELINE_KINDS]
    return [{
        'date': timezone.localtime(event['date']).strftime('%d/%m/%Y %H:%M'),
        'title': event['title'],
        'detail': event['detail'],
    } for event in reversed(events)]


def _pair_rows(rows):
    """Agrupa les files (etiqueta, valor) de dues en dues: format que fan servir les plantilles personalitzades anteriors."""
    pairs = []
    for index in range(0, len(rows), 2):
        pair = rows[index:index + 2]
        if len(pair) == 1:
            pair = pair + [('', '')]
        pairs.append(pair[0] + pair[1])
    return pairs


def _split_columns(rows):
    """Reparteix les files (etiqueta, valor) en dues columnes independents: la primera és la que s'omple primer."""
    half = (len(rows) + 1) // 2
    return rows[:half], rows[half:]


def build_receipt_html(incident):
    """
    Return the receipt HTML, rendered from the base template like an invoice: both logos in the
    header, the request data in two columns, its timeline and the company footer and data protection text.
    """
    from django.template.loader import render_to_string

    from service.utils.contract_company import build_logo_path, company_colors
    from service.utils.exploitation_logo import exploitation_logo_source

    with translation.override(settings.LANGUAGE_CODE):
        rows = [
            (_("Date and time"), timezone.localtime(incident.created_at).strftime('%d/%m/%Y %H:%M:%S')),
        ]
        if incident.claim_date:
            rows.insert(0, (_("Claim date"), timezone.localtime(incident.claim_date).strftime('%d/%m/%Y %H:%M')))
        rows += [
            (_("Channel"), incident.channel.name if incident.channel else '-'),
            (_("Type"), incident.type.name if incident.type else '-'),
        ]
        if incident.contract:
            rows.append((_("Contract"), incident.contract.token or ''))
        if incident.due_at:
            rows.append((_("Maximum resolution date"), _format_due(incident)))
        if incident.resolved_at:
            rows.append((_("Resolution date"), timezone.localtime(incident.resolved_at).strftime('%d/%m/%Y %H:%M')))
        if incident.closed_at:
            rows.append((_("Closing date"), timezone.localtime(incident.closed_at).strftime('%d/%m/%Y %H:%M')))
        if incident.reference:
            rows.append((_("Verification code"), format_reference(incident.reference)))
        left_rows, right_rows = _split_columns(rows)
        wide_rows = [
            (_("Subject"), incident.name or ''),
            (_("Content"), incident.description or ''),
        ]
        company = _receipt_company(incident)
        footer_text, data_protection_law_text = _receipt_texts(company)
        return render_to_string(RECEIPT_TEMPLATE_NAME, {
            'exploitation_logo': exploitation_logo_source(incident_exploitation(incident)),
            'company_logo': build_logo_path(company.logo.name) if company and company.logo else None,
            'color': company_colors(company)[0],
            'title': _("Registration receipt"),
            'reference_label': _("Reference"),
            'reference': incident.token or '',
            'intro': render_text(incident.type.receipt_text if incident.type else '', incident),
            'rows': _pair_rows(rows),
            'left_rows': left_rows,
            'right_rows': right_rows,
            'wide_rows': wide_rows,
            'resolution_label': _("Resolution"),
            'resolution': incident.resolution if (incident.closed_at or incident.resolved_at) else '',
            'timeline_label': _("Timeline"),
            'date_label': _("Date and time"),
            'event_label': _("Event"),
            'detail_label': _("Detail"),
            'timeline': _receipt_timeline(incident),
            'footer': _("Keep this reference to check the status of your request."),
            'footer_text': footer_text,
            'data_protection_law_text': data_protection_law_text,
        })


def generate_receipt(incident):
    """Genera el justificant en PDF, el desa al gestor documental i el vincula a la incidència."""
    from io import BytesIO

    from django.core.files.base import ContentFile

    from communication.utils.communication_service import _create_pdf_with_table_rowheight_retry
    from documentmanager.utils.main_utils import upload_document

    buffer = BytesIO()
    status = _create_pdf_with_table_rowheight_retry(build_receipt_html(incident), buffer)
    if status.err:
        raise Exception("Error generating incident receipt PDF")
    # Nom descriptiu i amb extensió perquè es reconegui com a PDF en descarregar-lo
    filename = f"Justificant_registre_incidencia_{incident.token}.pdf"
    document = upload_document(
        file=ContentFile(buffer.getvalue(), name=filename),
        entity="INCIDENT",
        field="RECEIPT",
        entity_id=incident.id,
        entity_token=incident.token,
        folder="",
        service=settings.DOCUMENT_MANAGER_SERVICES.get("incident", settings.DOCUMENT_MANAGER_SERVICES.get("statistics", "hdd")),
        document_name=filename,
        date=timezone.now(),
    )
    # Justificant nou: encara no s'ha enviat
    Incident.objects.filter(pk=incident.pk).update(receipt_document=document, receipt_sent_at=None)
    incident.receipt_document = document
    incident.receipt_sent_at = None
    return document, buffer.getvalue()


class ReceiptEmailError(Exception):
    """El justificant s'ha generat però no s'ha pogut enviar per correu."""


def send_receipt(incident):
    """
    Genera el justificant i l'envia per correu si hi ha adreça. Retorna True si
    s'ha enviat; el document es genera igualment perquè es pugui lliurar per
    altres vies. Si falla l'enviament, llança ReceiptEmailError.
    """
    from notification.utils.staff_email import send_staff_email

    document, pdf = generate_receipt(incident)
    email = recipient_email(incident)
    if not email:
        return False
    with translation.override(settings.LANGUAGE_CODE):
        subject = _("Receipt of your request %(reference)s") % {'reference': incident.token}
        html = build_receipt_html(incident)
    try:
        send_staff_email(email, subject, html, attachments=[(document.document_name or f"Justificant_registre_incidencia_{incident.token}.pdf", pdf)])
    except Exception as exc:
        raise ReceiptEmailError(str(exc)) from exc
    # Només si el justificant vinculat encara és aquest: un enviament simultani en pot haver generat un altre
    Incident.objects.filter(pk=incident.pk, receipt_document=document).update(receipt_sent_at=timezone.now())
    return True


def blocking_incident(contract):
    """Incidència oberta del contracte d'un tipus que bloqueja les ofertes comercials."""
    if not contract:
        return None
    return pending_incidents(Incident.objects.filter(contract=contract, type__blocks_commercial=True)).first()
