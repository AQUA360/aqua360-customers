from django.db import migrations
from django.db.models.functions import Lower

# (token de la config, valor per defecte antic, token del motiu de les dades de fàbrica)
CONFIG_FIXES = [
    ("order_reason_contract_activation", "contract_activation", "contracting"),
    ("order_reason_new_connection_request", "new_connection_request", "contracting"),
    ("order_reason_customer_supply_cut", "customer_supply_cut_request", "general"),
]

NEW_CONNECTION_CONFIG_TOKEN = "order_reason_new_connection_request"
NEW_CONNECTION_TYPE_TOKENS = ("land_inspection", "install_connection")
FACTORY_CONTRACTING_TYPE_TOKENS = {"install_meter"}


def _switch_defaults(ConfigProject, OrderReason, configs):
    """Pas A: canvia els valors per defecte antics pels motius de fàbrica."""
    configured_values = {config.value for config in configs.values() if config.value}
    # Si algun valor ja és un motiu existent, la instal·lació s'ha personalitzat
    # a mà i no es canvia cap valor.
    if configured_values and OrderReason.objects.filter(
        token__in=configured_values
    ).exists():
        return

    for config_token, old_default, new_token in CONFIG_FIXES:
        config = configs.get(config_token)
        if config is None or config.value != old_default:
            continue
        if not OrderReason.objects.filter(token=new_token).exists():
            continue
        config.value = new_token
        config.save(update_fields=["value"])


def _link_new_connection_types(configs, OrderReason, OrderType):
    """Pas B: enllaça els tipus d'escomesa al motiu «contracting» de fàbrica."""
    config = configs.get(NEW_CONNECTION_CONFIG_TOKEN)
    if config is None or config.value != "contracting":
        return
    reason = OrderReason.objects.filter(token="contracting").first()
    if reason is None:
        return

    # Només si els tipus enllaçats són exactament els de fàbrica; si no, la
    # instal·lació els ha personalitzat i no es toquen.
    linked_tokens = {
        (token or "").lower() for token in reason.type.values_list("token", flat=True)
    }
    if linked_tokens != FACTORY_CONTRACTING_TYPE_TOKENS:
        return

    # Alguns entorns tenen els tokens dels tipus amb una altra capitalització.
    order_types = OrderType.objects.annotate(token_lower=Lower("token")).filter(
        token_lower__in=NEW_CONNECTION_TYPE_TOKENS
    )
    reason.type.add(*order_types)


def fix_order_reason_config_defaults(apps, schema_editor):
    ConfigProject = apps.get_model("coredata", "ConfigProject")
    OrderReason = apps.get_model("order", "OrderReason")
    OrderType = apps.get_model("order", "OrderType")

    def load_configs():
        return {
            config.token: config
            for config in ConfigProject.objects.filter(
                token__in=[token for token, _, _ in CONFIG_FIXES]
            )
        }

    _switch_defaults(ConfigProject, OrderReason, load_configs())
    # El pas B s'avalua sempre, també quan el 0139 ja ha escrit «contracting».
    _link_new_connection_types(load_configs(), OrderReason, OrderType)


class Migration(migrations.Migration):

    dependencies = [
        ("coredata", "0162_claim_attached_documents_config"),
        ("order", "0039_operator_is_supervisor"),
    ]

    operations = [
        migrations.RunPython(
            fix_order_reason_config_defaults,
            migrations.RunPython.noop,
        ),
    ]
