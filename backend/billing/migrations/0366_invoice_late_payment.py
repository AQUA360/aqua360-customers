from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0364_sepa_accumulated_returns_config'),
    ]

    operations = [
        migrations.AddField(
            model_name='invoice',
            name='late_payment_percent',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=5, null=True),
        ),
        migrations.AddField(
            model_name='invoice',
            name='late_payment_amount',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True),
        ),
        migrations.AddField(
            model_name='invoice',
            name='late_payment_due_date',
            field=models.DateField(blank=True, null=True),
        ),
    ]
