from django.db import migrations

TOKEN = 'invoice_serie_by_origin_disabled'


def create_default(apps, schema_editor):
    """Deixa constat el token a totes les instal·lacions (valor «false») perquè la
    configuració el pugui llegir sense 404. No toca el valor si ja existeix: les
    instal·lacions amb numeració pròpia el tenen a «true»."""
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    ConfigProject.objects.get_or_create(
        token=TOKEN,
        defaults={'name': 'Invoice serie by origin disabled', 'value': 'false'},
    )


class Migration(migrations.Migration):

    dependencies = [
        ('coredata', '0171_merge_20261216_1146'),
    ]

    operations = [
        migrations.RunPython(create_default, migrations.RunPython.noop),
    ]
