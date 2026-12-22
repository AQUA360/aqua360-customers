"""
Comprovació dels ConfigProject que indiquen quin estat és cada cosa (pagaments,
compromisos, dipòsits i pagaments agrupats). Només llegeix.

El codi fa `ConfigProject.objects.get(token=<clau>).value` i després
`<Model>.objects.get(token=<value>)`: qualsevol clau o estat absent o repetit
el fa fallar.
"""
from collections import Counter, defaultdict

from billing.models import (
    CommitmentDepositStatus,
    JoinedPaymentStatus,
    PaymentCommitmentStatus,
    PaymentStatus,
)
from coredata.models import ConfigProject

# prefix -> (model, noms): la clau és `<prefix>_<nom>_token`
STATUS_CONFIG = {
    "payment_status": (
        PaymentStatus,
        (
            "paid", "pending", "returned", "expired", "cancelled", "piggy",
            "payoff", "commitment", "endowment", "irrecoverable", "sent", "dropped",
        ),
    ),
    "payment_commitment_status": (
        PaymentCommitmentStatus,
        ("pending", "paid", "partially_paid", "cancelled", "confirmed"),
    ),
    "commitment_deposit_status": (
        CommitmentDepositStatus,
        ("pending", "paid", "partially_paid", "cancelled"),
    ),
    "joined_payment_status": (
        JoinedPaymentStatus,
        ("paid", "pending", "expired", "cancelled"),
    ),
}


def status_config_keys(prefix):
    return [f"{prefix}_{name}_token" for name in STATUS_CONFIG[prefix][1]]


def check_status_config():
    """Retorna la llista de problemes (buida si la configuració és correcta)."""
    all_keys = [key for prefix in STATUS_CONFIG for key in status_config_keys(prefix)]
    values_by_key = defaultdict(list)
    rows = ConfigProject.objects.filter(token__in=all_keys).order_by("id")
    for key, value in rows.values_list("token", "value"):
        values_by_key[key].append(value)

    issues = []
    for prefix, (model, _names) in STATUS_CONFIG.items():
        model_name = model.__name__
        status_count = Counter(model.objects.values_list("token", flat=True))
        for key in status_config_keys(prefix):
            values = values_by_key.get(key)
            if not values:
                issues.append(f"Falta el ConfigProject '{key}'")
                continue
            if len(values) > 1:
                issues.append(f"ConfigProject '{key}' repetit ({len(values)} files)")

            # Es revisen tots els valors: amb la clau repetida no se sap quin s'usarà
            for value in dict.fromkeys(values):
                if not (value or "").strip():
                    issues.append(f"ConfigProject '{key}' té el valor buit")
                elif not status_count[value]:
                    issues.append(
                        f"ConfigProject '{key}': no existeix cap {model_name} amb token '{value}'"
                    )
                elif status_count[value] > 1:
                    issues.append(
                        f"ConfigProject '{key}': hi ha {status_count[value]} "
                        f"{model_name} amb token '{value}'"
                    )

    return issues
