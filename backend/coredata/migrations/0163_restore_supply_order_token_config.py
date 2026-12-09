from django.db import migrations


CONFIGS = (
    (
        "order_type_restore_supply_token",
        "Token del tipus d'ordre de reposició de subministrament",
        "restore_supply",
    ),
    (
        "order_reason_non_payment_token",
        "Token del motiu d'ordre impagament",
        "non_payment",
    ),
)


def add_restore_supply_configs(apps, schema_editor):
    ConfigProject = apps.get_model("coredata", "ConfigProject")
    for token, name, value in CONFIGS:
        if not ConfigProject.objects.filter(token=token).exists():
            ConfigProject.objects.create(token=token, name=name, value=value)


def remove_restore_supply_configs(apps, schema_editor):
    ConfigProject = apps.get_model("coredata", "ConfigProject")
    ConfigProject.objects.filter(token__in=[token for token, _, _ in CONFIGS]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("coredata", "0162_claim_attached_documents_config"),
    ]

    operations = [
        migrations.RunPython(
            add_restore_supply_configs,
            remove_restore_supply_configs,
        ),
    ]
