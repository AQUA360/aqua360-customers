import importlib
from datetime import date
from decimal import Decimal

from django.test import TestCase

from billing.models import JoinedPayment, JoinedPaymentStatus, Payment, PaymentStatus
from coredata.models import ConfigProject
from logger.models import LogJoinedPaymentStatusChange

script = importlib.import_module("billing.opscripts.0013_fix_joined_payments_paid_by_other_way")


class FixJoinedPaymentsOpscriptTests(TestCase):
    def setUp(self):
        for config_token, token, name in (
            ("joined_payment_status_paid_token", "JP-PAID", "Pagat"),
            ("joined_payment_status_pending_token", "JP-PENDING", "Pendent"),
            ("joined_payment_status_cancelled_token", "JP-CANCELLED", "Anul·lat"),
        ):
            ConfigProject.objects.update_or_create(token=config_token, defaults={"value": token})
            JoinedPaymentStatus.objects.get_or_create(token=token, defaults={"name": name})
        ConfigProject.objects.update_or_create(token="payment_status_paid_token", defaults={"value": "P-PAID"})
        self.paid = PaymentStatus.objects.get_or_create(token="P-PAID", defaults={"name": "Pagat"})[0]
        self.pending = PaymentStatus.objects.get_or_create(token="P-PENDING", defaults={"name": "Pendent"})[0]

    def _payment(self, status, payment_date=None, is_active=True):
        return Payment.objects.create(
            amount=Decimal("10.00"), status=status, payment_date=payment_date, is_active=is_active
        )

    def _joined(self, *payments, status="JP-PENDING", is_active=True):
        joined = JoinedPayment.objects.create(
            token=f"J-{JoinedPayment.objects.count()}",
            status=JoinedPaymentStatus.objects.get(token=status),
            is_active=is_active,
        )
        joined.payments.add(*payments)
        return joined

    def test_all_paid_joined_payment_is_paid_with_latest_payment_date(self):
        joined = self._joined(
            self._payment(self.paid, date(2026, 11, 3)),
            self._payment(self.paid, date(2026, 11, 20)),
        )

        script.run()

        joined.refresh_from_db()
        self.assertEqual(joined.status.token, "JP-PAID")
        self.assertEqual(joined.payment_date, date(2026, 11, 20))
        log = LogJoinedPaymentStatusChange.objects.get(object=joined)
        self.assertEqual(log.previous_status.token, "JP-PENDING")
        self.assertEqual(log.current_status.token, "JP-PAID")

    def test_partially_paid_joined_payment_is_cancelled(self):
        joined = self._joined(self._payment(self.paid, date(2026, 11, 3)), self._payment(self.pending))

        script.run()

        joined.refresh_from_db()
        self.assertEqual(joined.status.token, "JP-CANCELLED")
        log = LogJoinedPaymentStatusChange.objects.get(object=joined)
        self.assertEqual(log.current_status.token, "JP-CANCELLED")

    def test_untouched_joined_payments(self):
        nothing_paid = self._joined(self._payment(self.pending), self._payment(self.pending))
        already_paid = self._joined(self._payment(self.paid, date(2026, 11, 3)), status="JP-PAID")
        cancelled = self._joined(self._payment(self.paid, date(2026, 11, 3)), self._payment(self.pending), status="JP-CANCELLED")
        inactive = self._joined(self._payment(self.paid, date(2026, 11, 3)), self._payment(self.pending), is_active=False)

        script.run()

        for joined, token in (
            (nothing_paid, "JP-PENDING"),
            (already_paid, "JP-PAID"),
            (cancelled, "JP-CANCELLED"),
            (inactive, "JP-PENDING"),
        ):
            joined.refresh_from_db()
            self.assertEqual(joined.status.token, token)
        self.assertFalse(LogJoinedPaymentStatusChange.objects.exists())

    def test_inactive_unpaid_payment_does_not_prevent_paid(self):
        joined = self._joined(
            self._payment(self.paid, date(2026, 11, 3)),
            self._payment(self.pending, is_active=False),
        )

        script.run()

        joined.refresh_from_db()
        self.assertEqual(joined.status.token, "JP-PAID")


class FixJoinedPaymentsOpscriptWithoutJoinedPaymentsTests(TestCase):
    def test_installation_without_joined_payments_or_statuses_does_nothing(self):
        # ConfigProject tokens exist (created by migrations) but the statuses are not loaded
        JoinedPaymentStatus.objects.all().delete()
        ConfigProject.objects.update_or_create(token="joined_payment_status_cancelled_token", defaults={"value": "-2"})

        script.run()

        self.assertFalse(JoinedPayment.objects.exists())

    def test_joined_payments_without_statuses_still_fail(self):
        JoinedPaymentStatus.objects.all().delete()
        JoinedPayment.objects.create(token="J-0", is_active=True)
        ConfigProject.objects.update_or_create(token="joined_payment_status_paid_token", defaults={"value": "0"})
        ConfigProject.objects.update_or_create(token="joined_payment_status_cancelled_token", defaults={"value": "-2"})
        ConfigProject.objects.update_or_create(token="payment_status_paid_token", defaults={"value": "P-PAID"})

        with self.assertRaises(RuntimeError):
            script.run()
