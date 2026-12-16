from django.db import migrations

TOKEN = 'contract_request_require_paid_invoice'
NAME = (
    "No permetre crear el contracte fins que s'hagi cobrat la factura de la sol·licitud de contracte: "
    "true (es bloqueja mentre hi hagi una factura activa sense cobrar), false (no es comprova)"
)


def add_config(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    ConfigProject.objects.get_or_create(token=TOKEN, defaults={'name': NAME, 'value': 'false'})


def remove_config(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    ConfigProject.objects.filter(token=TOKEN).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('coredata', '0168_merge_20261211_1400'),
    ]

    operations = [
        migrations.RunPython(add_config, remove_config),
    ]
