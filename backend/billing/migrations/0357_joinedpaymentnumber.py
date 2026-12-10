from django.db import migrations, models


def init_counters(apps, schema_editor):
    """Inicialitza el comptador de cada prefix amb el número més alt ja assignat."""
    JoinedPayment = apps.get_model('billing', 'JoinedPayment')
    JoinedPaymentNumber = apps.get_model('billing', 'JoinedPaymentNumber')
    prefixes = {}
    for token in JoinedPayment.objects.exclude(token__isnull=True).values_list('token', flat=True):
        if len(token) == 11 and token.isdigit():
            prefix, number = token[:2], int(token[2:])
            prefixes[prefix] = max(prefixes.get(prefix, 0), number)
    for prefix, number in prefixes.items():
        JoinedPaymentNumber.objects.update_or_create(prefix=prefix, defaults={'last_number': number})


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0356_reading_original_date'),
    ]

    operations = [
        migrations.CreateModel(
            name='JoinedPaymentNumber',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('prefix', models.CharField(max_length=255, unique=True)),
                ('last_number', models.BigIntegerField(default=0)),
                ('updated_at', models.DateTimeField(auto_now=True, null=True)),
            ],
        ),
        migrations.RunPython(init_counters, migrations.RunPython.noop),
    ]
