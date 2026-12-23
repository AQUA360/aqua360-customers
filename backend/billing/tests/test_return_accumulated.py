"""Retorns SEPA acumulats d'un contracte: canvi forçat de la forma de pagament."""
import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest import mock

from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from billing.models import (
    CommitmentDeposit, GeneralPayment, Invoice, Payment, PaymentMovement, PaymentRemittance, RejectMotive,
)
from billing.tests.test_return_invalid_account import INVALID_IBAN, OTHER_IBAN, InvalidAccountReturnBase
from billing.utils.payment_method_alert_service import invoice_payment_method_alert
from billing.utils.sepa_accumulated_returns_service import (
    LIMIT_CONFIG_TOKEN, MONTHS_CONFIG_TOKEN, PAYMENT_TYPE_CONFIG_TOKEN, accumulated_returns_payment_alert,
    count_account_returns,
)
from billing.utils.sepa_invalid_account_service import invalid_account_payment_alert, normalize_iban
from contract.models import Contract, ContractDataChange, PaymentType
from contract.serializers.contract_pinned_serializer import PinnedContractSerializer
from contract.serializers.contract_serializer import ContractSerializer
from coredata.models import ConfigProject
from logger.models import LogInvoiceDataChange


class AccumulatedReturnsBase(InvalidAccountReturnBase):

    def setUp(self):
        super().setUp()
        self.set_config(LIMIT_CONFIG_TOKEN, '3')
        self.set_config(PAYMENT_TYPE_CONFIG_TOKEN, '')
        self.set_config(MONTHS_CONFIG_TOKEN, '')

    def set_config(self, token, value):
        ConfigProject.objects.update_or_create(token=token, defaults={'value': value})

    def old_return(self, payment=None, iban=INVALID_IBAN, movement_date=date(2026, 8, 1), **kwargs):
        """Un retorn anterior ja registrat, d'abans del cobrament actual del rebut."""
        movement = PaymentMovement.objects.create(
            payment=payment or self.payment, current_status=self.payment_status['-2'],
            payment_type=self.direct_debit, payment_bank=iban, movement_date=movement_date,
            reject_motive=kwargs.pop('reject_motive', self.motive), is_positive=False, **kwargs)
        PaymentMovement.objects.filter(id=movement.id).update(
            timestamp=timezone.make_aware(datetime(2026, 8, 1)))
        return movement

    def collected_invoice(self, token, iban=INVALID_IBAN, contract=None):
        """Una factura cobrada per domiciliació."""
        invoice, payment = self.create_invoice(token, 'CONFIRMED', '1', iban=iban, contract=contract)
        self.collect(payment)
        return invoice, payment

    def collect(self, payment, day=date(2026, 9, 3)):
        """Torna a cobrar el rebut per domiciliació (sense senyals: la vista els reconnecta)."""
        payments = Payment.objects.filter(id=payment.id)
        payments.update(
            status=self.payment_status['0'], payment_type='Domiciliació', payment_type_token='DIRECT_DEBIT')
        movement = PaymentMovement.objects.create(
            payment=payments.get(), current_status=self.payment_status['0'], payment_type=self.direct_debit,
            payment_bank=payments.get().payment_bank, movement_date=day, is_positive=True)
        Invoice.objects.filter(id=payment.invoice_id).update(status=self.invoice_status['PAID'])
        return movement

    def assert_switched(self, contract=None, payment_type=None):
        contract = contract or self.contract
        contract.refresh_from_db()
        payment_type = payment_type or self.bank_payment
        self.assertEqual(contract.payment.type, payment_type)
        self.assertIsNone(contract.payment.IBAN)
        data_change = ContractDataChange.objects.get(contract=contract)
        self.assertEqual(data_change.origin, ContractDataChange.ORIGIN_ACCUMULATED_RETURNS)
        self.assertEqual(data_change.new_payment_type, payment_type)
        self.assertEqual(data_change.new_general_payment_id, contract.payment_id)
        self.assertEqual(data_change.previous_payment_type, self.direct_debit)

    def fresh_contract(self):
        return Contract.objects.select_related('payment__type').get(id=self.contract.id)


