import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0364_sepa_accumulated_returns_config'),
        ('service', '0150_exploitation_nucli_label'),
    ]

    operations = [
        migrations.AddField(
            model_name='invoice',
            name='supply_point',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='invoices', to='service.supplypoint'),
        ),
    ]
