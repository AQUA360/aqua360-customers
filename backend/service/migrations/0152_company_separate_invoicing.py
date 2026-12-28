from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('service', '0151_companybank_accounting_journal'),
    ]

    operations = [
        migrations.AddField(
            model_name='company',
            name='separate_invoicing',
            field=models.BooleanField(default=False),
        ),
    ]