class TestAccumulatedReturnsFile(AccumulatedReturnsBase):

    def test_below_limit_does_nothing(self):
        self.old_return()

        response = self.post_return(self.motive)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['accumulated_returns_changes'], [])
        self.assert_direct_debit_kept()

    def test_limit_switches_contract_and_keeps_the_account(self):
        pending, pending_payment = self.create_invoice('PEND', 'CONFIRMED', '1')
        self.old_return()
        self.old_return()

        response = self.post_return(self.motive)

        self.assertEqual(response.status_code, 200)
        self.assert_switched()
        self.person_bank.refresh_from_db()
        self.general_payment.refresh_from_db()
        self.assertTrue(self.person_bank.is_active)
        self.assertTrue(self.general_payment.is_active)
        self.assert_invoice_is_bank_payment(self.invoice, self.payment)
        self.assert_invoice_is_bank_payment(pending, pending_payment)
        log = LogInvoiceDataChange.objects.get(object=pending)
        self.assertEqual(log.auto_reason, LogInvoiceDataChange.AUTO_REASON_ACCUMULATED_RETURNS)
        self.assertEqual(log.reject_motive, self.motive)
        change, = response.json()['accumulated_returns_changes']
        self.assertEqual(change['contract'], self.contract.token)
        self.assertEqual(change['returns'], 3)
        self.assertTrue(change['contract_changed'])
        self.assertCountEqual(change['invoices'], ['FC/RET', 'FC/PEND'])

    def test_three_returns_of_the_same_invoice(self):
        for attempt in range(3):
            if attempt:
                # Tornat a presentar i cobrat el mateix dia de la devolució anterior
                self.collect(self.payment, date(2026, 9, 9))
            response = self.post_return(self.motive)
            self.assertEqual(response.status_code, 200)
            if attempt < 2:
                self.assert_direct_debit_kept()

        self.assert_switched()
        self.assertEqual(response.json()['accumulated_returns_changes'][0]['returns'], 3)

    def test_several_receipts_of_the_same_contract_in_the_same_file(self):
        first, first_payment = self.collected_invoice('TWO')
        _, second_payment = self.collected_invoice('THREE')

        response = self.post_return(self.motive, payments=[self.payment, first_payment, second_payment])

        self.assertEqual(len(response.json()['accumulated_returns_changes']), 1)
        self.assert_switched()
        self.assert_invoice_is_bank_payment(self.invoice, self.payment)
        self.assert_invoice_is_bank_payment(first, first_payment)

    def test_three_returns_spread_across_two_invoices(self):
        # Dos retorns d'una factura (l'anterior i el d'ara) i un d'una altra
        other, other_payment = self.collected_invoice('OTHER')
        self.old_return()

        response = self.post_return(self.motive, payments=[self.payment, other_payment])

        change, = response.json()['accumulated_returns_changes']
        self.assertEqual(change['returns'], 3)
        self.assert_switched()
        self.assert_invoice_is_bank_payment(other, other_payment)

    def test_contract_and_invoice_change_before_the_return_charge(self):
        self.old_return()
        self.old_return()
        seen = []

        def return_charge(invoice, *args):
            contract = Contract.objects.get(id=self.contract.id)
            seen.append((contract.payment.type.token, Invoice.objects.get(id=invoice.id).payment_type_token_final))
            return mock.MagicMock()

        client = APIClient()
        client.force_authenticate(self.user)
        with mock.patch('billing.views.payment_view.invoice_return_charge', side_effect=return_charge):
            response = client.post(reverse('payment-manage-rejection-payments'), {
                'payments_to_return': json.dumps([{
                    'id': self.payment.id, 'skip_return': False, 'rjt_dt': '2026-09-09', 'motive_id': self.motive.id}]),
                'return_payments': json.dumps([self.payment.id]),
                'claim_payments': '[]',
                'return_date': '2026-09-09',
            }, format='multipart')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(seen, [('BANK_PAYMENT', 'BANK_PAYMENT')])

    def test_reloading_the_file_does_not_count_or_repeat(self):
        self.old_return()
        self.post_return(self.motive)
        self.assert_direct_debit_kept()

        response = self.post_return(self.motive)

        self.assertEqual(response.json()['accumulated_returns_changes'], [])
        self.assert_direct_debit_kept()

    def test_reloading_after_the_change_does_not_repeat_it(self):
        self.old_return()
        self.old_return()
        self.post_return(self.motive)

        response = self.post_return(self.motive)

        self.assertEqual(response.json()['accumulated_returns_changes'], [])
        self.assert_switched()

    def test_returns_of_another_iban_do_not_count(self):
        self.old_return(iban=OTHER_IBAN)
        self.old_return(iban=OTHER_IBAN)

        self.post_return(self.motive)

        self.assert_direct_debit_kept()

    def test_returns_outside_the_window_do_not_count(self):
        self.set_config(MONTHS_CONFIG_TOKEN, '6')
        today = timezone.localdate()
        self.old_return(movement_date=today - timedelta(days=400))
        self.old_return(movement_date=today - timedelta(days=30))

        self.assertEqual(count_account_returns(self.contract, normalize_iban(INVALID_IBAN)), 2)
        self.assertEqual(count_account_returns(self.contract, normalize_iban(INVALID_IBAN), 6), 1)

    def test_movement_without_iban_uses_the_receipt_one(self):
        self.old_return(iban=None)

        self.assertEqual(count_account_returns(self.contract, INVALID_IBAN), 1)

    def test_count_is_kept_after_the_receipt_loses_its_iban(self):
        self.old_return(iban=None)
        self.old_return(iban=None)

        self.post_return(self.motive)

        self.assert_switched()
        self.payment.refresh_from_db()
        self.assertIsNone(self.payment.payment_bank)
        self.assertEqual(count_account_returns(self.contract, INVALID_IBAN), 3)

    def test_inactive_movements_do_not_count(self):
        self.old_return(is_active=False)

        self.assertEqual(count_account_returns(self.contract, INVALID_IBAN), 0)

    def test_suppressed_invoice_refund_is_not_a_return(self):
        _, payment = self.create_invoice('SUPP', 'CONFIRMED', '1')
        Invoice.objects.filter(id=payment.invoice_id).update(suppressed_at=timezone.now())
        self.old_return(payment=payment, reject_motive=None)

        self.assertEqual(count_account_returns(self.contract, INVALID_IBAN), 0)
        # Un retorn del banc anterior a l'abonament sí que compta
        self.old_return(payment=payment)
        self.assertEqual(count_account_returns(self.contract, INVALID_IBAN), 1)

    def test_commitment_receipts_count(self):
        deposit = CommitmentDeposit.objects.create(token='CD-ACC', contract=self.contract)
        payment = Payment.objects.create(
            token='PCD', amount=Decimal('5.00'), commitment_deposit=deposit, status=self.payment_status['-2'],
            payment_type_token='DIRECT_DEBIT', payment_bank=INVALID_IBAN)
        self.old_return(payment=payment, reject_motive=None)

        self.assertEqual(count_account_returns(self.contract, INVALID_IBAN), 1)

    def test_shared_general_payment_only_changes_this_contract(self):
        other = Contract.objects.create(token='C-SHARED', holder=self.holder, payment=self.general_payment)
        other_invoice, other_payment = self.create_invoice('SHARE', 'CONFIRMED', '1', contract=other)
        self.old_return()
        self.old_return()

        self.post_return(self.motive)

        self.assert_switched()
        other.refresh_from_db()
        self.general_payment.refresh_from_db()
        self.person_bank.refresh_from_db()
        self.assertEqual(other.payment_id, self.general_payment.id)
        self.assertTrue(self.general_payment.is_active)
        self.assertTrue(self.person_bank.is_active)
        self.assert_invoice_is_direct_debit(other_invoice, other_payment)

    def test_invoice_skipped_for_pending_remittance_changes_when_returned_later(self):
        invoice, payment = self.create_invoice('REM', 'CONFIRMED', '1')
        remittance = PaymentRemittance.objects.create(token='REM-PEND', sent_at=None)
        remittance.payments.add(payment)
        self.old_return()
        self.old_return()
        self.post_return(self.motive)
        self.assert_switched()
        self.assert_invoice_is_direct_debit(invoice, payment)

        remittance.sent_at = date(2026, 9, 1)
        remittance.save()
        self.collect(payment)
        response = self.post_return(self.motive, payments=[payment])

        change, = response.json()['accumulated_returns_changes']
        self.assertFalse(change['contract_changed'])
        self.assertEqual(change['invoices'], ['FC/REM'])
        invoice.refresh_from_db()
        self.assertEqual(invoice.payment_type_token_final, 'BANK_PAYMENT')
        self.assertEqual(ContractDataChange.objects.filter(contract=self.contract).count(), 1)

    def test_invalid_account_motive_takes_precedence(self):
        self.old_return()
        self.old_return()

        response = self.post_return(self.invalid_motive)

        self.assertEqual(response.json()['accumulated_returns_changes'], [])
        data_change = ContractDataChange.objects.get(contract=self.contract)
        self.assertIsNone(data_change.origin)
        self.assertIsNotNone(invalid_account_payment_alert(self.fresh_contract()))
        self.assertIsNone(accumulated_returns_payment_alert(self.fresh_contract()))

    def test_invalid_account_receipt_and_other_motive_in_the_same_file(self):
        _, second_payment = self.collected_invoice('SECOND')
        self.old_return()
        client = APIClient()
        client.force_authenticate(self.user)

        response = self.post_mixed(client, [(self.payment, self.invalid_motive), (second_payment, self.motive)])

        self.assertEqual(response.status_code, 200)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.payment.type, self.bank_payment)
        self.assertEqual(ContractDataChange.objects.filter(contract=self.contract).count(), 1)

    def post_mixed(self, client, rows):
        data = {
            'payments_to_return': json.dumps([{
                'id': payment.id, 'skip_return': False, 'rjt_dt': '2026-09-09', 'motive_id': motive.id,
            } for payment, motive in rows]),
            'return_payments': '[]',
            'claim_payments': '[]',
            'return_date': '2026-09-09',
        }
        with mock.patch('billing.views.payment_view.invoice_return_charge'):
            return client.post(reverse('payment-manage-rejection-payments'), data, format='multipart')

    def test_disabled_or_invalid_config_does_nothing(self):
        self.old_return()
        self.old_return()
        cases = [
            (LIMIT_CONFIG_TOKEN, ''), (LIMIT_CONFIG_TOKEN, '0'), (LIMIT_CONFIG_TOKEN, 'tres'),
            (LIMIT_CONFIG_TOKEN, '-1'), (MONTHS_CONFIG_TOKEN, 'sis'), (MONTHS_CONFIG_TOKEN, '0'),
            (PAYMENT_TYPE_CONFIG_TOKEN, 'UNKNOWN'), (PAYMENT_TYPE_CONFIG_TOKEN, 'DIRECT_DEBIT'),
            (PAYMENT_TYPE_CONFIG_TOKEN, 'BANK_TRANSFER'),
        ]
        # Existeix, però no s'admet com a destí
        PaymentType.objects.create(token='BANK_TRANSFER', name='Transferència')
        for token, value in cases:
            with self.subTest(token=token, value=value):
                self.set_config(LIMIT_CONFIG_TOKEN, '3')
                self.set_config(MONTHS_CONFIG_TOKEN, '')
                self.set_config(PAYMENT_TYPE_CONFIG_TOKEN, '')
                self.set_config(token, value)
                self.collect(self.payment)

                response = self.post_return(self.motive)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['accumulated_returns_changes'], [])
                self.assert_direct_debit_kept()
                PaymentMovement.objects.filter(
                    payment=self.payment, current_status=self.payment_status['-2'],
                    movement_date=date(2026, 9, 9)).delete()

    def test_missing_config_does_nothing(self):
        ConfigProject.objects.filter(token=LIMIT_CONFIG_TOKEN).delete()
        self.old_return()
        self.old_return()

        self.post_return(self.motive)

        self.assert_direct_debit_kept()

    def test_configured_destination_type(self):
        self.set_config(PAYMENT_TYPE_CONFIG_TOKEN, 'CASH')
        self.old_return()
        self.old_return()

        self.post_return(self.motive)

        self.assert_switched(payment_type=self.cash)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.payment_type_token_final, 'CASH')
        self.assertEqual(accumulated_returns_payment_alert(self.fresh_contract())['payment_type'], self.cash.name)


