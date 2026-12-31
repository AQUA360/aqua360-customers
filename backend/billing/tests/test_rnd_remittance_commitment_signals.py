from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models.signals import post_save
from django.test import TestCase
from rest_framework.test import APIClient

from billing.models import (
    Invoice, InvoiceStatus, InvoiceType, JoinedPaymentStatus, Payment, PaymentRemittance,
)
from billing.signals import update_payment
from billing.tests.test_commitment_paid_payment_edit import CommitmentDepositPaymentCollectionTests as Base
from contract.models import PaymentType
from coredata.models import ConfigProject, Person

PAYMENT_TOKEN = '03000000001'


def update_payment_connected():
    return any(getattr(receiver, '__name__', '') == 'update_payment' for receiver in post_save._live_receivers(Payment)[0])


class CommitmentSignalsRndRemittanceTests(TestCase):
    """Retorn bancari i remeses amb pagaments de compromís: un error en cobrar-los no pot
    deixar la fila com a pagada ni els signals de pagament desconnectats."""

    collections = Base.collections
    assert_collected_once = Base.assert_collected_once

    @classmethod
    def setUpTestData(cls):
        Base.setUpTestData.__func__(cls)
        for token, name in (('DIRECT_DEBIT', 'Domiciliació'), ('BANK_TRANSFER', 'Transferència'), ('BANK_PAYMENT', 'Banc')):
            PaymentType.objects.get_or_create(token=token, defaults={'name': name})
        JoinedPaymentStatus.objects.create(token='JP_PAID', name='Pagat')
        for config_token, value in (
            ('joined_payment_status_paid_token', 'JP_PAID'),
            ('invoice_type_invoice_token', 'INV'),
            ('invoice_status_confirmed_token', 'IS_CONF'),
        ):
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': value})
        InvoiceType.objects.get_or_create(token='INV', defaults={'name': 'Factura'})
        InvoiceStatus.objects.get_or_create(token='IS_CONF', defaults={'name': 'Confirmada'})

    def setUp(self):
        Base.setUp(self)
        self.contract.holder = Person.objects.create(token='HOLDER1', name='Titular')
        self.contract.save()
        Payment.objects.filter(id=self.payment.id).update(token=PAYMENT_TOKEN)
        self.user = get_user_model().objects.create_superuser('rnd-user', 'rnd@example.com', 'pwd')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def put_bank_return(self, token=PAYMENT_TOKEN):
        line = [' '] * 100
        line[30:36] = '111126'
        line[36:48] = '000000010000'
        line[76:87] = token
        content = '\n'.join(['H' * 20, 'T' * 20, ''.join(line), 'S' * 20, 'F' * 20])
        upload = SimpleUploadedFile('retorn.txt', content.encode(), content_type='text/plain')
        return self.client.put('/billing/bank-return/', {'file': upload, 'is_saving': 'true'}, format='multipart')

    def assert_not_collected(self):
        self.payment.refresh_from_db()
        self.deposit.refresh_from_db()
        self.assertEqual(self.payment.status, self.payment_status['1'])
        self.assertEqual(self.deposit.remaining, Decimal('300.00'))
        self.assertFalse(self.collections().exists())

    def test_rnd_collects_a_commitment_payment(self):
        response = self.put_bank_return()

        self.assertEqual(response.status_code, 200)
        self.assert_collected_once()

    def test_rnd_failed_collection_does_not_show_the_row_as_paid(self):
        with mock.patch('billing.utils.commitment_deposit_service.wallet_payment_deposit_update', side_effect=RuntimeError('boom')):
            response = self.put_bank_return()

        self.assertEqual(response.status_code, 200)
        self.assert_not_collected()
        row = response.json()['data'][0]
        self.assertEqual(row['payment_id'], self.payment.id)
        self.assertFalse(row['is_paid'])
        self.assertEqual(row['status_name'], self.payment_status['1'].name)

    def test_remittance_error_before_saving_leaves_the_payment_signals_connected(self):
        invoice = Invoice.objects.bulk_create([Invoice()])[0]
        invoice_payment = Payment.objects.create(
            token='INVP0001', invoice=invoice, amount=Decimal('10.00'), status=self.payment_status['1'],
            payment_type='Targeta', payment_type_token='CARD')
        remittance = PaymentRemittance.objects.create()
        remittance.payments.add(invoice_payment)
        self.assertTrue(update_payment_connected())

        from billing.tasks import send_payment_remittances
        with mock.patch('billing.tasks.log_invoice_data_change', side_effect=RuntimeError('boom')):
            send_payment_remittances([remittance.id], None)

        self.assertTrue(update_payment_connected())
        self.assertEqual(Payment.objects.get(id=invoice_payment.id).status, self.payment_status['1'])

    def test_rnd_invoice_payment_row_is_not_reread_after_a_failure(self):
        # Pagament amb factura (branca per token sense prefix 1/2/3/5): si falla l'actualització de factures
        # després de desar-lo, la fila no es rellegeix i no apareix com a pagament ja cobrat (is_paid),
        # que habilitaria l'abonament a saldo reservat als possibles duplicats.
        for name in (
            'invoice_status_cancelled_token', 'invoice_status_commitment_token', 'invoice_status_dropped_token',
            'invoice_status_endowment_token', 'invoice_status_expired_token', 'invoice_status_irrecoverable_token',
            'invoice_status_paid_token', 'invoice_status_part_irrecoverable_token', 'invoice_status_payoff_token',
            'invoice_status_pending_token', 'invoice_status_sent_token',
        ):
            ConfigProject.objects.update_or_create(token=name, defaults={'value': name})
            InvoiceStatus.objects.get_or_create(token=name, defaults={'name': name})
        ConfigProject.objects.update_or_create(token='bail_status_returned_token', defaults={'value': 'BAIL_RET'})
        invoice = Invoice.objects.bulk_create([Invoice(
            token='04000000001', type_final='INV', status=InvoiceStatus.objects.get(token='IS_CONF'),
            total_final=Decimal('100.00'))])[0]
        invoice_payment = Payment.objects.create(
            token='INVP0002', invoice=invoice, amount=Decimal('100.00'), status=self.payment_status['1'],
            payment_type='Targeta', payment_type_token='CARD')
        Payment.objects.filter(id=self.payment.id).update(token='ALTRE0000001')

        with mock.patch('billing.views.bank_rnd_view.Invoice.objects.bulk_update', side_effect=RuntimeError('boom')):
            response = self.put_bank_return(token='04000000001')

        self.assertEqual(response.status_code, 200)
        row = response.json()['data'][0]
        self.assertEqual(row['payment_id'], invoice_payment.id)
        self.assertFalse(row['is_paid'])
