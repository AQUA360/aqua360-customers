from django.db import migrations

TOKEN = 'fictitious_meter_code_prefix'
NAME = (
    "Prefix del codi dels comptadors ficticis (contractes sense comptador): "
    "els comptadors amb un codi que comença per aquest text es marquen com a «sense comptador»"
)


def add_config(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    ConfigProject.objects.get_or_create(token=TOKEN, defaults={'name': NAME, 'value': 'SC'})


def remove_config(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    ConfigProject.objects.filter(token=TOKEN).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('coredata', '0169_add_contract_request_require_paid_invoice_config'),
    ]

    operations = [
        migrations.RunPython(add_config, remove_config),
    ]
