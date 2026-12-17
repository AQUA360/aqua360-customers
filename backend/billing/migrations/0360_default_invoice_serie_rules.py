from django.db import migrations

DISABLED_TOKEN = 'invoice_serie_by_origin_disabled'
BAIL_ORIGIN_TOKEN = 'fianca'

# (nom, tipus de negoci), en l'ordre en què s'avaluen
DEFAULT_RULES = [
    ('Consum', 'consumption'),
    ('Altes', 'registration'),
    ('Escomeses', 'connection'),
    ('Subministrament', 'supply'),
    ('Altres', 'other'),
    ("Despeses d'impagats", 'unpaid_fee'),
    ('Fiances', 'bail'),
]


def create_defaults(apps, schema_editor):
    """Origen «Fiança» i una regla per tipus de negoci amb la sèrie ordinària, perquè
    la pantalla ja es pugui fer servir. Cap regla canvia la numeració: només cal
    canviar-ne la sèrie. Les instal·lacions noves ho reben amb `initial_data`; les
    que tenen numeració pròpia no es toquen."""
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    ProductOrigin = apps.get_model('pricing', 'ProductOrigin')
    InvoiceSerie = apps.get_model('billing', 'InvoiceSerie')
    InvoiceSerieRule = apps.get_model('billing', 'InvoiceSerieRule')

    disabled = ConfigProject.objects.filter(token=DISABLED_TOKEN).values_list('value', flat=True).first()
    if str(disabled or '').strip().lower() == 'true':
        return
    if not ProductOrigin.objects.exists():
        return
    ProductOrigin.objects.get_or_create(token=BAIL_ORIGIN_TOKEN, defaults={'name': 'Fiança'})

    if InvoiceSerieRule.objects.exists():
        return
    ordinary_token = ConfigProject.objects.filter(
        token='token_ordinary_invoice_serie'
    ).values_list('value', flat=True).first()
    serie = InvoiceSerie.objects.filter(token=ordinary_token).first() if ordinary_token else None
    if serie is None:
        return
    for position, (name, kind) in enumerate(DEFAULT_RULES, start=1):
        InvoiceSerieRule.objects.create(name=name, business_kind=kind, serie=serie, position=position)


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0359_invoiceserierule'),
        ('pricing', '0154_move_origin_serie_to_rules'),
        ('coredata', '0168_merge_20261211_1400'),
    ]

    operations = [
        migrations.RunPython(create_defaults, migrations.RunPython.noop),
    ]
