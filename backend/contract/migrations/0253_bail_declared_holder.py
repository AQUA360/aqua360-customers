from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('contract', '0252_contract_use_aca_alta'),
    ]

    operations = [
        migrations.AddField(
            model_name='bail',
            name='holder_token_final',
            field=models.CharField(blank=True, max_length=255, null=True),
        ),
        migrations.AddField(
            model_name='bail',
            name='holder_name_final',
            field=models.CharField(blank=True, max_length=255, null=True),
        ),
        migrations.AddField(
            model_name='bail',
            name='holder_surname_final',
            field=models.CharField(blank=True, max_length=255, null=True),
        ),
    ]
