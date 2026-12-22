import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0363_commitmentdeposit_person'),
        ('coredata', '0172_invoice_serie_by_origin_disabled_default'),
    ]

    operations = [
        migrations.AddField(
            model_name='personpiggybankmovement',
            name='commitment_deposit',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='person_piggy_bank_movements', to='billing.commitmentdeposit'),
        ),
    ]
