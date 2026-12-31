"""Cobrament d'una remesa rebut a rebut (el que falla no atura els altres i s'avisa) i cobrament d'un rebut d'un
compromís anul·lat (es registra, no es reparteix a les quotes i s'avisa)."""
from datetime import date
from decimal import Decimal
from unittest import mock

from django.db.models.signals import post_save
from django.test import TestCase, override_settings

from billing.models import (
    CommitmentDeposit, CommitmentDepositStatus, Invoice, InvoiceStatus, Payment, PaymentCommitment, PaymentMovement,
    PaymentRemittance,
)
from billing.tasks import send_payment_remittances
from billing.tests import test_commitment_auto_close as auto_close
from billing.utils import commitment_deposit_service
from billing.utils.payment_service import reconnect_payment_signals
from contract.models import PaymentType
from notification.models import Notification

PAID, PENDING, PIGGY = '0', '1', '5'
NOT_PROCESSED = 'Receipts of a remittance not processed'
CANCELLED_COLLECTED = 'Collection on a cancelled payment commitment'


@override_settings(LANGUAGE_CODE='en')
class Base(auto_close.Fixtures, TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.create_base_data()

    def setUp(self):
        reconnect_payment_signals()
        self.addCleanup(reconnect_payment_signals)
        self.create_deposit()

    def send(self, *payments, token='REM-1'):
        remittance = PaymentRemittance.objects.create(token=token, sent_at=date(2026, 11, 20))
        remittance.payments.set(payments)
        with self.captureOnCommitCallbacks(execute=True):
            send_payment_remittances([remittance.id], '2026-11-20')
        return remittance

    def reload(self, payment):
        return Payment.objects.get(pk=payment.pk)

    def remaining(self):
        return CommitmentDeposit.objects.get(pk=self.deposit.pk).remaining

    def collections(self):
        return PaymentCommitment.objects.filter(commitment_deposit=self.deposit, is_guide=False)

    def quota_amounts(self):
        return list(PaymentCommitment.objects.filter(commitment_deposit=self.deposit, is_guide=True)
                    .order_by('due_date').values_list('currently_paid', flat=True))

    def invoice_receipt(self, token):
        invoice = Invoice.objects.bulk_create([Invoice(
            token=f'INV-{token}', status=InvoiceStatus.objects.get(token='IS_confirmed'),
            total_final=Decimal('50.00'), payment_type_token_final='CARD', payment_type_final='Targeta')])[0]
        return Payment.objects.create(
            token=token, invoice=invoice, amount=Decimal('50.00'), status=self.payment_status[PENDING],
            payment_type='Targeta', payment_type_token='CARD')

    def failing_collection(self, failing):
        """El cobrament del compromís peta només per al rebut indicat, després d'haver desat el rebut."""
        real = commitment_deposit_service.wallet_payment_deposit_update

        def collect(payment, user):
            if payment.pk == failing.pk:
                raise RuntimeError('internal detail')
            return real(payment, user)

        return mock.patch.object(commitment_deposit_service, 'wallet_payment_deposit_update', collect)


class RemittanceReceiptIsolationTests(Base):

    def test_a_failed_quota_receipt_does_not_stop_the_others(self):
        first, failing, last = self.quotas
        invoice_receipt = self.invoice_receipt('OTHER1')

        with self.failing_collection(failing):
            remittance = self.send(first, failing, last, invoice_receipt)

        self.assertEqual(self.status_of(first), PAID)
        self.assertEqual(self.status_of(last), PAID)
        self.assertEqual(self.status_of(invoice_receipt), PAID)
        stored = self.reload(failing)
        self.assertEqual((stored.status.token, stored.payment_type_token, stored.paid_at), (PENDING, 'CARD', None))
        self.assertFalse(PaymentMovement.objects.filter(payment=failing).exists())
        self.assertEqual(self.collections().count(), 2)
        self.assertEqual(self.remaining(), Decimal('100.00'))
        # El que s'ha enviat al banc no canvia
        self.assertEqual(remittance.payments.count(), 4)
        notification = Notification.objects.get(name=NOT_PROCESSED)
        self.assertEqual((notification.module, notification.entity, notification.object_id), ('billing', 'sepa', None))
        self.assertIn('REM-1', notification.description)
        self.assertIn(failing.token, notification.description)
        self.assertNotIn(first.token, notification.description)
        self.assertNotIn('internal detail', notification.description)

    def test_a_failed_invoice_receipt_is_rolled_back_whole_and_the_next_one_is_processed(self):
        failing, other = self.invoice_receipt('OTHER1'), self.invoice_receipt('OTHER2')

        def fail(sender, instance, **kwargs):  # després del rebut i del canvi de mètode de la factura
            if instance.pk == failing.pk:
                raise RuntimeError('boom')

        post_save.connect(fail, sender=Payment)
        self.addCleanup(post_save.disconnect, fail, sender=Payment)
        self.send(failing, other)

        self.assertEqual(self.status_of(failing), PENDING)
        self.assertEqual(self.reload(failing).payment_type_token, 'CARD')
        invoice = Invoice.objects.get(pk=failing.invoice_id)
        self.assertEqual((invoice.payment_type_token_final, invoice.status.token), ('CARD', 'IS_confirmed'))
        self.assertEqual(self.status_of(other), PAID)
        invoice = Invoice.objects.get(pk=other.invoice_id)
        self.assertEqual((invoice.payment_type_token_final, invoice.status.token), ('DIRECT_DEBIT', 'IS_paid'))
        self.assertIn('OTHER1', Notification.objects.get(name=NOT_PROCESSED).description)

    def test_a_failed_receipt_can_be_collected_by_hand(self):
        failing = self.quotas[0]
        with self.failing_collection(failing):
            self.send(failing)

        response = self.client.post('/billing/payment/manual-payment/', {
            'id': failing.id, 'payment_date': '2026-11-21',
            'payment_method': PaymentType.objects.get(token='CASH').id,
        }, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.status_of(failing), PAID)
        self.assertEqual(self.remaining(), Decimal('200.00'))

    def test_the_reason_of_a_validation_error_is_shown(self):
        CommitmentDepositStatus.objects.filter(token='CD_PARTIAL').delete()

        self.send(self.quotas[0])

        self.assertEqual(self.status_of(self.quotas[0]), PENDING)
        self.assertIn('A required status is not configured',
                      Notification.objects.get(name=NOT_PROCESSED).description)

    def test_a_remittance_without_errors_raises_no_warning(self):
        self.send(*self.quotas)

        self.assertEqual([self.status_of(quota) for quota in self.quotas], [PAID] * 3)
        self.assertFalse(Notification.objects.filter(name=NOT_PROCESSED).exists())


class CancelledCommitmentCollectionTests(Base):

    def cancel_with_receipt_in_remittance(self):
        """Un rebut generat (en remesa) es conserva quan s'anul·la el compromís."""
        Payment.objects.filter(pk=self.quotas[0].pk).update(status=self.payment_status['2'])
        deposit = CommitmentDeposit.objects.get(pk=self.deposit.pk)
        deposit.status = self.deposit_status['CD_CANCELLED']
        deposit.save()
        self.assertEqual(self.status_of(self.quotas[0]), '2')

    def warnings(self):
        return Notification.objects.filter(name=CANCELLED_COLLECTED)

    def assert_positive_movement(self, payment):
        self.assertEqual(
            list(PaymentMovement.objects.filter(payment=payment).values_list('is_positive', flat=True)), [True])

    def test_a_receipt_cancelled_with_the_commitment_is_collected_as_a_positive_movement(self):
        deposit = CommitmentDeposit.objects.get(pk=self.deposit.pk)
        deposit.status = self.deposit_status['CD_CANCELLED']
        deposit.save()
        self.assertEqual(self.status_of(self.quotas[0]), '-6')
        quotas_before = self.quota_amounts()

        self.send(self.quotas[0])

        self.assertEqual(self.status_of(self.quotas[0]), PAID)
        self.assertEqual((self.quota_amounts(), self.remaining()), (quotas_before, Decimal('300.00')))
        self.assertEqual(self.warnings().count(), 1)
        self.assert_positive_movement(self.quotas[0])

    def test_the_collection_is_recorded_and_warned_but_not_shared_out(self):
        self.cancel_with_receipt_in_remittance()
        quotas_before = self.quota_amounts()

        self.send(self.quotas[0])

        self.assertEqual(self.status_of(self.quotas[0]), PAID)
        self.assertEqual(self.collections().get().currently_paid, Decimal('100.00'))
        self.assertEqual(self.quota_amounts(), quotas_before)
        self.assertEqual(self.remaining(), Decimal('300.00'))
        warning = self.warnings().get()
        self.assertEqual(
            (warning.entity, warning.object_id), ('commitment-deposits', str(self.deposit.id)))
        self.assertIn(self.quotas[0].token, warning.description)
        self.assertIn(self.deposit.token, warning.description)
        self.assert_positive_movement(self.quotas[0])

        self.reload(self.quotas[0]).save()

        self.assertEqual(self.warnings().count(), 1)

    def test_an_active_commitment_raises_no_warning(self):
        self.collect(0)

        self.assertFalse(self.warnings().exists())


class CollectedWhileSendingTests(Base):

    def test_a_receipt_collected_by_hand_while_sending_keeps_its_method_and_date(self):
        first, second, _ = self.quotas
        done = []

        def collect_second(sender, instance, **kwargs):
            # Es cobra a mà el segon mentre el worker processa el primer
            if instance.pk == first.pk and not done:
                done.append(True)
                payment = self.reload(second)
                payment.status = self.payment_status[PAID]
                payment.payment_type_token, payment.payment_type = 'CARD', 'Targeta'
                payment.payment_date = date(2026, 11, 5)
                payment.save()

        post_save.connect(collect_second, sender=Payment)
        self.addCleanup(post_save.disconnect, collect_second, sender=Payment)

        self.send(first, second)

        stored = self.reload(second)
        self.assertEqual((stored.payment_type_token, stored.payment_date), ('CARD', date(2026, 11, 5)))
        self.assertEqual(self.reload(first).payment_type_token, 'DIRECT_DEBIT')
        self.assertEqual(self.collections().count(), 2)
        notice = Notification.objects.get(name=NOT_PROCESSED)
        self.assertIn('had already been collected', notice.description)
        self.assertIn(second.token, notice.description)
        self.assertNotIn(first.token, notice.description)

    def test_a_receipt_moved_to_the_balance_while_sending_is_not_overwritten(self):
        first, second, _ = self.quotas
        done = []

        def move_second(sender, instance, **kwargs):
            if instance.pk == first.pk and not done:
                done.append(True)
                Payment.objects.filter(pk=second.pk).update(
                    status=self.payment_status[PIGGY], payment_type_token='BALANCE', payment_type='Saldo',
                    payment_date=date(2026, 11, 5))

        post_save.connect(move_second, sender=Payment)
        self.addCleanup(post_save.disconnect, move_second, sender=Payment)

        self.send(first, second)

        stored = self.reload(second)
        self.assertEqual(
            (self.status_of(second), stored.payment_type_token, stored.payment_date),
            (PIGGY, 'BALANCE', date(2026, 11, 5)))
        self.assertEqual(self.collections().count(), 1)
        notice = Notification.objects.get(name=NOT_PROCESSED)
        self.assertIn('moved to the customer balance', notice.description)
        self.assertIn(second.token, notice.description)
