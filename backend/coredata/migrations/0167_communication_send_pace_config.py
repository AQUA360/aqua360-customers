from django.db import migrations

CONFIGS = [
    (
        'communication_send_batch_size',
        "Comunicacions que s'envien de cop en cada tanda d'enviament (nombre enter, mínim 1). "
        "Buit o invàlid: 12",
        '12',
    ),
    (
        'communication_send_batch_pause_seconds',
        "Segons d'espera entre una tanda d'enviament de comunicacions i la següent (nombre enter, mínim 1). "
        "Buit o invàlid: 30. Convé ajustar-ho als límits d'enviament del proveïdor de correu",
        '25',
    ),
]


def add_configs(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    for token, name, value in CONFIGS:
        if not ConfigProject.objects.filter(token=token).exists():
            ConfigProject.objects.create(token=token, name=name, value=value)


def remove_configs(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    ConfigProject.objects.filter(token__in=[token for token, _, _ in CONFIGS]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('coredata', '0166_add_odoo_daily_batches_send_config'),
    ]

    operations = [
        migrations.RunPython(add_configs, remove_configs),
    ]
