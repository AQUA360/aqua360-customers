from django.db import migrations

TOKEN = 'odoo_daily_batches_send_on_create'
NAME = (
    "Enviar a Odoo els lots creats pels documents diaris d'integració: true (s'envien en crear-se), "
    "false (només es creen en estat Pendent i s'envien manualment un cop revisats)"
)


def add_config(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    if not ConfigProject.objects.filter(token=TOKEN).exists():
        ConfigProject.objects.create(token=TOKEN, name=NAME, value='false')


def remove_config(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    ConfigProject.objects.filter(token=TOKEN).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('coredata', '0165_integrationaccesstoken'),
    ]

    operations = [
        migrations.RunPython(add_config, remove_config),
    ]
