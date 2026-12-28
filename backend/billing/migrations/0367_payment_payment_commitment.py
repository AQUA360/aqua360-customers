from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0366_invoice_late_payment'),
    ]

    operations = [
        migrations.AddField(
            model_name='payment',
            name='payment_commitment',
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name='receipts', to='billing.paymentcommitment'),
        ),
    ]