class TestAccumulatedReturnsManual(AccumulatedReturnsBase):

    def pass_to_pending(self, invoice):
        client = APIClient()
        client.force_authenticate(self.user)
        return client.put(reverse('invoice-pass-to-pending', args=[invoice.id]), {
            'return_all': True, 'return_reason': self.motive.id, 'return_date': '2026-09-09',
        }, format='json')

    def test_manual_return_reaching_the_limit(self):
        pending, pending_payment = self.create_invoice('PEND', 'CONFIRMED', '1')
        self.old_return()
        self.old_return()

        response = self.pass_to_pending(self.invoice)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['accumulated_returns_changes'][0]['returns'], 3)
        self.assert_switched()
        self.assert_invoice_is_bank_payment(self.invoice, self.payment)
        self.assert_invoice_is_bank_payment(pending, pending_payment)

    def test_manual_return_below_the_limit(self):
        self.old_return()

        response = self.pass_to_pending(self.invoice)

        self.assertEqual(response.json()['accumulated_returns_changes'], [])
        self.assert_direct_debit_kept()


class TestAccumulatedReturnsAlerts(AccumulatedReturnsBase):

    def switch(self):
        self.old_return()
        self.old_return()
        self.post_return(self.motive)

    def test_contract_alert(self):
        self.switch()

        alert = accumulated_returns_payment_alert(self.fresh_contract())

        self.assertEqual(alert['payment_type'], self.bank_payment.name)
        self.assertEqual(alert['motive_token'], 'AM04')
        self.assertEqual(alert['previous_iban'], self.person_bank.iban)
        self.assertIsNone(invalid_account_payment_alert(self.fresh_contract()))
        for serializer_class in (ContractSerializer, PinnedContractSerializer):
            self.assertIn('accumulated_returns_payment_alert', serializer_class().fields)
            self.assertIsNotNone(serializer_class().get_accumulated_returns_payment_alert(self.fresh_contract()))

    def test_contract_alert_clears_with_another_payment(self):
        self.switch()
        self.contract.refresh_from_db()
        GeneralPayment.objects.filter(id=self.contract.payment_id).update(type=self.cash)

        self.assertIsNone(accumulated_returns_payment_alert(self.fresh_contract()))

    def test_no_alert_without_returns(self):
        self.assertIsNone(accumulated_returns_payment_alert(self.fresh_contract()))

    def test_invoice_alert(self):
        RejectMotive.objects.filter(id=self.motive.id).update(name='Fons insuficients')
        self.switch()
        self.invoice.refresh_from_db()

        alert = invoice_payment_method_alert(self.invoice)

        self.assertEqual(alert['reason'], LogInvoiceDataChange.AUTO_REASON_ACCUMULATED_RETURNS)
        self.assertEqual(alert['current_payment_type'], self.bank_payment.name)
        self.assertEqual(alert['motive_token'], 'AM04')
