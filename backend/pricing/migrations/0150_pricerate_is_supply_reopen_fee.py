from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('pricing', '0149_accountingpricing_declared_as_on_counterpart'),
    ]

    operations = [
        migrations.AddField(
            model_name='pricerate',
            name='is_supply_reopen_fee',
            field=models.BooleanField(default=False),
        ),
    ]
