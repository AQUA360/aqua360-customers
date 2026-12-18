import importlib.util

from django.db import migrations

TOKEN = 'invoice_serie_by_origin_disabled'
MODULE = 'billing.utils.generate_serie_final_personalized'


def disable_if_personalized(apps, schema_editor):
    """Les instal·lacions amb numeració pròpia (fitxer personalitzat) no fan servir
    la sèrie per origen: es deixa constat al ConfigProject perquè el front amagui la
    pantalla. No toca cap comptador (InvoiceSequence) ni cap factura."""
    try:
        personalized = importlib.util.find_spec(MODULE) is not None
    except (ImportError, ValueError):
        personalized = False
    if not personalized:
        return
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    config = ConfigProject.objects.filter(token=TOKEN).first()
    if config is None:
        ConfigProject.objects.create(
            token=TOKEN, name='Invoice serie by origin disabled', value='true')
    elif str(config.value).lower() != 'true':
        config.value = 'true'
        config.save(update_fields=['value'])


class Migration(migrations.Migration):

    dependencies = [
        ('pricing', '0152_productorigin_invoice_serie'),
        ('coredata', '0168_merge_20261211_1400'),
    ]

    operations = [
        migrations.RunPython(disable_if_personalized, migrations.RunPython.noop),
    ]
