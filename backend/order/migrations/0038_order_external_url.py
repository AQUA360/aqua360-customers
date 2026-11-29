from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("order", "0037_default_order_reasons_cleanup"),
    ]

    operations = [
        migrations.AddField(
            model_name="order",
            name="external_url",
            field=models.URLField(blank=True, max_length=2048, null=True),
        ),
    ]
