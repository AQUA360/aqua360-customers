"""Remove the duplicated payment movement of piggy bank "return-money" payments.

The `return-money` endpoints of PiggyBankViewSet and PersonPiggyBankViewSet called
generate_payment_movement() explicitly and then set the payment to paid, so the
payment signal generated a second movement. Every affected payment ended up with
two movements created at the same time.

For each payment linked to a (person) piggy bank movement that has more than one
active PaymentMovement, keep one and delete the rest:
  - the one to keep has NO 'BALANCE' payment type and is positive;
  - if several movements qualify, keep the most recent one.
Payments without any qualifying movement are only reported, never touched.
Movements created more than DUPLICATE_WINDOW from the kept one are not treated as
duplicates (e.g. a later bank return of the same payment) and are left alone.
"""
from datetime import timedelta

from django.core.management.color import color_style
from django.db import transaction

from billing.models import Payment, PaymentMovement
from contract.models import PiggyBankMovement
from coredata.models import PersonPiggyBankMovement

style = color_style()

DUPLICATE_WINDOW = timedelta(minutes=1)


def _is_balance(movement):
    return bool(movement.payment_type_id and movement.payment_type.token == 'BALANCE')


def run(dry_run=False):
    payment_ids = set(
        PiggyBankMovement.objects.filter(payment__isnull=False, is_positive=False)
        .values_list('payment_id', flat=True)
    ) | set(
        PersonPiggyBankMovement.objects.filter(payment__isnull=False, is_positive=False)
        .values_list('payment_id', flat=True)
    )

    payments = (
        Payment.objects.filter(id__in=payment_ids)
        .prefetch_related('movements', 'movements__payment_type')
    )

    to_delete_ids = []
    skipped = []
    payments_fixed = 0
    for payment in payments:
        active = sorted(
            (m for m in payment.movements.all() if m.is_active),
            key=lambda m: (m.timestamp, m.id),
        )
        if len(active) < 2:
            continue

        keepers = [m for m in active if m.is_positive and not _is_balance(m)]
        if not keepers:
            skipped.append(payment.id)
            continue
        keep = keepers[-1]  # most recent

        duplicates = [
            m for m in active
            if m.id != keep.id and abs(m.timestamp - keep.timestamp) <= DUPLICATE_WINDOW
        ]
        if not duplicates:
            continue

        to_delete_ids.extend(m.id for m in duplicates)
        payments_fixed += 1
        print(
            f"Payment {payment.id} ({payment.token}): keep movement {keep.id}, "
            f"delete {[m.id for m in duplicates]}"
        )

    if skipped:
        print(style.WARNING(
            f"Skipped {len(skipped)} payments with no positive non-BALANCE movement: {skipped}"
        ))

    if not to_delete_ids:
        print(style.SUCCESS("No duplicated piggy return payment movements found"))
        return

    if dry_run:
        print(style.WARNING(
            f"[dry run] Would delete {len(to_delete_ids)} movements across {payments_fixed} payments"
        ))
        return

    with transaction.atomic():
        deleted, _ = PaymentMovement.objects.filter(id__in=to_delete_ids).delete()
    print(style.SUCCESS(
        f"Deleted {deleted} duplicated movements across {payments_fixed} piggy return payments"
    ))
