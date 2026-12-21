from django.db import migrations

CONFIGS = [
    ('reading_consumption_min_factor', 'Factor mínim del marge de consum de les lectures', '0.3'),
    ('reading_consumption_max_factor', 'Factor màxim del marge de consum de les lectures', '1.7'),
]


def add_configs(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    for token, name, value in CONFIGS:
        if not ConfigProject.objects.filter(token=token).exists():
            ConfigProject.objects.create(token=token, name=name, value=value, file='General')


def remove_configs(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    ConfigProject.objects.filter(token__in=[c[0] for c in CONFIGS]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('coredata', '0173_personpiggybankmovement_commitment_deposit'),
    ]

    operations = [
        migrations.RunPython(add_configs, remove_configs),
    ]
