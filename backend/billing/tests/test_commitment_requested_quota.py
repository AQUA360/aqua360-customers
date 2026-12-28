"""El rebut sol·licitat d'una quota hi queda enllaçat: en cobrar-lo es paga aquella quota, només es demana el que
en queda per pagar i una quota amb un rebut viu no es pot tornar a sol·licitar ni pagar per una altra via."""
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db.models import Sum
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from billing.models import (
    CommitmentDeposit, CommitmentDepositStatus, Payment, PaymentCommitment, PaymentCommitmentAllocation,
    PaymentCommitmentStatus, PaymentRemittance, PaymentRemittanceStatus,
)
from billing.serializers.payment_serializer import PaymentSaveSerializer
from billing.tasks import send_payment_remittances
# S'importa el mòdul de fixtures i no els tests: importats, el carregador els tornaria a executar aquí
from billing.tests import test_commitment_auto_close as auto_close
from billing.utils.commitment_payment_method_service import find_guide_commitment
from contract.models import Contract, PaymentType
from coredata.models import ConfigProject
from notification.models import Notification

DUES = (date(2026, 11, 27), date(2026, 12, 27), date(2027, 1, 26))
EXCESS = 'Compromís de pagament excedit'


class RequestedQuotaTests(auto_close.Fixtures, TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.create_base_data()
        PaymentType.objects.get_or_create(token='BANK_PAYMENT', defaults={'name': 'BANK_PAYMENT'})
        for token in ('0', '1'):
            PaymentRemittanceStatus.objects.get_or_create(token=token, defaults={'name': token})
        CommitmentDepositStatus.objects.filter(token='CD_PENDING').update(is_default=True)

    def setUp(self):
        self.user = get_user_model().objects.create_superuser('quota-user', 'quota@example.com', 'x')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    # ---------- preparació i accions

    def new_deposit(self, *amounts):
        total = sum(Decimal(amount) for amount in amounts)
        self.deposit = CommitmentDeposit.objects.create(
            token='CPQ', contract=Contract.objects.create(token='C-QUOTA'), status=self.deposit_status['CD_PENDING'],
            total=total, remaining=total, remaining_to_share=Decimal('0'))
        self.quotas = [PaymentCommitment.objects.create(
            token=f'CPQ-{index}', commitment_deposit=self.deposit, is_guide=True, amount=Decimal(amount),
            currently_paid=Decimal('0'), due_date=DUES[index], status=self.pc_status['PC_PENDING'])
            for index, amount in enumerate(amounts)]

    def bulk_save(self, *indexes, method='CARD'):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post('/billing/payment-commitment/bulk-save/', {
                'payment_type_id': PaymentType.objects.get(token=method).id,
                'payments': [{'id': self.quotas[i].id, 'wallet_payment_date': '2026-11-10'} for i in indexes],
            }, format='json')

    def request(self, index, method='CARD'):
        response = self.bulk_save(index, method=method)
        self.assertEqual(response.status_code, 200, response.data)
        return Payment.objects.filter(commitment_deposit=self.deposit).order_by('-id').first()

    def collect(self, receipt, day=11):
        with self.captureOnCommitCallbacks(execute=True):
            payment = Payment.objects.get(id=receipt.id)
            payment.status = self.payment_status['0']
            payment.payment_date = date(2026, 11, day)
            payment.save()

    def introduce(self, amount, linked=None):
        data = {'commitment_deposit_id': self.deposit.id, 'payment_date': '2026-11-20', 'currently_paid': amount,
                'payment_type_id': PaymentType.objects.get(token='CARD').id, 'is_guide': False}
        if linked:
            data['payment_id'] = linked.id
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post('/billing/payment-commitment/', data, format='json')

    def return_receipt(self, receipt):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f'/billing/payment-commitment/return/?payment_id={receipt.id}')
        self.assertEqual(response.status_code, 200, response.data)

    def remit(self, *receipts):
        remittance = PaymentRemittance.objects.create(
            token='REM-Q', sent_at=timezone.now(), status=PaymentRemittanceStatus.objects.get(token='1'))
        remittance.payments.set(receipts)
        with self.captureOnCommitCallbacks(execute=True):
            send_payment_remittances([remittance.id], '2026-11-20')

    def undo_remittance(self):
        with mock.patch('builtins.input', return_value='s'), self.captureOnCommitCallbacks(execute=True):
            call_command('rollback_sepa_remittance', 'REM-Q', stdout=mock.Mock())

    def drop_confirmed_status(self):
        PaymentCommitmentStatus.objects.filter(token='PC_CONFIRMED').delete()

    def set_paid(self, index, amount, status='PC_PARTIAL'):
        """Quota pagada per fora del rebut que ja en té sol·licitat (dades prèvies o editades a mà)."""
        PaymentCommitment.objects.filter(pk=self.quotas[index].pk).update(
            currently_paid=Decimal(amount), status=self.pc_status[status])

    def as_legacy(self, receipt):
        Payment.objects.filter(pk=receipt.pk).update(payment_commitment=None)

    # ---------- comprovacions

    def quota(self, index):
        return PaymentCommitment.objects.get(pk=self.quotas[index].pk)

    def assert_quota(self, index, status, paid):
        quota = self.quota(index)
        self.assertEqual((quota.status.token, quota.currently_paid), (status, Decimal(paid)), f'quota {index}')

    def assert_remaining(self, expected):
        self.assertEqual(CommitmentDeposit.objects.get(pk=self.deposit.pk).remaining, Decimal(expected))

    def assert_allocations(self, receipt, *expected):
        actual = sorted(PaymentCommitmentAllocation.objects.filter(payment=receipt).values_list(
            'payment_commitment_id', 'amount'))
        self.assertEqual(actual, sorted((self.quotas[i].id, Decimal(amount)) for i, amount in expected))

    def assert_consistent(self, unallocated='0', prepaid='0'):
        """El que ha baixat el saldo és el que han pujat les quotes (i els repartiments) més el que ha sobrat."""
        deposit = CommitmentDeposit.objects.get(pk=self.deposit.pk)
        quotas = PaymentCommitment.objects.filter(commitment_deposit=deposit, is_guide=True)
        increase = sum((q.currently_paid or 0 for q in quotas), Decimal('0')) - Decimal(prepaid)
        allocated = PaymentCommitmentAllocation.objects.filter(
            payment__commitment_deposit=deposit).aggregate(total=Sum('amount'))['total'] or Decimal('0')
        self.assertEqual(deposit.total - deposit.remaining, increase + Decimal(unallocated))
        self.assertEqual(allocated, increase)

    def excess_notifications(self):
        return Notification.objects.filter(object_id=str(self.deposit.id), name=EXCESS).count()

    def receipt_count(self):
        return Payment.objects.filter(commitment_deposit=self.deposit).count()

    def requestable(self):
        response = self.client.get(
            f'/billing/payment-commitment/?deposit={self.deposit.id}&is_guide=true&requestable=true')
        self.assertEqual(response.status_code, 200, response.data)
        detail = self.client.get(f'/billing/commitment-deposit/{self.deposit.id}/')
        self.assertEqual(detail.data['total_pending_payments'], len(response.data['results']))
        ids = [q.id for q in self.quotas]
        return [(ids.index(row['id']), row['left_to_pay']) for row in response.data['results']]

    # ---------- cobrament del rebut sol·licitat

    def test_collecting_the_second_of_two_equal_quotas_pays_that_one(self):
        self.new_deposit('100', '100')
        receipt = self.request(1)
        self.assertEqual(receipt.payment_commitment_id, self.quotas[1].id)

        self.collect(receipt)

        self.assert_quota(0, 'PC_PENDING', '0')
        self.assert_quota(1, 'PC_PAID', '100')
        self.assert_allocations(receipt, (1, '100'))
        self.assert_consistent()

    def test_remittance_pays_the_requested_quota(self):
        self.new_deposit('100', '100')
        receipt = self.request(1, method='DIRECT_DEBIT')

        self.remit(receipt)

        self.assert_quota(0, 'PC_PENDING', '0')
        self.assert_quota(1, 'PC_PAID', '100')
        self.assert_consistent()

    def test_partially_paid_quota_requests_only_what_is_left(self):
        self.new_deposit('100', '100')
        self.assertEqual(self.introduce('40').status_code, 201)

        receipt = self.request(0)

        self.assertEqual(receipt.amount, Decimal('60.00'))
        self.collect(receipt)
        self.assert_quota(0, 'PC_PAID', '100')
        self.assert_quota(1, 'PC_PENDING', '0')
        self.assert_allocations(receipt, (0, '60'))
        self.assert_consistent()

    def test_undoing_a_remittance_leaves_the_quota_confirmed_with_what_it_had(self):
        self.new_deposit('100', '100')
        self.introduce('40')
        receipt = self.request(0, method='DIRECT_DEBIT')
        self.remit(receipt)

        self.undo_remittance()

        self.assert_quota(0, 'PC_CONFIRMED', '40')
        self.assert_quota(1, 'PC_PENDING', '0')
        self.assert_remaining('160')
        self.assert_allocations(receipt)
        self.assert_consistent()

    def test_returned_receipt_collected_again_pays_the_same_quota(self):
        self.new_deposit('100', '100')
        receipt = self.request(1)
        self.collect(receipt)

        self.return_receipt(receipt)
        self.assert_quota(1, 'PC_PENDING', '0')
        self.assert_consistent()
        self.collect(receipt, day=21)

        self.assert_quota(0, 'PC_PENDING', '0')
        self.assert_quota(1, 'PC_PAID', '100')
        self.assert_consistent()

    def test_changing_the_receipt_due_date_keeps_the_quota(self):
        self.new_deposit('100', '100')
        receipt = self.request(1)
        Payment.objects.filter(pk=receipt.pk).update(due_date=DUES[0])

        self.assertEqual(find_guide_commitment(Payment.objects.get(pk=receipt.pk)).id, self.quotas[1].id)
        response = self.introduce('100', linked=receipt)

        self.assertEqual(response.status_code, 201, response.data)
        self.assert_quota(0, 'PC_PENDING', '0')
        self.assert_quota(1, 'PC_PAID', '100')
        self.assert_consistent()

    def test_payment_method_change_ignores_a_quota_moved_to_another_commitment(self):
        self.new_deposit('100')
        receipt = self.request(0)
        other = CommitmentDeposit.objects.create(
            token='ALT', status=self.deposit_status['CD_PENDING'], total=100, remaining=100, remaining_to_share=0)
        PaymentCommitment.objects.filter(pk=self.quotas[0].pk).update(commitment_deposit=other)

        self.assertIsNone(find_guide_commitment(Payment.objects.get(pk=receipt.pk)))

    # ---------- excés

    def test_excess_goes_to_a_free_quota(self):
        self.new_deposit('100', '100')
        receipt = self.request(0)
        self.set_paid(0, '40')

        self.collect(receipt)

        self.assert_quota(0, 'PC_PAID', '100')
        self.assert_quota(1, 'PC_PARTIAL', '40')
        self.assert_allocations(receipt, (0, '60'), (1, '40'))
        self.assertEqual(self.excess_notifications(), 0)
        self.assert_consistent(prepaid='40')

    def test_excess_never_touches_a_quota_with_its_own_receipt(self):
        self.new_deposit('100', '100')
        first = self.request(0)
        second = self.request(1)
        self.set_paid(0, '40')

        self.collect(first)

        self.assert_quota(1, 'PC_CONFIRMED', '0')
        self.assert_allocations(first, (0, '60'))
        self.assert_remaining('100')
        self.assertEqual(self.excess_notifications(), 1)
        self.assert_consistent(unallocated='40', prepaid='40')
        self.collect(second)
        self.assert_quota(1, 'PC_PAID', '100')

    def test_excess_with_no_other_quota_is_left_unallocated_without_error(self):
        self.new_deposit('100')
        receipt = self.request(0)
        self.set_paid(0, '40')

        self.collect(receipt)

        self.assert_quota(0, 'PC_PAID', '100')
        self.assert_remaining('0')
        self.assertEqual(self.excess_notifications(), 1)
        self.assert_consistent(unallocated='40', prepaid='40')

    def test_excess_does_not_stop_the_rest_of_the_remittance(self):
        self.new_deposit('100', '100', '100')
        first = self.request(0, method='DIRECT_DEBIT')
        second = self.request(1, method='DIRECT_DEBIT')
        third = self.request(2, method='DIRECT_DEBIT')
        self.set_paid(0, '100', 'PC_PAID')

        self.remit(first, second, third)

        self.assert_quota(1, 'PC_PAID', '100')
        self.assert_quota(2, 'PC_PAID', '100')
        self.assert_allocations(first)
        # El saldo ja no és negatiu en el primer cobrament, però l'excés s'avisa igualment
        self.assertEqual(self.excess_notifications(), 1)
        self.assert_consistent(unallocated='100', prepaid='100')

    def test_returning_a_fully_unallocated_receipt_releases_no_quota(self):
        self.new_deposit('100', '100')
        first = self.request(0)
        self.request(1)
        self.set_paid(0, '100', 'PC_PAID')
        self.collect(first)
        self.assert_allocations(first)

        self.return_receipt(first)

        self.assert_quota(0, 'PC_PAID', '100')
        self.assert_quota(1, 'PC_CONFIRMED', '0')
        self.assert_remaining('200')

    # ---------- rebuig de sol·licituds

    def assert_refused_without_changes(self, response, receipts):
        self.assertEqual(response.status_code, 400, response.data)
        self.assertTrue(response.data['detail'])
        self.assertEqual(self.receipt_count(), receipts)

    def test_double_request_is_refused_for_any_payment_method(self):
        self.new_deposit('100')
        self.request(0)

        for method in ('CARD', 'BANK_PAYMENT'):
            self.assert_refused_without_changes(self.bulk_save(0, method=method), 1)

        self.assertEqual(self.quota(0).payment_type.token, 'CARD')

    def test_same_quota_twice_in_one_batch_is_refused(self):
        self.new_deposit('100')

        self.assert_refused_without_changes(self.bulk_save(0, 0), 0)

        self.assert_quota(0, 'PC_PENDING', '0')

    def test_mixed_batch_is_refused_as_a_whole(self):
        self.new_deposit('100', '100')
        self.request(1)

        self.assert_refused_without_changes(self.bulk_save(0, 1), 1)

        self.assert_quota(0, 'PC_PENDING', '0')
        self.assertIsNone(self.quota(0).payment_type)

    def test_quota_with_nothing_left_is_refused(self):
        self.new_deposit('100')
        self.set_paid(0, '100')

        self.assert_refused_without_changes(self.bulk_save(0), 0)

    def test_updating_the_quota_requests_once_and_a_refusal_changes_nothing(self):
        self.new_deposit('100')
        self.set_paid(0, '40')
        url = f'/billing/payment-commitment/{self.quotas[0].id}/'
        card = PaymentType.objects.get(token='CARD')

        response = self.client.patch(url, {'payment_type_id': card.id}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        receipt = Payment.objects.get(commitment_deposit=self.deposit)
        self.assertEqual((receipt.amount, receipt.payment_commitment_id), (Decimal('60.00'), self.quotas[0].id))

        cash = PaymentType.objects.get(token='CASH')
        response = self.client.patch(url, {'payment_type_id': cash.id}, format='json')

        self.assert_refused_without_changes(response, 1)
        self.assertEqual(self.quota(0).payment_type_id, card.id)

    # ---------- rebuts antics (sense enllaç)

    def test_old_receipt_with_one_matching_quota_pays_it(self):
        self.new_deposit('100', '100')
        self.request(0)
        receipt = self.request(1)
        self.as_legacy(receipt)

        self.collect(receipt)

        self.assert_quota(0, 'PC_CONFIRMED', '0')
        self.assert_quota(1, 'PC_PAID', '100')
        self.assert_consistent()

    def test_old_receipt_without_matching_quota_is_shared_by_due_date(self):
        self.new_deposit('100', '100')
        receipt = self.request(1)
        self.as_legacy(receipt)
        Payment.objects.filter(pk=receipt.pk).update(due_date=date(2027, 3, 1))

        self.collect(receipt)

        self.assert_quota(0, 'PC_PAID', '100')
        self.assert_consistent()

    def test_old_receipt_counts_as_a_live_receipt(self):
        self.new_deposit('100')
        self.as_legacy(self.request(0))

        self.assert_refused_without_changes(self.bulk_save(0), 1)
        self.assertEqual(self.requestable(), [])

    # ---------- rebuts antics: de quina quota són

    def same_due_date(self):
        """Dues quotes amb el mateix venciment i import."""
        self.new_deposit('100', '100')
        PaymentCommitment.objects.filter(pk=self.quotas[1].pk).update(due_date=DUES[0])

    def request_legacy(self, index):
        receipt = self.request(index)
        self.as_legacy(receipt)
        return receipt

    def move(self, receipt, index):
        Payment.objects.filter(pk=receipt.pk).update(due_date=DUES[index])

    def check_identical_quota_next_to_an_old_receipt(self, old, old_first):
        self.same_due_date()
        other = 1 - old
        first = self.request_legacy(old)
        self.assertEqual(self.requestable(), [(other, '100.00')])

        second = self.request(other)
        self.assertEqual(self.requestable(), [])
        for receipt in ((first, second) if old_first else (second, first)):
            self.collect(receipt)

        self.assert_quota(0, 'PC_PAID', '100')
        self.assert_quota(1, 'PC_PAID', '100')
        self.assert_allocations(first, (old, '100'))
        self.assert_allocations(second, (other, '100'))
        self.assert_consistent()

    def test_identical_quota_is_requestable_old_receipt_collected_first(self):
        self.check_identical_quota_next_to_an_old_receipt(old=0, old_first=True)

    def test_identical_quota_is_requestable_old_receipt_collected_last(self):
        self.check_identical_quota_next_to_an_old_receipt(old=0, old_first=False)

    def test_identical_quota_is_requestable_when_the_old_receipt_is_of_the_second(self):
        self.check_identical_quota_next_to_an_old_receipt(old=1, old_first=True)

    def test_identical_quota_old_receipt_introduced_by_hand(self):
        self.same_due_date()
        first = self.request_legacy(0)
        second = self.request(1)

        response = self.introduce('100', linked=first)

        self.assertEqual(response.status_code, 201, response.data)
        self.assert_allocations(first, (0, '100'))
        self.collect(second)
        self.assert_allocations(second, (1, '100'))
        self.assert_consistent()

    def test_old_receipt_moved_to_the_date_of_a_pending_quota_pays_its_own(self):
        self.new_deposit('100', '100')
        receipt = self.request_legacy(0)
        self.move(receipt, 1)
        # Com a develop: introduït a mà no s'identifica la quota
        self.assertEqual(self.introduce('100', linked=receipt).status_code, 400)

        self.collect(receipt)

        self.assert_quota(0, 'PC_PAID', '100')
        self.assert_quota(1, 'PC_PENDING', '0')
        self.assert_allocations(receipt, (0, '100'))
        self.assert_consistent()

    def check_moved_next_to_a_requested_quota(self, legacy_second):
        self.new_deposit('100', '100')
        first = self.request_legacy(0)
        second = self.request(1)
        if legacy_second:
            self.as_legacy(second)
        self.move(first, 1)

        self.collect(first)

        self.assert_quota(0, 'PC_PAID', '100')
        self.assert_quota(1, 'PC_CONFIRMED', '0')
        self.collect(second)
        self.assert_quota(1, 'PC_PAID', '100')
        self.assert_allocations(first, (0, '100'))
        self.assert_allocations(second, (1, '100'))
        self.assert_consistent()

    def test_old_receipt_moved_next_to_another_old_receipt(self):
        self.check_moved_next_to_a_requested_quota(legacy_second=True)

    def test_old_receipt_moved_next_to_a_linked_receipt(self):
        self.check_moved_next_to_a_requested_quota(legacy_second=False)

    def test_doubtful_old_receipt_introduced_by_hand_pays_the_confirmed_match_as_before(self):
        self.new_deposit('100', '100')
        first = self.request_legacy(0)
        self.request_legacy(1)
        self.move(first, 1)

        response = self.introduce('100', linked=first)

        self.assertEqual(response.status_code, 201, response.data)
        self.assert_quota(0, 'PC_CONFIRMED', '0')
        self.assert_quota(1, 'PC_PAID', '100')

    def check_returned_old_receipt_collected_again(self, other_requested):
        self.new_deposit('100', '100')
        if other_requested:
            self.request_legacy(0)
        receipt = self.request_legacy(1)
        self.collect(receipt)
        self.return_receipt(receipt)
        self.assert_quota(1, 'PC_PENDING', '0')

        self.collect(receipt, day=21)

        self.assert_quota(0, 'PC_CONFIRMED' if other_requested else 'PC_PENDING', '0')
        self.assert_quota(1, 'PC_PAID', '100')
        self.assert_consistent()

    def test_returned_old_receipt_collected_again_pays_its_quota(self):
        self.check_returned_old_receipt_collected_again(other_requested=False)

    def test_returned_old_receipt_collected_again_next_to_another_old_receipt(self):
        self.check_returned_old_receipt_collected_again(other_requested=True)

    # ---------- configuració i dades incompletes

    def test_returned_old_receipt_collected_again_without_the_confirmed_status(self):
        self.drop_confirmed_status()
        self.new_deposit('100', '100')
        receipt = self.request_legacy(1)
        self.collect(receipt)
        self.return_receipt(receipt)

        self.collect(receipt, day=21)

        self.assert_quota(0, 'PC_PENDING', '0')
        self.assert_quota(1, 'PC_PAID', '100')
        self.assert_consistent()

    def test_without_the_confirmed_status_an_old_receipt_blocks_both_identical_quotas(self):
        # Sense estat «confirmada» no se sap de quina és: cap de les dues es torna a sol·licitar
        self.drop_confirmed_status()
        self.same_due_date()
        receipt = self.request_legacy(0)

        self.assert_refused_without_changes(self.bulk_save(1), 1)
        self.assertEqual(self.requestable(), [])
        self.collect(receipt)
        self.assert_consistent()

    def test_without_the_confirmed_configuration_an_old_receipt_blocks_both_identical_quotas(self):
        ConfigProject.objects.filter(token='payment_commitment_status_confirmed_token').delete()
        self.same_due_date()
        receipt = self.request_legacy(1)

        self.assert_refused_without_changes(self.bulk_save(0), 1)
        self.assertEqual(self.requestable(), [])
        self.collect(receipt)
        self.assert_consistent()

    def test_without_the_confirmed_status_a_moved_old_receipt_next_to_another(self):
        self.drop_confirmed_status()
        self.new_deposit('100', '100')
        first = self.request_legacy(0)
        second = self.request_legacy(1)
        self.move(first, 1)

        self.collect(first)

        self.assert_quota(0, 'PC_PAID', '100')
        self.assert_quota(1, 'PC_PENDING', '0')
        self.collect(second)
        self.assert_quota(1, 'PC_PAID', '100')
        self.assert_consistent()


    def test_without_the_confirmed_status_the_receipt_still_protects_its_quota(self):
        self.new_deposit('100', '100')
        self.drop_confirmed_status()
        receipt = self.request(1)
        self.assert_quota(1, 'PC_PENDING', '0')

        self.assert_refused_without_changes(self.bulk_save(1), 1)
        self.assertEqual(self.requestable(), [(0, '100.00')])
        info = self.client.get(f'/billing/commitment-deposit/{self.deposit.id}/payable-info/')
        self.assertEqual(info.data['unrequested_amount'], Decimal('100'))
        self.assertEqual(self.introduce('200').status_code, 400)
        self.assertEqual(self.introduce('100').status_code, 201)
        self.assert_quota(0, 'PC_PAID', '100')
        self.assert_quota(1, 'PC_PENDING', '0')

        self.collect(receipt)
        self.assert_quota(1, 'PC_PAID', '100')
        self.assert_consistent()

    def test_without_the_confirmed_configuration_the_receipt_is_collected(self):
        self.new_deposit('100', '100')
        ConfigProject.objects.filter(token='payment_commitment_status_confirmed_token').delete()
        receipt = self.request(1)

        self.collect(receipt)

        self.assert_quota(0, 'PC_PENDING', '0')
        self.assert_quota(1, 'PC_PAID', '100')

    def test_quota_without_paid_amount_can_be_requested_and_collected(self):
        self.new_deposit('100', '100')
        PaymentCommitment.objects.filter(pk__in=[q.pk for q in self.quotas]).update(currently_paid=None)

        receipt = self.request(0)

        self.assertEqual(receipt.amount, Decimal('100.00'))
        self.collect(receipt)
        self.assert_quota(0, 'PC_PAID', '100')
        self.assertIsNone(self.quota(1).currently_paid)

    def test_excess_reaches_a_quota_without_paid_amount(self):
        self.new_deposit('100', '100')
        receipt = self.request(0)
        self.set_paid(0, '40')
        PaymentCommitment.objects.filter(pk=self.quotas[1].pk).update(currently_paid=None)

        self.collect(receipt)

        self.assert_quota(1, 'PC_PARTIAL', '40')

    # ---------- API i pantalla

    def test_the_link_cannot_be_written_through_the_api(self):
        self.assertTrue(PaymentSaveSerializer().fields['payment_commitment'].read_only)
        self.new_deposit('100', '100')
        receipt = self.request(0)

        response = self.client.patch(
            f'/billing/payment/{receipt.id}/', {'payment_commitment': self.quotas[1].id}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(Payment.objects.get(pk=receipt.pk).payment_commitment_id, self.quotas[0].id)

    def test_requestable_quotas_include_partial_ones_and_exclude_live_receipts(self):
        self.new_deposit('100', '100', '100')
        self.introduce('40')
        self.assertEqual(self.requestable(), [(0, '60.00'), (1, '100.00'), (2, '100.00')])

        receipt = self.request(1)
        self.assertEqual(self.requestable(), [(0, '60.00'), (2, '100.00')])

        # Vençut continua viu; retornat no
        Payment.objects.filter(pk=receipt.pk).update(status=self.payment_status['-1'])
        self.assertEqual(self.requestable(), [(0, '60.00'), (2, '100.00')])
        self.collect(receipt)
        self.return_receipt(receipt)
        self.assertEqual(self.requestable(), [(0, '60.00'), (1, '100.00'), (2, '100.00')])
