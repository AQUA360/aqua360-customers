from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('logger', '0057_logclaimrequestcontractchange_included_contract'),
    ]

    operations = [
        migrations.AlterField(
            model_name='loginvoicedatachange',
            name='auto_reason',
            field=models.CharField(blank=True, choices=[('invalid_account_return', 'Retorn SEPA per compte invàlid'), ('remittance_blocked_unpaid', 'No es domicilia: factures pendents de cobrar'), ('accumulated_returns', 'Retorns SEPA acumulats')], max_length=50, null=True),
        ),
    ]
