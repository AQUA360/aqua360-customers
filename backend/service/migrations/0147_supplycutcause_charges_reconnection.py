from django.db import migrations, models


# Motius de les dades inicials que no es cobren en reobrir el tall:
# 3 = Problemes de seguretat, 4 = Manteniment o obres.
NO_CHARGE_CAUSE_TOKENS = ['3', '4']


def mark_no_charge_causes(apps, schema_editor):
    SupplyCutCause = apps.get_model('service', 'SupplyCutCause')
    SupplyCutCause.objects.filter(token__in=NO_CHARGE_CAUSE_TOKENS).update(charges_reconnection=False)


class Migration(migrations.Migration):

    dependencies = [
        ('service', '0146_supplypointmeterhistory'),
    ]

    operations = [
        migrations.AddField(
            model_name='supplycutcause',
            name='charges_reconnection',
            field=models.BooleanField(
                default=True,
                help_text="La reobertura ràpida d'un tall amb aquest motiu proposa la factura de reconnexió. "
                          "Fals = no es cobra per defecte (seguretat, manteniment o obres); l'usuari la pot activar.",
            ),
        ),
        migrations.RunPython(mark_no_charge_causes, migrations.RunPython.noop),
    ]
