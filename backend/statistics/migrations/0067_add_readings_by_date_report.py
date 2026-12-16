from django.db import migrations


def add_report(apps, schema_editor):
    AvailableReport = apps.get_model('statistics', 'AvailableReport')
    consumption = AvailableReport.objects.filter(
        function_name='billing_detailed_consumption_summary'
    ).first()
    AvailableReport.objects.get_or_create(
        function_name='readings_by_date_report',
        defaults={
            'name': 'Lectures per dates',
            'description': (
                "Una fila per lectura del rang de dates (incloses les de control), amb contracte, "
                "ruta i ordre. No depèn de la facturació."
            ),
            'is_active': True,
            'section': consumption.section if consumption else None,
            'download_button_name': 'Descarregar CSV',
            'has_custom_config': False,
            'required_fields': ['date_range', 'exploitation_id'],
            'position': consumption.position + 1 if consumption else 100,
        },
    )


def remove_report(apps, schema_editor):
    AvailableReport = apps.get_model('statistics', 'AvailableReport')
    AvailableReport.objects.filter(function_name='readings_by_date_report').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('statistics', '0066_add_accounting_traceability_report'),
    ]

    operations = [
        migrations.RunPython(add_report, remove_report),
    ]
