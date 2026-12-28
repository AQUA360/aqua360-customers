"""Tancament automàtic d'un compromís de pagament cobrat: es liquiden els rebuts originals només si cap cobrament
de quota es pot retornar (sense SEPA) i els imports quadren; altrament queda un sol avís."""
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from billing.models import (
    CommitmentDeposit, Invoice, InvoiceStatus, JoinedPayment, JoinedPaymentStatus, Payment, PaymentMovement, PaymentRemittance,
)
from billing.serializers.payment_commitment_serializer import PaymentCommitmentSaveSerializer
# S'importa el mòdul i no la classe: importada, el carregador de tests la tornaria a executar aquí
from billing.tests import test_commitment_paid_payment_edit as paid_edit
from billing.utils.commitment_close_service import REVIEW_NOTIFICATION_NAME, close_settled_commitment
from contract.models import PaymentType
from logger.models import LogPaymentStatusChange
from coredata.models import ConfigProject
from notification.models import Notification

LIQUIDABLE = 'Pagament liquidable'


class Fixtures:
    """Compromís de tres quotes de 100 sobre una factura de 300 amb el rebut original en compromís."""

    @classmethod
    def create_base_data(cls):
        paid_edit.CommitmentDepositPaymentCollectionTests.setUpTestData.__func__(cls)
        for token in ('DIRECT_DEBIT', 'BANK_TRANSFER', 'CASH'):
            PaymentType.objects.get_or_create(token=token, defaults={'name': token})
        for key in ('confirmed', 'paid', 'commitment', 'cancelled', 'expired', 'payoff', 'sent', 'pending',
                    'dropped', 'endowment', 'irrecoverable'):
            ConfigProject.objects.update_or_create(
                token=f'invoice_status_{key}_token', defaults={'value': f'IS_{key}'})
            InvoiceStatus.objects.get_or_create(token=f'IS_{key}', defaults={'name': key})
        for config_token, value in (
            ('bail_status_returned_token', 'BAIL_RET'), ('contract_active_token', '1'),
            ('use_exploitation_token_for_payment', 'false'),
        ):
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': value})
        for key in ('paid', 'pending', 'cancelled'):
            ConfigProject.objects.update_or_create(
                token=f'joined_payment_status_{key}_token', defaults={'value': f'JP_{key}'})
            JoinedPaymentStatus.objects.get_or_create(token=f'JP_{key}', defaults={'name': key})

    def create_deposit(self):
        paid_edit.CommitmentDepositPaymentCollectionTests.setUp(self)
        self.invoice = Invoice.objects.bulk_create([Invoice(
            token='INV-CLOSE', status=InvoiceStatus.objects.get(token='IS_commitment'),
            total_final=Decimal('300.00'), payment_type_token_final='CARD')])[0]
        self.original = self.add_original('ORIG1', '4')
        self.deposit.invoices.add(self.invoice)
        self.quotas = [self.payment]
        for index, due_date in ((2, date(2026, 12, 27)), (3, date(2027, 1, 26))):
            self.quotas.append(Payment.objects.create(
                token=f'CP00010{index}', commitment_deposit=self.deposit, contract=self.contract,
                amount=Decimal('100.00'), status=self.payment_status['1'],
                payment_type='Targeta', payment_type_token='CARD', due_date=due_date))
        self.user = get_user_model().objects.create_superuser('close-user', 'close@example.com', 'x')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def add_original(self, token, status, amount='300.00', **extra):
        data = {'payment_type_token': 'CARD', 'payment_type': 'Targeta', **extra}
        return Payment.objects.create(
            token=token, invoice=self.invoice, amount=Decimal(amount), status=self.payment_status[status], **data)

    def collect(self, index, method='CARD', day=11):
        payment = Payment.objects.get(id=self.quotas[index].id)
        payment.payment_type_token = method
        payment.status = self.payment_status['0']
        payment.payment_date = date(2026, 11, day)
        payment.save()
        return payment

    def status_of(self, payment):
        return Payment.objects.get(id=payment.id).status.token

    def notifications(self, name):
        return Notification.objects.filter(
            entity='commitment-deposits', object_id=str(self.deposit.id), name=name).count()

    def assert_closed(self):
        self.assertEqual(self.status_of(self.original), '0')
        self.assertEqual(Invoice.objects.get(id=self.invoice.id).status.token, 'IS_paid')
        self.assertEqual(self.notifications(REVIEW_NOTIFICATION_NAME), 0)
        self.assertEqual(self.notifications(LIQUIDABLE), 0)

    def assert_not_closed(self):
        self.assertEqual(self.status_of(self.original), '4')
        self.assertEqual(self.notifications(REVIEW_NOTIFICATION_NAME), 1)
        self.assertEqual(self.notifications(LIQUIDABLE), 0)

    def review_text(self):
        return Notification.objects.get(object_id=str(self.deposit.id), name=REVIEW_NOTIFICATION_NAME).description


