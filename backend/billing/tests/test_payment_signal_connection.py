from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from billing.models import Payment
from billing.signals import update_payment
from coredata.utils.muted_receivers import is_receiver_muted, muted_receivers


class PaymentSignalConnectionTests(SimpleTestCase):
    def assert_status_signal_connected(self):
        self.assertFalse(is_receiver_muted('payment_status_changed'))

    def test_early_guards_keep_status_signal_connected(self):
        for instance, kwargs in (
            (SimpleNamespace(id=1), {'created': True}),
            (SimpleNamespace(id=None), {'created': False}),
            (SimpleNamespace(id=1, _skip_signal=True), {'created': False}),
            (SimpleNamespace(id=1), {'created': False, 'raw': True}),
        ):
            with self.subTest(kwargs=kwargs, instance=instance):
                update_payment(Payment, instance, **kwargs)
                self.assert_status_signal_connected()

    def test_configuration_error_reconnects_status_signal(self):
        with patch('billing.signals.ConfigProject.objects.get', side_effect=RuntimeError('config error')):
            with self.assertRaisesRegex(RuntimeError, 'config error'):
                update_payment(Payment, SimpleNamespace(id=1), created=False)
        self.assert_status_signal_connected()

    def test_payment_without_invoice_reconnects_status_signal(self):
        status_map = {key: key for key in (
            'payment_status_paid_token', 'payment_status_expired_token',
            'payment_status_endowment_token', 'payment_status_irrecoverable_token',
            'payment_status_returned_token', 'payment_status_cancelled_token',
            'payment_status_commitment_token', 'payment_status_piggy_token',
        )}
        payment = SimpleNamespace(
            id=1, status=status_map['payment_status_expired_token'], invoice=None, commitment_deposit=None,
        )
        with patch('billing.signals.ConfigProject.objects.get'), patch(
            'billing.signals.get_status_map', return_value=status_map,
        ):
            update_payment(Payment, payment, created=False)
        self.assert_status_signal_connected()

    def test_skipped_nested_update_does_not_reconnect_status_signal(self):
        with muted_receivers('payment_status_changed'):
            update_payment(Payment, SimpleNamespace(id=1, _skip_signal=True), created=False)
            self.assertTrue(is_receiver_muted('payment_status_changed'))
