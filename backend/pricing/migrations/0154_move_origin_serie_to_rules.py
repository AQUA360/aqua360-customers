from django.db import migrations


def origin_series_to_rules(apps, schema_editor):
    """Cada vincle origen-sèrie (fase anterior) passa a ser una regla de sèrie.
    No toca cap comptador (InvoiceSequence) ni cap factura."""
    ProductOrigin = apps.get_model('pricing', 'ProductOrigin')
    InvoiceSerieRule = apps.get_model('billing', 'InvoiceSerieRule')
    origins = ProductOrigin.objects.exclude(invoice_serie__isnull=True).order_by('id')
    for position, origin in enumerate(origins, start=1):
        InvoiceSerieRule.objects.get_or_create(
            origin=origin, serie_id=origin.invoice_serie_id,
            invoice_type=None, business_kind=None, product=None,
            defaults={'position': position, 'name': origin.name},
        )


class Migration(migrations.Migration):

    dependencies = [
        ('pricing', '0153_disable_serie_by_origin_custom_numbering'),
        ('billing', '0359_invoiceserierule'),
    ]

    operations = [
        migrations.RunPython(origin_series_to_rules, migrations.RunPython.noop),
        migrations.RemoveField(model_name='productorigin', name='invoice_serie'),
    ]
