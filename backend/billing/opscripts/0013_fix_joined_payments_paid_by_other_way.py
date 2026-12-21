"""Fix joined payments whose payments were paid outside the joined payment (ticket 3582).

Before the 3582 fix, paying the receipts of a joined payment by another way (virtual
office, TPV, manual payment of each receipt) left the joined payment untouched. Open
(not paid, not cancelled, active) joined payments are fixed as follows:

- All of its active payments are paid: the joined payment is marked as paid, with the
  date of the latest payment, and a status log is registered.
- Only some of its active payments are paid: the joined payment is cancelled (it can no
  longer be collected as a whole), and a status log is registered.
"""
from django.core.management.color import color_style

from billing.models import JoinedPayment, JoinedPaymentStatus
from billing.utils.joined_payment_service import (
    close_joined_payment_if_all_paid,
    register_joined_payment_log,
)
from coredata.models import ConfigProject

style = color_style()

OBSERVATION_PAID = "Tots els rebuts s'havien pagat per una altra via (script de correcció)"
OBSERVATION_CANCELLED = "Pagament agrupat anul·lat: alguns rebuts s'havien pagat per una altra via (script de correcció)"


def _config_value(token):
    return ConfigProject.objects.filter(token=token).values_list("value", flat=True).first()


def run():
    # Installations that do not use joined payments (no rows, and usually without the
    # JoinedPaymentStatus catalog loaded) have nothing to fix: this script must never
    # stop the startup there.
    if not JoinedPayment.objects.filter(is_active=True).exists():
        print(style.SUCCESS("No active joined payments: nothing to fix."))
        return

    paid_token = _config_value("joined_payment_status_paid_token")
    cancelled_token = _config_value("joined_payment_status_cancelled_token")
    payment_paid_token = _config_value("payment_status_paid_token")
    if not paid_token or not cancelled_token or not payment_paid_token:
        raise RuntimeError("Missing joined payment / payment status tokens in ConfigProject")

    cancelled_status = JoinedPaymentStatus.objects.filter(token=cancelled_token).first()
    if not cancelled_status:
        raise RuntimeError(f"JoinedPaymentStatus '{cancelled_token}' does not exist")
    if not JoinedPaymentStatus.objects.filter(token=paid_token).exists():
        # Without it close_joined_payment_if_all_paid does nothing and we would cancel by mistake
        raise RuntimeError(f"JoinedPaymentStatus '{paid_token}' does not exist")

    candidates = (
        JoinedPayment.objects.filter(is_active=True, payments__is_active=True, payments__status__token=payment_paid_token)
        .exclude(status__token__in=[paid_token, cancelled_token])
        .values_list("id", flat=True)
        .distinct()
    )

    paid = 0
    cancelled = 0
    for joined_payment_id in sorted(set(candidates)):
        # close_joined_payment_if_all_paid locks the row and does nothing unless every
        # active payment is paid; otherwise some are paid and some are not -> cancel.
        joined_payment = JoinedPayment.objects.get(pk=joined_payment_id)
        if close_joined_payment_if_all_paid(joined_payment, None, OBSERVATION_PAID):
            paid += 1
            continue

        joined_payment = JoinedPayment.objects.select_for_update(of=("self",)).select_related("status").get(pk=joined_payment_id)
        if joined_payment.status and joined_payment.status.token in (paid_token, cancelled_token):
            continue
        previous_status = joined_payment.status
        joined_payment.status = cancelled_status
        joined_payment.save(update_fields=["status", "updated_at"])
        register_joined_payment_log(joined_payment, previous_status, cancelled_status, OBSERVATION_CANCELLED, None)
        cancelled += 1

    print(style.SUCCESS(
        f"Joined payments marked as paid: {paid}; cancelled (partially paid): {cancelled}"
    ))
