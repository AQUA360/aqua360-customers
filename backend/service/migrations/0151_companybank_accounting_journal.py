from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('service', '0150_exploitation_nucli_label'),
    ]

    operations = [
        migrations.AddField(
            model_name='companybank',
            name='accounting_journal',
            field=models.CharField(blank=True, max_length=255, null=True),
        ),
    ]
