from django.db import migrations

CONFIG_TOKEN = 'invoice_settlement_enabled'


def add_invoice_settlement_enabled_config(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    if not ConfigProject.objects.filter(token=CONFIG_TOKEN).exists():
        ConfigProject.objects.create(
            token=CONFIG_TOKEN,
            name="Liquidació de facturació: agrupa en un sol document les factures separades per empresa",
            value='false',
            file='BILLING'
        )


def remove_invoice_settlement_enabled_config(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    ConfigProject.objects.filter(token=CONFIG_TOKEN).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('coredata', '0177_task_owner'),
    ]

    operations = [
        migrations.RunPython(add_invoice_settlement_enabled_config, remove_invoice_settlement_enabled_config),
    ]
