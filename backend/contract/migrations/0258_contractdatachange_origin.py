from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('contract', '0257_contractrequest_full_period_reading'),
    ]

    operations = [
        migrations.AddField(
            model_name='contractdatachange',
            name='origin',
            field=models.CharField(blank=True, choices=[('accumulated_returns', 'Retorns SEPA acumulats')], max_length=50, null=True),
        ),
    ]
