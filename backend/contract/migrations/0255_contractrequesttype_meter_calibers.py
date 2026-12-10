from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('contract', '0254_contractrequesttype_package_matching'),
        ('service', '0147_supplycutcause_charges_reconnection'),
    ]

    operations = [
        migrations.AddField(
            model_name='contractrequesttype',
            name='meter_calibers',
            field=models.ManyToManyField(blank=True, related_name='contract_request_types', to='service.metercaliber'),
        ),
    ]
