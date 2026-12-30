"""Cobrament dels rebuts de quota d'un compromís: es fa en desar el rebut, encara que els senyals
de pagament estiguin desconnectats, i una sola vegada encara que hi hagi peticions alhora."""
import threading
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.models.signals import post_save, pre_save
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from billing import signals
from billing.models import (
    CommitmentDeposit, Invoice, InvoiceStatus, JoinedPayment, JoinedPaymentStatus, Payment, PaymentCommitment,
    PaymentMovement,
)
from billing.serializers import payment_commitment_serializer
from billing.tests.test_commitment_paid_payment_edit import CommitmentDepositPaymentCollectionTests as Collection
from billing.utils.joined_payment_service import mark_payments_as_paid
from billing.utils.payment_service import disconnect_payment_signals, reconnect_payment_signals
from billing.views import joined_payment_view, payment_commitment_view, payment_view
from contract.middleware import set_current_user
from contract.models import Contract, PaymentType, PiggyBank, PiggyBankMovement
from coredata.models import ConfigProject

PAID, PENDING = '0', '1'
COLLECT = 'billing.utils.commitment_deposit_service.wallet_payment_deposit_update'


def update_payment_connected():
    return any(
        getattr(receiver, '__name__', '') == 'update_payment' for receiver in post_save._live_receivers(Payment)[0])


class CommitmentQuotaReceiptSaveTests(TestCase):
    collections = Collection.collections
    collect = Collection.collect
    assert_collected_once = Collection.assert_collected_once

    @classmethod
    def setUpTestData(cls):
        Collection.setUpTestData.__func__(cls)
        PaymentType.objects.create(token='DIRECT_DEBIT', name='Domiciliació')

    def setUp(self):
        reconnect_payment_signals()
        self.addCleanup(reconnect_payment_signals)
        Collection.setUp(self)

    def mark_paid(self, **kwargs):
        self.payment.status = self.payment_status[PAID]
        self.payment.save(**kwargs)

    def saved(self):
        return Payment.objects.get(pk=self.payment.pk)

    def assert_not_collected(self):
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('300.00'))
        self.assertFalse(self.collections().exists())

    def test_collects_once_and_not_again_on_later_saves(self):
        self.collect()
        self.payment.save()
        self.saved().save()

        self.assert_collected_once()

    def test_collects_with_the_payment_signals_disconnected(self):
        disconnect_payment_signals()

        self.collect()

        self.assert_collected_once()

    def test_collects_an_instance_marked_to_skip_signals_only_once(self):
        # La generació del PDF deixa la marca a la instància
        self.payment._skip_signal = True

        self.collect()
        self.payment.save()

        self.assert_collected_once()

    def test_default_payment_date_is_persisted(self):
        self.mark_paid()

        self.assertEqual(self.saved().payment_date, timezone.now().date())
        self.assertEqual(self.collections().get().payment_date, timezone.now().date())

    def test_direct_debit_receipt_gets_no_default_payment_date(self):
        self.payment.payment_type_token = 'DIRECT_DEBIT'

        self.mark_paid()

        self.assertIsNone(self.saved().payment_date)
        self.assert_collected_once()

    def test_update_fields_with_status_collects_and_persists_the_date(self):
        self.mark_paid(update_fields=['status'])

        self.assertEqual(self.saved().payment_date, timezone.now().date())
        self.assert_collected_once()

    def test_update_fields_without_status_does_not_collect(self):
        self.mark_paid(update_fields=['name'])

        self.assertEqual(self.saved().status, self.payment_status[PENDING])
        self.assert_not_collected()

    def test_receipt_created_already_paid_is_not_collected(self):
        Payment.objects.create(
            token='CP000199', commitment_deposit=self.deposit, contract=self.contract, amount=Decimal('100.00'),
            status=self.payment_status[PAID], payment_type='Targeta', payment_type_token='CARD')

        self.assert_not_collected()

    def test_failed_collection_leaves_the_receipt_unpaid_with_signals_disconnected(self):
        disconnect_payment_signals()

        with mock.patch(COLLECT, side_effect=RuntimeError('boom')), self.assertRaises(RuntimeError):
            self.collect()

        self.assertEqual(self.saved().status, self.payment_status[PENDING])
        self.assert_not_collected()

    def test_collection_is_attributed_to_the_current_user(self):
        user = get_user_model().objects.create_user('quota-user')
        set_current_user(user)
        self.addCleanup(set_current_user, None)

        with mock.patch(COLLECT) as collect:
            self.collect()

        collect.assert_called_once_with(self.payment, user)
        self.assertEqual(PaymentMovement.objects.get(payment=self.payment).user, user)