class CommitmentAutoCloseTests(Fixtures, TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.create_base_data()

    def setUp(self):
        self.create_deposit()

    def collect_all(self, methods=('CARD', 'CASH', 'BANK_TRANSFER')):
        for index, method in enumerate(methods):
            with self.captureOnCommitCallbacks(execute=True):
                self.collect(index, method, day=11 + index)

    def test_without_direct_debit_the_originals_are_settled(self):
        self.collect_all()

        self.assert_closed()
        original = Payment.objects.get(id=self.original.id)
        self.assertEqual(original.payment_date, date(2026, 11, 13))
        # Els diners ja hi són amb les quotes: l'original queda amb el log d'estat i sense moviment
        self.assertFalse(original.movements.exists())
        self.assertTrue(LogPaymentStatusChange.objects.filter(
            object=original, current_status=self.payment_status['0']).exists())

    def test_nothing_is_settled_before_the_last_installment(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.collect(0)

        self.assertEqual(self.status_of(self.original), '4')
        self.assertEqual(self.notifications(REVIEW_NOTIFICATION_NAME), 0)

    def test_all_direct_debit_is_not_settled_and_warns_once(self):
        self.collect_all(('DIRECT_DEBIT',) * 3)
        close_settled_commitment(self.deposit.id)

        self.assert_not_closed()
        self.assertIn('SEPA', self.review_text())

    def test_one_direct_debit_is_enough_not_to_settle(self):
        self.collect_all(('CARD', 'DIRECT_DEBIT', 'CASH'))

        self.assert_not_closed()
        self.assertIn('CP000102', self.review_text())
        self.assertNotIn('CP000101', self.review_text())

    def test_returned_direct_debit_paid_again_by_transfer_is_settled(self):
        self.collect_all(('CARD', 'CASH', 'DIRECT_DEBIT'))
        self.assert_not_closed()
        response = self.client.post('/billing/payment/manage-rejection-payments/', {'payments_to_return': [
            {'id': self.quotas[2].id, 'payment_id': self.quotas[2].id, 'rjt_dt': '2026-11-20'}]}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.status_of(self.quotas[2]), '-2')

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post('/billing/payment/manual-payment/', {
                'id': self.quotas[2].id, 'payment_date': '2026-11-25',
                'payment_method': PaymentType.objects.get(token='BANK_TRANSFER').id}, format='json')
        self.assertEqual(response.status_code, 200, response.data)

        self.assert_closed()

    def test_unknown_method_is_not_settled(self):
        self.collect_all_without_closing()
        Payment.objects.filter(id=self.quotas[2].id).update(payment_type_token='UNKNOWN')

        close_settled_commitment(self.deposit.id)

        self.assert_not_closed()

    def test_direct_debit_without_movements_is_not_settled(self):
        self.collect_all_without_closing()
        PaymentMovement.objects.filter(payment=self.quotas[2]).delete()
        Payment.objects.filter(id=self.quotas[2].id).update(payment_type_token='DIRECT_DEBIT')

        close_settled_commitment(self.deposit.id)

        self.assert_not_closed()

    def untype_last_collection(self, method='DIRECT_DEBIT'):
        quota = self.quotas[2]
        movement = PaymentMovement.objects.filter(payment=quota, is_positive=True).latest('timestamp')
        PaymentMovement.objects.filter(id=movement.id).update(payment_type=None)
        Payment.objects.filter(id=quota.id).update(payment_type_token=method)

    def test_direct_debit_with_an_untyped_movement_is_not_settled(self):
        self.collect_all_without_closing()
        self.untype_last_collection()

        close_settled_commitment(self.deposit.id)

        self.assert_not_closed()
        self.assertIn('SEPA', self.review_text())

    def test_returned_direct_debit_charged_again_without_type_is_not_settled(self):
        self.collect_all(('CARD', 'CASH', 'DIRECT_DEBIT'))
        response = self.client.post('/billing/payment/manage-rejection-payments/', {'payments_to_return': [
            {'id': self.quotas[2].id, 'payment_id': self.quotas[2].id, 'rjt_dt': '2026-11-20'}]}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.collect(2, 'DIRECT_DEBIT', day=25)
        self.untype_last_collection()

        close_settled_commitment(self.deposit.id)

        self.assert_not_closed()

    def test_returned_direct_debit_marked_paid_without_movement_is_not_settled(self):
        self.collect_all(('CARD', 'CASH', 'DIRECT_DEBIT'))
        response = self.client.post('/billing/payment/manage-rejection-payments/', {'payments_to_return': [
            {'id': self.quotas[2].id, 'payment_id': self.quotas[2].id, 'rjt_dt': '2026-11-20'}]}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        Payment.objects.filter(id=self.quotas[2].id).update(
            status=self.payment_status['0'], payment_type_token='DIRECT_DEBIT')

        close_settled_commitment(self.deposit.id)

        self.assert_not_closed()
        self.assertIn('SEPA', self.review_text())

    def test_usable_remaining_only_counts_receipts_that_would_be_settled(self):
        self.add_original('ORIGX', '-6', amount='10.00')
        self.collect(0)
        url = reverse('commitmentdeposit-detail', args=[self.deposit.pk])

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data['usable_remaining'])

    def collect_all_without_closing(self):
        # Sense executar els callbacks: el tancament es crida després de preparar el cas
        for index in range(3):
            self.collect(index)

    def test_amounts_that_do_not_add_up_are_not_settled(self):
        self.collect_all_without_closing()
        Payment.objects.filter(id=self.quotas[2].id).update(amount=Decimal('90.00'))

        close_settled_commitment(self.deposit.id)

        self.assert_not_closed()

    def test_returned_or_pending_installment_receipt_is_not_settled(self):
        self.collect_all_without_closing()
        Payment.objects.create(
            token='CP000104', commitment_deposit=self.deposit, amount=Decimal('100.00'),
            status=self.payment_status['1'], payment_type_token='CARD')

        close_settled_commitment(self.deposit.id)

        self.assert_not_closed()

    def test_cancelled_commitment_is_left_alone(self):
        self.collect_all_without_closing()
        type(self.deposit).objects.filter(id=self.deposit.id).update(status=self.deposit_status['CD_CANCELLED'])

        close_settled_commitment(self.deposit.id)

        self.assertEqual(self.status_of(self.original), '4')
        self.assertEqual(self.notifications(REVIEW_NOTIFICATION_NAME), 0)

    def test_receipts_in_other_statuses_are_not_touched(self):
        cancelled = self.add_original('ORIGX', '-6')
        returned = self.add_original('ORIGR', '-2')
        inactive = self.add_original('ORIGI', '4', is_active=False)

        self.collect_all()

        self.assertEqual(self.status_of(self.original), '0')
        self.assertEqual(self.status_of(cancelled), '-6')
        self.assertEqual(self.status_of(returned), '-2')
        self.assertEqual(self.status_of(inactive), '4')

    def test_settling_the_last_original_one_by_one_removes_the_warning(self):
        second = self.add_original('ORIG2', '4', amount='100.00')
        Payment.objects.filter(id=self.original.id).update(amount=Decimal('200.00'))
        self.collect_all(('CARD', 'CASH', 'DIRECT_DEBIT'))

        for payment, left in ((self.original, 1), (second, 0)):
            payment = Payment.objects.get(id=payment.id)
            payment.status = self.payment_status['0']
            payment.save()
            self.assertEqual(self.notifications(REVIEW_NOTIFICATION_NAME), left)

    def test_a_second_execution_does_nothing(self):
        self.collect_all()
        movements = PaymentMovement.objects.count()
        self.deposit.refresh_from_db()
        share = self.deposit.remaining_to_share

        close_settled_commitment(self.deposit.id)

        self.deposit.refresh_from_db()
        self.assertEqual(PaymentMovement.objects.count(), movements)
        self.assertEqual(self.deposit.remaining_to_share, share)
        self.assertEqual(self.notifications(REVIEW_NOTIFICATION_NAME), 0)

    def test_direct_debit_original_does_not_get_a_direct_debit_collection(self):
        Payment.objects.filter(id=self.original.id).update(payment_type_token='DIRECT_DEBIT')
        Invoice.objects.filter(id=self.invoice.id).update(payment_type_token_final='DIRECT_DEBIT')

        self.collect_all()

        self.assert_closed()
        original = Payment.objects.get(id=self.original.id)
        self.assertEqual(original.payment_type_token, 'BANK_TRANSFER')
        self.assertFalse(original.movements.exists())
        self.assertEqual(Invoice.objects.get(id=self.invoice.id).payment_type_token_final, 'BANK_TRANSFER')

    def test_settled_direct_debit_original_cannot_be_returned_by_the_returns_file(self):
        Payment.objects.filter(id=self.original.id).update(payment_type_token='DIRECT_DEBIT')
        Invoice.objects.filter(id=self.invoice.id).update(payment_type_token_final='DIRECT_DEBIT')
        self.collect_all()

        response = self.client.post('/billing/payment/manage-rejection-payments/', {'payments_to_return': [
            {'id': self.original.id, 'payment_id': self.original.id, 'rjt_dt': '2026-11-20'}]}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.assert_closed()
        self.assertFalse(PaymentMovement.objects.filter(payment=self.original).exists())

    def test_direct_debit_original_is_never_settled_as_paid_with_balance(self):
        PaymentType.objects.get_or_create(token='BALANCE', defaults={'name': 'Saldo'})
        Payment.objects.filter(id=self.original.id).update(payment_type_token='DIRECT_DEBIT')
        self.collect_all_without_closing()
        Payment.objects.filter(id=self.quotas[2].id).update(
            payment_type_token='BALANCE', payment_date=date(2026, 11, 30))

        close_settled_commitment(self.deposit.id)

        self.assertEqual(Payment.objects.get(id=self.original.id).payment_type_token, 'CARD')

    def test_warning_is_updated_when_the_reasons_change(self):
        self.collect_all(('DIRECT_DEBIT',) * 3)
        Payment.objects.filter(id=self.quotas[2].id).update(amount=Decimal('90.00'))

        close_settled_commitment(self.deposit.id)

        self.assert_not_closed()
        self.assertEqual(self.review_text().count('SEPA'), 1)
        self.assertGreater(len(self.review_text().split('.')), 3)

    def test_returned_joined_payment_collected_again_is_settled_once(self):
        joined = JoinedPayment.objects.create(
            token='J1', status=JoinedPaymentStatus.objects.get(token='JP_pending'),
            payment_type=PaymentType.objects.get(token='CASH'), payment_date=date(2026, 11, 11))
        joined.payments.add(*self.quotas)

        def pay():
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.patch(f'/billing/joined-payment/{joined.id}/', {
                    'status_token': 'JP_paid', 'payment_date': '2026-11-11',
                    'payment_type': joined.payment_type_id}, format='json')
            self.assertEqual(response.status_code, 200, response.data)

        # El primer cobrament tanca el compromís: es prepara sense factures per poder-ne veure el segon
        self.deposit.invoices.clear()
        pay()
        response = self.client.put(
            f'/billing/joined-payment/{joined.id}/return-payment/', {'observation': 'x'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.deposit.invoices.add(self.invoice)
        Payment.objects.filter(id=self.original.id).update(status=self.payment_status['4'])

        pay()

        self.assert_closed()
        deposit = CommitmentDeposit.objects.get(pk=self.deposit.pk)
        self.assertEqual((deposit.remaining, deposit.remaining_to_share), (Decimal('0'), Decimal('0')))

    def test_manual_liquidation_settles_with_direct_debit_and_only_commitment_receipts(self):
        cancelled = self.add_original('ORIGX', '-6')
        self.collect_all(('DIRECT_DEBIT',) * 3)

        response = self.client.put(reverse('commitmentdeposit-liquidate-all', args=[self.deposit.pk]))

        self.assertEqual(response.status_code, 200)
        original = Payment.objects.get(id=self.original.id)
        self.assertEqual(original.status.token, '0')
        self.assertEqual(original.payment_date, date(2026, 11, 13))
        self.assertFalse(original.movements.exists())
        self.assertEqual(self.status_of(cancelled), '-6')

    def test_an_error_while_closing_does_not_undo_or_break_the_collection(self):
        with mock.patch('billing.utils.commitment_close_service.liquidate_original_payments',
                        side_effect=RuntimeError('boom')):
            with self.assertLogs('billing.utils.commitment_close_service', level='ERROR'):
                self.collect_all()

        self.assertEqual(self.status_of(self.quotas[2]), '0')
        self.assertEqual(self.status_of(self.original), '4')


class CommitmentAutoCloseRealPathsTests(Fixtures, TransactionTestCase):
    """Camins reals amb confirmació real de les transaccions."""

    def setUp(self):
        self.create_base_data()
        self.create_deposit()
        self.collect(0)
        self.collect(1)

    def test_entering_the_last_payment_settles_the_originals(self):
        serializer = PaymentCommitmentSaveSerializer(data={
            'commitment_deposit_id': self.deposit.id, 'payment_date': '2026-11-20', 'currently_paid': '100.00',
            'payment_type_id': PaymentType.objects.get(token='CASH').id, 'is_guide': False,
            'payment_id': self.quotas[2].id}, context={'user': None})
        serializer.is_valid(raise_exception=True)
        serializer.save()

        self.assert_closed()

    def test_sepa_remittance_warns_and_processes_every_receipt(self):
        from billing.tasks import send_payment_remittances

        other_invoice = Invoice.objects.bulk_create([Invoice(
            token='INV-OTHER', status=InvoiceStatus.objects.get(token='IS_confirmed'),
            total_final=Decimal('50.00'))])[0]
        other = Payment.objects.create(
            token='OTHER1', invoice=other_invoice, amount=Decimal('50.00'), status=self.payment_status['1'],
            payment_type_token='DIRECT_DEBIT')
        remittance = PaymentRemittance.objects.create(sent_at=date(2026, 11, 20))
        remittance.payments.add(self.quotas[2], other)

        send_payment_remittances([remittance.id], '2026-11-20')

        self.assertEqual(self.status_of(self.quotas[2]), '0')
        self.assertEqual(self.status_of(other), '0')
        self.assert_not_closed()
