from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('pricing', '0150_pricerate_is_supply_reopen_fee'),
    ]

    operations = [
        migrations.AddField(
            model_name='accountingpricing',
            name='use_register_date',
            field=models.BooleanField(default=False),
        ),
    ]