class ConcurrentBase(TransactionTestCase):
    collections = Collection.collections

    def setUp(self):
        reconnect_payment_signals()
        self.addCleanup(reconnect_payment_signals)
        Collection.setUpTestData.__func__(type(self))
        PaymentType.objects.get_or_create(token='BALANCE', defaults={'name': 'Saldo'})
        for config_token, value in {
            'invoice_status_cancelled_token': 'IS_CANC', 'invoice_status_confirmed_token': 'IS_CONF',
            'invoice_status_paid_token': 'IS_PAID', 'invoice_status_payoff_token': 'IS_PAYOFF',
            'invoice_status_pending_token': 'IS_PEND', 'bail_status_returned_token': 'BAIL_RET',
            'contract_active_token': 'CT_ACTIVE',
        }.items():
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': value})
            if config_token.startswith('invoice_status'):
                InvoiceStatus.objects.get_or_create(token=value, defaults={'name': value})
        Collection.setUp(self)
        self.user = get_user_model().objects.create_superuser('quota', 'quota@example.invalid', 'x')
        self.client = self.new_client()

    def new_client(self):
        client = APIClient()
        client.force_authenticate(self.user)
        client.raise_request_exception = False
        return client

    def pay_manually(self, payment, client=None):
        return (client or self.client).post('/billing/payment/manual-payment/', {
            'id': payment.id, 'payment_date': '2026-11-11',
            'payment_method': PaymentType.objects.get(token='CARD').id,
        }, format='json')

    def remaining(self):
        self.deposit.refresh_from_db()
        return self.deposit.remaining

    def status_of(self, payment):
        return Payment.objects.values_list('status__token', flat=True).get(pk=payment.pk)

    def in_thread(self, name, function, results):
        def run():
            try:
                results[name] = function()
            except BaseException as error:  # es comprova al fil principal
                results[name] = error
            finally:
                connection.close()

        thread = threading.Thread(target=run, name=name, daemon=True)
        thread.start()
        return thread

    def join(self, *threads):
        for thread in threads:
            thread.join(30)
            self.assertFalse(thread.is_alive(), f'el fil {thread.name} no ha acabat')


class CommitmentQuotaPaymentDateTests(ConcurrentBase):
    def test_undated_manual_payment_is_rejected_without_touching_the_wallet(self):
        wallet = PiggyBank.objects.create(token='PB-QUOTA', amount=Decimal('500.00'))
        Contract.objects.filter(pk=self.contract.pk).update(piggy_bank=wallet)
        PaymentType.objects.get_or_create(token='DIRECT_DEBIT', defaults={'name': 'Domiciliació'})

        for method in ('BALANCE', 'DIRECT_DEBIT'):
            with self.subTest(method=method):
                response = self.client.post('/billing/payment/manual-payment/', {
                    'id': self.payment.id, 'payment_method': PaymentType.objects.get(token=method).id,
                    'amount': '100.00',
                }, format='json')

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {'error': 'Payment date is required.'})
                wallet.refresh_from_db()
                self.assertEqual(wallet.amount, Decimal('500.00'))
                self.assertFalse(PiggyBankMovement.objects.exists())
                self.assertFalse(PaymentMovement.objects.exists())
                self.assertEqual(self.status_of(self.payment), PENDING)
                self.assertEqual(self.remaining(), Decimal('300.00'))

    def test_undated_grouped_payment_keeps_the_stored_date(self):
        self.assertEqual(self.pay_manually(self.payment).status_code, 200)
        joined = JoinedPayment.objects.create(
            token='05000000001', total_final=Decimal('100.00'),
            payment_type=PaymentType.objects.get(token='CARD'))
        joined.payments.add(self.payment)

        mark_payments_as_paid(joined, self.user)

        saved = Payment.objects.get(pk=self.payment.pk)
        self.assertEqual(saved.payment_date, date(2026, 11, 11))
        self.assertEqual(saved.paid_at, date(2026, 11, 11))
        self.assertEqual(PaymentMovement.objects.filter(payment=saved).count(), 1)
        self.assertEqual(self.remaining(), Decimal('200.00'))

    def test_undated_grouped_repeat_creates_no_movement_when_the_stored_date_differs(self):
        self.assertEqual(self.pay_manually(self.payment).status_code, 200)
        # La data del rebut s'ha editat després i ja no és la del darrer moviment
        Payment.objects.filter(pk=self.payment.pk).update(payment_date=date(2026, 11, 20))
        joined = JoinedPayment.objects.create(
            token='05000000002', total_final=Decimal('100.00'),
            payment_type=PaymentType.objects.get(token='CARD'))
        joined.payments.add(self.payment)

        mark_payments_as_paid(joined, self.user)

        self.assertEqual(PaymentMovement.objects.filter(payment=self.payment).count(), 1)
        self.assertEqual(Payment.objects.get(pk=self.payment.pk).payment_date, date(2026, 11, 20))
        self.assertEqual(self.remaining(), Decimal('200.00'))


