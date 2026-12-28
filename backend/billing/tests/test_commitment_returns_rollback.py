"""Retorns i reversió de remeses sobre compromisos de pagament: el compromís ha de quedar coherent i les
factures liquidades tornen a quedar pendents."""
import uuid
from datetime import date
from decimal import Decimal
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from billing.models import (
    CommitmentDeposit, CommitmentDepositStatus, Invoice, JoinedPayment, JoinedPaymentStatus, Payment, PaymentCommitment,
    PaymentCommitmentAllocation, PaymentRemittance, PaymentRemittanceStatus,
)
from billing.tests.test_commitment_auto_close import Fixtures


class CommitmentReturnAndRollbackTests(Fixtures, TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.create_base_data()
        for token, name in (('0', 'Pendent'), ('1', 'Enviada')):
            PaymentRemittanceStatus.objects.get_or_create(token=token, defaults={'name': name})

    def setUp(self):
        self.create_deposit()
        # Com en un alta real: el compromís comença en l'estat per defecte
        CommitmentDepositStatus.objects.update(is_default=False)
        CommitmentDepositStatus.objects.filter(pk=self.deposit.status_id).update(is_default=True)

    def deposit_now(self):
        return CommitmentDeposit.objects.get(pk=self.deposit.pk)

    def collect_all(self):
        for index in range(3):
            with self.captureOnCommitCallbacks(execute=True):
                self.collect(index, 'CARD', day=11 + index)

    def manual_return(self, index):
        return self.client.post(
            f'/billing/payment-commitment/return/?payment_id={self.quotas[index].id}')

    def joined(self, *indexes):
        joined = JoinedPayment.objects.create(
            token='JP1', status=JoinedPaymentStatus.objects.get(token='JP_paid'))
        joined.payments.set([self.quotas[i] for i in indexes])
        return joined

    def state(self):
        deposit = self.deposit_now()
        return (
            deposit.status_id, deposit.remaining, deposit.remaining_to_share,
            list(PaymentCommitment.objects.filter(commitment_deposit=deposit).order_by('id').values_list(
                'id', 'status_id', 'currently_paid')),
            PaymentCommitmentAllocation.objects.filter(payment__commitment_deposit=deposit).count(),
        )

    def send_remittance(self, *indexes):
        remittance = PaymentRemittance.objects.create(
            token=str(uuid.uuid4())[:8], sent_at=timezone.now(),
            status=PaymentRemittanceStatus.objects.get(token='1'))
        remittance.payments.set([self.quotas[i] for i in indexes])
        for index in indexes:
            with self.captureOnCommitCallbacks(execute=True):
                self.collect(index, 'DIRECT_DEBIT', day=11 + index)
        return remittance

    def rollback(self, remittance):
        with mock.patch('builtins.input', return_value='s'):
            call_command('rollback_sepa_remittance', remittance.token, stdout=mock.Mock())

    def test_returning_an_installment_reopens_the_settled_invoices(self):
        self.collect_all()
        self.assert_closed()

        response = self.manual_return(2)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.status_of(self.original), '4')
        self.assertEqual(Invoice.objects.get(id=self.invoice.id).status.token, 'IS_commitment')
        deposit = self.deposit_now()
        self.assertEqual((deposit.remaining, deposit.remaining_to_share), (Decimal('100'), Decimal('200')))

    def test_paying_the_returned_installment_again_settles_once(self):
        self.collect_all()
        self.manual_return(2)

        with self.captureOnCommitCallbacks(execute=True):
            self.collect(2, 'CASH', day=20)

        self.assert_closed()
        deposit = self.deposit_now()
        self.assertEqual((deposit.remaining, deposit.remaining_to_share), (Decimal('0'), Decimal('0')))

    def test_an_original_collected_on_its_own_is_not_reopened(self):
        self.collect(0)
        other = self.add_original('OWN', '1', amount='50.00')
        other.status = self.payment_status['0']
        other.payment_date = date(2026, 11, 12)
        other.save()

        self.manual_return(0)

        self.assertEqual(self.status_of(other), '0')

    def test_joined_return_reopens_the_commitment(self):
        before = self.state()
        self.collect(0)
        joined = self.joined(0)

        response = self.client.put(
            f'/billing/joined-payment/{joined.id}/return-payment/', {'observation': 'x'}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        deposit = self.deposit_now()
        self.assertEqual((deposit.remaining, deposit.remaining_to_share), (before[1], before[2]))
        self.assertEqual(PaymentCommitment.objects.get(id=before[3][0][0]).currently_paid, Decimal('0'))

    def test_rollback_restores_the_commitment(self):
        before = self.state()
        remittance = self.send_remittance(0)

        self.rollback(remittance)

        self.assertEqual(self.status_of(self.quotas[0]), '1')
        self.assertEqual(self.state(), before)

    def test_rollback_of_the_last_installment_reopens_the_invoices(self):
        self.collect(0)
        self.collect(1)
        before = self.state()
        remittance = self.send_remittance(2)

        self.rollback(remittance)

        self.assertEqual(self.state(), before)
        self.assertEqual(self.status_of(self.original), '4')

    def test_rollback_with_a_returned_receipt_changes_nothing(self):
        remittance = self.send_remittance(0, 1)
        self.assertEqual(self.manual_return(1).status_code, 200)
        before = self.state()

        with self.assertRaises(CommandError):
            self.rollback(remittance)

        self.assertEqual(self.state(), before)
        self.assertEqual(self.status_of(self.quotas[0]), '0')
