from django.conf import settings
from django.db import migrations

# (function_name, {idioma: (nom, descripció)}); si l'idioma de la instal·lació no hi és, es fa servir el català
AUDIT_REPORTS = [
    ('incident_audit_registry_report', {
        'ca': ("SAC: Registre de reclamacions",
               "Registre de les gestions amb referència, dates de reclamació, entrada, resolució i tancament, estat, tipus, canal i resolució."),
        'es': ("SAC: Registro de reclamaciones",
               "Registro de las gestiones con referencia, fechas de reclamación, entrada, resolución y cierre, estado, tipo, canal y resolución."),
    }),
    ('incident_audit_tracking_report', {
        'ca': ("SAC: Seguiment de les gestions", "Interaccions i actuacions fetes en cada gestió."),
        'es': ("SAC: Seguimiento de las gestiones", "Interacciones y actuaciones realizadas en cada gestión."),
    }),
    ('incident_audit_deadlines_report', {
        'ca': ("SAC: Temps de resposta i resolució",
               "Dates i temps fins a la primera resposta, la resolució i el tancament de cada gestió."),
        'es': ("SAC: Tiempos de respuesta y resolución",
               "Fechas y tiempos hasta la primera respuesta, la resolución y el cierre de cada gestión."),
    }),
    ('incident_audit_compliance_report', {
        'ca': ("SAC: Compliment dels terminis",
               "Si cada gestió s'ha tancat dins del termini, el retard i les pendents vençudes."),
        'es': ("SAC: Cumplimiento de los plazos",
               "Si cada gestión se ha cerrado dentro del plazo, el retraso y las pendientes vencidas."),
    }),
    ('incident_audit_indicators_report', {
        'ca': ("SAC: Indicadors del servei", "Volum de gestions per tipus, canal, estat i mes de registre."),
        'es': ("SAC: Indicadores del servicio", "Volumen de gestiones por tipo, canal, estado y mes de registro."),
    }),
    ('incident_audit_satisfaction_report', {
        'ca': ("SAC: Satisfacció",
               "Valoracions de les gestions resoltes, percentatge de valoració i valoració mitjana."),
        'es': ("SAC: Satisfacción",
               "Valoraciones de las gestiones resueltas, porcentaje de valoración y valoración media."),
    }),
    ('incident_audit_traceability_report', {
        'ca': ("SAC: Traçabilitat de les gestions", "Cronologia de cada gestió: esdeveniments, detall i persona."),
        'es': ("SAC: Trazabilidad de las gestiones", "Cronología de cada gestión: eventos, detalle y persona."),
    }),
]


def add_incident_audit_reports(apps, schema_editor):
    AvailableReport = apps.get_model('statistics', 'AvailableReport')
    ReportType = apps.get_model('statistics', 'ReportType')

    # Mateixa secció que l'informe de compliment del servei d'atenció
    reference = (AvailableReport.objects.filter(function_name='incident_compliance_report').first()
                 or AvailableReport.objects.filter(function_name='claim_response_time_report').first())
    section = reference.section if reference else ReportType.objects.filter(token='statistics').first()

    language = str(getattr(settings, 'LANGUAGE_CODE', 'ca') or 'ca').split('-')[0].lower()
    for position, (function_name, texts) in enumerate(AUDIT_REPORTS, start=20):
        name, description = texts.get(language, texts['ca'])
        AvailableReport.objects.get_or_create(
            function_name=function_name,
            defaults={
                'name': name,
                'description': description,
                'is_active': True,
                'section': section,
                'download_button_name': 'Descarregar Excel',
                'has_custom_config': False,
                'required_fields': ['date_range', 'exploitation_id'],
                'position': position,
                'allow_pdf_export': True,
            }
        )


def remove_incident_audit_reports(apps, schema_editor):
    AvailableReport = apps.get_model('statistics', 'AvailableReport')
    AvailableReport.objects.filter(function_name__in=[function_name for function_name, _texts in AUDIT_REPORTS]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('statistics', '0066_add_accounting_traceability_report'),
    ]

    operations = [
        migrations.RunPython(add_incident_audit_reports, remove_incident_audit_reports),
    ]
