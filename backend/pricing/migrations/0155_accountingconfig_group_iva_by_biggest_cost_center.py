from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('pricing', '0154_move_origin_serie_to_rules'),
    ]

    operations = [
        migrations.AddField(
            model_name='accountingconfig',
            name='group_iva_by_biggest_cost_center',
            field=models.BooleanField(default=False),
        ),
    ]
