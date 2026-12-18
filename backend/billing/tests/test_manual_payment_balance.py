from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from billing.models import Invoice, Payment, PaymentStatus
from billing.serializers.invoice_serializer import InvoiceFullSerializer, InvoiceMinimalSerializer
from billing.utils.payment_service import disconnect_payment_signals, reconnect_payment_signals
from contract.models import Contract, PaymentType, PiggyBank
from coredata.models import ConfigProject


INVOICE_CONFIG = {
    'joined_payment_status_paid_token': 'X_JOINED_PAYME',
    'invoice_status_cancelled_token': 'X_INVOICE_STAT',
    'joined_payment_status_cancelled_token': 'X_JOINED_PAYME',
    'invoice_status_paid_token': 'INV_PAID',
    'invoice_type_budget_token': 'BUDGET',
    'invoice_type_invoice_token': 'INVOICE',
    'debt_vulnerable_token': 'VULNERABLE',
}


class TestManualPaymentWithBalance(TestCase):
    """Pagar amb saldo un pagament positiu només és possible si el saldo cobreix
    tot l'import: mai es dona per pagat amb el moneder a 0."""

    def setUp(self):
        disconnect_payment_signals()
        self.addCleanup(reconnect_payment_signals)

        for config_token, value in {
            'contract_terminated_status': '0',
            'payment_status_paid_token': 'PAID',
            'payment_status_cancelled_token': 'CANCELLED',
            'payment_status_piggy_token': 'PIGGY',
            'payment_status_payoff_token': 'PAYOFF',
            'joined_payment_status_paid_token': 'JOINED_PAID',
            'invoice_status_payoff_token': 'INV_PAYOFF',
            **INVOICE_CONFIG,
        }.items():
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': value})
        self.pending = PaymentStatus.objects.create(token='PENDING', name='Pendent')
        PaymentStatus.objects.create(token='PAID', name='Pagat')
        PaymentStatus.objects.create(token='CANCELLED', name='Abonat')
        self.balance = PaymentType.objects.create(token='BALANCE', name='Saldo')

        self.piggy_bank = PiggyBank.objects.create(token='M-SALDO', amount=Decimal('33.34'))
        self.contract = Contract.objects.create(token='C-SALDO', piggy_bank=self.piggy_bank)
        self.invoice = Invoice.objects.create(
            token='F-SALDO', serie_final='FC/F-SALDO', contract=self.contract,
            total_final=Decimal('73.74'), left_to_pay=Decimal('73.74'))
        self.payment = Payment.objects.create(
            token='P-SALDO', amount=Decimal('73.74'), invoice=self.invoice, status=self.pending)

        user = get_user_model().objects.create_superuser(username='admin-saldo-manual', password='x')
        self.client = APIClient()
        self.client.force_authenticate(user)

    def pay(self, amount=None):
        data = {
            'id': self.payment.id, 'payment_date': '2026-12-09',
            'payment_method': self.balance.id,
        }
        if amount is not None:
            data['amount'] = amount
        return self.client.post(reverse('payment-manual-payment'), data, format='json')

    def test_saldo_insuficient_no_paga(self):
        response = self.pay()

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['error'], 'Insufficient balance.')
        self.piggy_bank.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.piggy_bank.amount, Decimal('33.34'))
        self.assertFalse(self.piggy_bank.movements.exists())
        self.assertEqual(self.payment.status, self.pending)
        self.assertIsNone(self.payment.payment_date)
        self.assertFalse(self.payment.movements.exists())

    def test_saldo_insuficient_amb_import_explicit_no_paga(self):
        self.assertEqual(self.pay('73.74').status_code, 400)

        self.piggy_bank.refresh_from_db()
        self.assertEqual(self.piggy_bank.amount, Decimal('33.34'))

    def test_sense_moneder_no_paga(self):
        self.contract.piggy_bank = None
        self.contract.save()

        response = self.pay()

        self.assertEqual(response.status_code, 400)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, self.pending)

    def test_saldo_suficient_paga_i_descompta(self):
        self.piggy_bank.amount = Decimal('100.00')
        self.piggy_bank.save()

        response = self.pay()

        self.assertEqual(response.status_code, 200)
        self.piggy_bank.refresh_from_db()
        self.assertEqual(self.piggy_bank.amount, Decimal('26.26'))
        self.assertEqual(self.piggy_bank.movements.count(), 1)

    def test_saldo_just_a_l_import_paga(self):
        self.piggy_bank.amount = Decimal('73.74')
        self.piggy_bank.save()

        self.assertEqual(self.pay().status_code, 200)

        self.piggy_bank.refresh_from_db()
        self.assertEqual(self.piggy_bank.amount, Decimal('0.00'))

    def test_pagament_ja_pagat_no_es_torna_a_cobrar(self):
        self.piggy_bank.amount = Decimal('100.00')
        self.piggy_bank.save()
        # Sense save(): així cap senyal de pagament no retoca l'estat «pagat».
        Payment.objects.filter(pk=self.payment.pk).update(status=PaymentStatus.objects.get(token='PAID'))

        response = self.pay()

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['code'], 'payment_already_settled')
        self.piggy_bank.refresh_from_db()
        self.assertEqual(self.piggy_bank.amount, Decimal('100.00'))
        self.assertFalse(self.piggy_bank.movements.exists())
        self.assertFalse(self.payment.movements.exists())


class TestInvoiceDetailBalance(TestCase):
    """El detall de la factura porta el saldo, igual que el llistat: el modal de
    pagament individual el necessita per oferir «Saldo»."""

    def setUp(self):
        disconnect_payment_signals()
        self.addCleanup(reconnect_payment_signals)
        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': '0'})
        self.contract = Contract.objects.create(
            token='C-DETALL', piggy_bank=PiggyBank.objects.create(token='M-DETALL', amount=Decimal('33.34')))
        self.invoice = Invoice.objects.create(token='F-DETALL', serie_final='FC/F-DETALL', contract=self.contract)

    def test_detall_declara_els_camps_de_saldo(self):
        fields = InvoiceFullSerializer().fields

        self.assertIn('contract_piggy_bank', fields)
        self.assertIn('person_piggy_bank', fields)

    def test_detall_porta_el_saldo_del_contracte(self):
        serializer = InvoiceFullSerializer()

        self.assertEqual(Decimal(str(serializer.get_contract_piggy_bank(self.invoice))), Decimal('33.34'))
        self.assertEqual(serializer.get_person_piggy_bank(self.invoice), 0)

    def test_detall_i_llistat_coincideixen(self):
        full, minimal = InvoiceFullSerializer(), InvoiceMinimalSerializer()

        self.assertEqual(
            full.get_contract_piggy_bank(self.invoice), minimal.get_contract_piggy_bank(self.invoice))
        self.assertEqual(
            full.get_person_piggy_bank(self.invoice), minimal.get_person_piggy_bank(self.invoice))

