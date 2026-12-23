from django.db import migrations


# Es creen buits: la funcionalitat queda desactivada fins que s'informa el límit
# (vegeu billing/utils/sepa_accumulated_returns_service.py)
CONFIGS = {
    'sepa_accumulated_returns_limit': (
        "Retorns SEPA acumulats d'un contracte (mateix compte) per canviar-ne la forma de pagament. "
        "Buit o 0: desactivat; 3: actua al tercer retorn"
    ),
    'sepa_accumulated_returns_payment_type': (
        "Retorns SEPA acumulats: codi de la forma de pagament on passa el contracte. "
        "Buit: la de bank_payment_token. No pot ser DIRECT_DEBIT ni BANK_TRANSFER"
    ),
    'sepa_accumulated_returns_months': (
        "Retorns SEPA acumulats: mesos enrere que es compten. Buit: tot l'historial"
    ),
}


def create_config(apps, schema_editor):
    """Crea els paràmetres buits si encara no existeixen."""
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    for token, name in CONFIGS.items():
        ConfigProject.objects.get_or_create(token=token, defaults={'name': name, 'value': ''})


def delete_config(apps, schema_editor):
    """Desfà la migració esborrant els paràmetres."""
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    ConfigProject.objects.filter(token__in=CONFIGS).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0363_commitmentdeposit_person'),
    ]

    operations = [
        migrations.RunPython(create_config, delete_config),
    ]