class CommitmentQuotaConcurrencyTests(ConcurrentBase):
    def other_deposit_receipt(self):
        deposit = CommitmentDeposit.objects.create(
            token='CP0002', contract=self.contract, status=self.deposit_status['CD_PENDING'],
            total=Decimal('100.00'), remaining=Decimal('100.00'), remaining_to_share=Decimal('0.00'))
        PaymentCommitment.objects.create(
            token='CP0002000', commitment_deposit=deposit, is_guide=True, amount=Decimal('100.00'),
            currently_paid=Decimal('0.00'), due_date=date(2026, 12, 27), status=self.pc_status['PC_CONFIRMED'])
        return Payment.objects.create(
            token='CP000201', commitment_deposit=deposit, contract=self.contract, amount=Decimal('100.00'),
            status=self.payment_status[PENDING], payment_type='Targeta', payment_type_token='CARD',
            due_date=date(2026, 12, 27))

    def test_grouped_return_locks_every_commitment_before_the_first_receipt(self):
        other = self.other_deposit_receipt()
        for payment in (self.payment, other):
            self.assertEqual(self.pay_manually(payment).status_code, 200)
        ConfigProject.objects.update_or_create(token='joined_payment_status_pending_token', defaults={'value': 'JP_P'})
        JoinedPaymentStatus.objects.get_or_create(token='JP_P', defaults={'name': 'Pendent'})
        joined = JoinedPayment.objects.create(
            token='05000000003', total_final=Decimal('200.00'),
            payment_type=PaymentType.objects.get(token='CARD'))
        joined.payments.add(self.payment, other)
        real = joined_payment_view.lock_payment_for_return
        free, results = [], {}

        def unlocked_deposits():
            with transaction.atomic():
                return list(CommitmentDeposit.objects.select_for_update(skip_locked=True).values_list('id', flat=True))

        def spy(payment):
            if not free:
                self.join(self.in_thread('mira', unlocked_deposits, results))
                free.append(results['mira'])
            return real(payment)

        with mock.patch.object(joined_payment_view, 'lock_payment_for_return', spy):
            response = self.client.put(
                f'/billing/joined-payment/{joined.id}/return-payment/', {'observation': 'retorn'}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(free, [[]])

    def test_manual_payment_fails_cleanly_if_the_receipt_changes_commitment(self):
        other = self.other_deposit_receipt().commitment_deposit
        real = payment_view.lock_receipt_deposits

        def moved_after_locking(payment_ids):
            locked = real(payment_ids)
            # Un PATCH entre el bloqueig del compromís i el del rebut
            Payment.objects.filter(pk=self.payment.pk).update(commitment_deposit=other)
            return locked

        with mock.patch.object(payment_view, 'lock_receipt_deposits', moved_after_locking):
            response = self.pay_manually(self.payment)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['code'], 'payment_changed')
        self.assertEqual(self.status_of(self.payment), PENDING)
        self.assertFalse(PaymentMovement.objects.exists())
        self.assertEqual(self.remaining(), Decimal('300.00'))
        other.refresh_from_db()
        self.assertEqual(other.remaining, Decimal('100.00'))
    def test_invalid_date_change_does_not_stop_later_collections(self):
        invoice = Invoice.objects.bulk_create([Invoice(token='INVT1')])[0]
        self.client.put(f'/billing/invoice/{invoice.id}/change-dates/', {'due_date': 'no-es-una-data'}, format='json')

        self.assertEqual(self.pay_manually(self.payment).status_code, 200)

        self.assertEqual(self.remaining(), Decimal('200.00'))

    def test_collects_while_another_request_saves_an_invoice(self):
        invoice = Invoice.objects.bulk_create([Invoice(token='INVT2')])[0]
        results, hits = {}, []
        real = signals.pre_save

        class Paused:
            def connect(_, *args, **kwargs):
                return real.connect(*args, **kwargs)

            def disconnect(_, receiver, *args, **kwargs):
                value = real.disconnect(receiver, *args, **kwargs)
                if receiver is signals.update_contract_debt and not hits:
                    hits.append(1)
                    # Una altra petició cobra el rebut amb els senyals desconnectats
                    self.join(self.in_thread(
                        'cobra', lambda: self.pay_manually(self.payment, self.new_client()), results))
                return value

        with mock.patch.object(signals, 'pre_save', Paused()):
            invoice.save()

        self.assertTrue(hits)
        self.assertEqual(results['cobra'].status_code, 200)
        self.assertEqual(self.status_of(self.payment), PAID)
        self.assertEqual(self.remaining(), Decimal('200.00'))

    def test_return_of_a_receipt_while_another_one_is_collected(self):
        other = Payment.objects.create(
            token='CP000192', commitment_deposit=self.deposit, contract=self.contract, amount=Decimal('100.00'),
            status=self.payment_status[PENDING], payment_type='Targeta', payment_type_token='CARD',
            due_date=date(2026, 12, 27))
        self.assertEqual(self.pay_manually(self.payment).status_code, 200)
        real = payment_commitment_view.apply_commitment_return
        results, threads = {}, []

        def paused(*args, **kwargs):
            thread = self.in_thread('cobra', lambda: self.pay_manually(other, self.new_client()), results)
            threads.append(thread)
            thread.join(3)  # el cobrament espera el compromís bloquejat pel retorn
            return real(*args, **kwargs)

        url = reverse('paymentcommitment-return-payment')
        with mock.patch.object(payment_commitment_view, 'apply_commitment_return', paused):
            response = self.client.post(f'{url}?payment_id={self.payment.id}')
        self.join(*threads)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(results['cobra'].status_code, 200)
        self.assertEqual(self.remaining(), Decimal('200.00'))

    def test_marking_the_same_receipt_paid_at_once_collects_it_once(self):
        attempts = 4
        barrier = threading.Barrier(attempts, timeout=3)
        local, results = threading.local(), {}

        def wait(sender, instance, **kwargs):
            if threading.current_thread().name.startswith('patch') and not getattr(local, 'waited', False):
                local.waited = True
                try:
                    barrier.wait()
                except threading.BrokenBarrierError:
                    pass

        def patch():
            return self.new_client().patch(
                f'/billing/payment/{self.payment.id}/', {'status_token': PAID}, format='json')

        pre_save.connect(wait, sender=Payment)
        try:
            self.join(*[self.in_thread(f'patch{i}', patch, results) for i in range(attempts)])
        finally:
            pre_save.disconnect(wait, sender=Payment)

        self.assertEqual([r.status_code for r in results.values()], [200] * attempts)
        self.assertEqual(self.collections().count(), 1)
        self.assertEqual(self.remaining(), Decimal('200.00'))

    def test_manual_payment_and_introduce_payment_at_once_do_not_deadlock(self):
        barrier = threading.Barrier(2, timeout=3)
        results = {}
        real_requested = payment_commitment_serializer.get_requested_payments

        def rendezvous():
            try:
                barrier.wait()
            except threading.BrokenBarrierError:
                pass

        def manual_saving(sender, instance, **kwargs):  # el pagament manual ja té bloquejat el rebut
            if threading.current_thread().name == 'manual':
                rendezvous()

        def requested(*args, **kwargs):  # «Introduir pagament» ja té bloquejat el compromís
            queryset = real_requested(*args, **kwargs)
            if threading.current_thread().name == 'introduir':
                rendezvous()
            return queryset

        def introduce():
            return self.new_client().post('/billing/payment-commitment/', {
                'commitment_deposit_id': self.deposit.id, 'payment_id': self.payment.id,
                'payment_type_id': PaymentType.objects.get(token='CARD').id, 'payment_date': '2026-11-11',
                'currently_paid': '100.00', 'is_guide': False,
            }, format='json')

        pre_save.connect(manual_saving, sender=Payment)
        try:
            with mock.patch.object(payment_commitment_serializer, 'get_requested_payments', requested):
                manual = self.in_thread('manual', lambda: self.pay_manually(self.payment, self.new_client()), results)
                other = self.in_thread('introduir', introduce, results)
                self.join(manual, other)
        finally:
            pre_save.disconnect(manual_saving, sender=Payment)

        codes = {name: response.status_code for name, response in results.items()}
        self.assertTrue(all(code < 500 for code in codes.values()), codes)
        self.assertEqual(self.collections().count(), 1)
        self.assertEqual(self.remaining(), Decimal('200.00'))
