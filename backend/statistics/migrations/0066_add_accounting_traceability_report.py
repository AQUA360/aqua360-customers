from django.db import migrations


def add_report(apps, schema_editor):
    AvailableReport = apps.get_model('statistics', 'AvailableReport')
    accounting = AvailableReport.objects.filter(function_name='general_accounting_report').first()
    AvailableReport.objects.get_or_create(
        function_name='accounting_traceability_report',
        defaults={
            'name': 'Traçabilitat de la comptabilitat',
            'description': (
                "Excel amb les factures, línies de factura i moviments de cobrament que formen "
                "l'informe comptable, cadascun amb el compte comptable que l'ha declarat."
            ),
            'is_active': False,
            'section': accounting.section if accounting else None,
            'download_button_name': 'Descarregar Excel',
            'has_custom_config': True,
            'required_fields': ['date_range'],
            'position': accounting.position + 1 if accounting else 27,
        }
    )


def remove_report(apps, schema_editor):
    AvailableReport = apps.get_model('statistics', 'AvailableReport')
    AvailableReport.objects.filter(function_name='accounting_traceability_report').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('statistics', '0065_dailydocument_integration_send_batch'),
    ]

    operations = [
        migrations.RunPython(add_report, remove_report),
    ]
