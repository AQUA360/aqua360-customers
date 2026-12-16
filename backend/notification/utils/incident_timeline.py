"""
Cronologia unificada d'una incidència: totes les interaccions i canvis en ordre,
per reconstruir-ne la tramitació (traçabilitat i càrrega de la prova).
"""
from django.conf import settings
from django.utils import translation
from django.utils.translation import gettext as _


def _user(user):
    return user.username if user else None


def build_timeline(incident, user=None):
    """Return the incident events sorted by date (most recent first).

    Communications are only included when `user` can view them.
    """
    from coredata.models import CallRegister
    from logger.models import LogIncidentChange, LogIncidentStatusChange

    events = []

    def add(date, kind, title, detail=None, user=None):
        if date:
            events.append({'date': date, 'kind': kind, 'title': title, 'detail': detail, 'user': _user(user)})

    with translation.override(settings.LANGUAGE_CODE):
        add(incident.created_at, 'created', _("Incident registered"),
            _(incident.channel.name) if incident.channel and incident.channel.name else None, incident.created_by)

        for log in LogIncidentStatusChange.objects.filter(object=incident).select_related('previous_status', 'current_status', 'user'):
            if log.previous_status_id is None:
                continue
            add(log.timestamp, 'status', _("Status change"),
                f"{_(log.previous_status.name) if log.previous_status and log.previous_status.name else '-'} → {_(log.current_status.name) if log.current_status and log.current_status.name else '-'}",
                log.user)

        for log in LogIncidentChange.objects.filter(object=incident).select_related('user'):
            add(log.timestamp, 'change', _("Field modified: %(field)s") % {'field': log.field},
                f"{log.old_value or '-'} → {log.new_value or '-'}", log.user)

        for call in CallRegister.objects.filter(incident=incident).select_related('user', 'person_contact'):
            person_contact = call.person_contact
            if call.channel == 'EMAIL':
                contact = call.email or (person_contact.email if person_contact else None)
            else:
                contact = call.phone or (person_contact.phone if person_contact else None)
            # L'estat d'atenció només té sentit en les trucades, no en els correus
            status = None if call.channel == 'EMAIL' else (_("answered") if call.answered else _("not answered"))
            detail = [contact, status, call.comment]
            is_inbound = call.direction == CallRegister.DIRECTION_INBOUND or call.contacted_by_client
            if call.channel == 'EMAIL':
                title = _("Inbound email") if is_inbound else _("Outbound email")
            else:
                title = _("Inbound call") if is_inbound else _("Outbound call")
            add(call.call_start or call.incoming_at or call.time_call or call.created_at, 'call', title,
                ' · '.join(str(item) for item in detail if item), call.user)

        for report in incident.reports.select_related('user', 'deleted_by'):
            add(report.created_at, 'report', _("Report %(token)s") % {'token': report.token}, report.description, report.user)
            if not report.is_active:
                add(report.deleted_at, 'report_deleted', _("Report %(token)s deleted") % {'token': report.token},
                    report.deletion_reason, report.deleted_by)

        for observation in incident.observations.select_related('user'):
            # Una interacció esborrada deixa de ser pública (no surt al justificant), però queda a la traça
            if observation.is_interaction and observation.is_active:
                add(observation.created_at, 'interaction', _("Interaction"), observation.observation, observation.user)
            else:
                add(observation.created_at, 'observation', _("Observation"), observation.observation, observation.user)

        can_view_communications = bool(user and user.has_perm('communication.view_communication'))
        communications = incident.communications.filter(is_active=True).select_related('user', 'person') \
            if can_view_communications else []
        for communication in communications:
            recipient = str(communication.person).strip() if communication.person else None
            detail = ' · '.join(str(item) for item in [communication.type_names, recipient] if item)
            add(communication.created_at, 'communication',
                _("Communication %(token)s") % {'token': communication.token}, detail, communication.user)
            add(communication.sent_at, 'communication_sent',
                _("Communication %(token)s sent") % {'token': communication.token}, detail)

        for task in incident.tasks.all():
            add(task.created_at, 'task', _("Task: %(name)s") % {'name': task.name or '-'},
                task.set_date.isoformat() if task.set_date else None)

        add(incident.receipt_sent_at, 'receipt', _("Receipt sent"), incident.contact_email)
        add(incident.closed_at, 'closed', _("Incident closed"), incident.resolution)
        if not incident.is_active:
            add(incident.deleted_at, 'deleted', _("Incident deleted"), None, incident.deleted_by)

    events.sort(key=lambda event: event['date'], reverse=True)
    return events
