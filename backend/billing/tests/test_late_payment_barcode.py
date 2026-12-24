from datetime import date
from decimal import Decimal

from django.test import TestCase

from billing.models import Invoice, Payment, PaymentStatus
from billing.utils.late_payment_service import split_late_payment_surcharge
from billing.utils.barcode_service import (
    get_late_payment_barcode, get_late_payment_terms, refresh_late_payment_amount, refresh_late_payment_due_date,
    set_late_payment_fields,
)
from coredata.models import ConfigProject
from service.models import Company, CompanyBank


class TestLatePayment(TestCase):
    """Recàrrec per pagar fora del període voluntari: càlcul, columnes de la factura i segon codi."""

    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name='Empresa A', vat='B12345678')
        cls.bank = CompanyBank.objects.create(company=cls.company, iban='ES1100000000000000000001', barcode_suffix='502')

    def setUp(self):
        ConfigProject.objects.filter(token__in=['late_payment_surcharge_percent', 'late_payment_extra_days']).delete()

    def enable(self, percent='5', extra_days=None):
        ConfigProject.objects.create(token='late_payment_surcharge_percent', value=percent)
        if extra_days:
            ConfigProject.objects.create(token='late_payment_extra_days', value=extra_days)

    def invoice(self, **kwargs):
        values = dict(left_to_pay=Decimal('100.10'), due_date=date(2026, 1, 15), payment_type_token_final='BARCODE')
        values.update(kwargs)
        return Invoice(**values)

    def barcode_data(self, invoice):
        return {'company': self.company, 'company_bank': self.bank, 'reference': '123',
                'ident': '150126', 'total_final': invoice.left_to_pay}

    def test_terms_not_configured_or_zero(self):
        self.assertIsNone(get_late_payment_terms(Decimal('100'), date(2026, 1, 15)))
        self.enable('0')
        self.assertIsNone(get_late_payment_terms(Decimal('100'), date(2026, 1, 15)))

    def test_terms_amount_and_dates(self):
        self.enable()
        terms = get_late_payment_terms(Decimal('100.10'), date(2026, 1, 15))
        self.assertEqual(terms['surcharge'], Decimal('5.01'))
        self.assertEqual(terms['amount'], Decimal('105.11'))
        self.assertEqual(terms['valid_from'], date(2026, 1, 16))
        self.assertEqual(terms['limit_date'], date(2026, 2, 14))

    def test_extra_days_configurable(self):
        self.enable(extra_days='10')
        self.assertEqual(get_late_payment_terms(Decimal('100'), date(2026, 1, 15))['limit_date'], date(2026, 1, 25))

    def test_extra_days_invalid_falls_back_to_30(self):
        self.enable()
        for value in ('0', '-5', 'abc'):
            ConfigProject.objects.update_or_create(token='late_payment_extra_days', defaults={'value': value})
            self.assertEqual(get_late_payment_terms(Decimal('100'), date(2026, 1, 15))['limit_date'], date(2026, 2, 14))

    def test_refresh_amount_when_pending_changes(self):
        self.enable()
        invoice = self.invoice(left_to_pay=Decimal('80'))
        set_late_payment_fields(invoice)
        self.assertEqual(invoice.late_payment_amount, Decimal('84.00'))
        invoice.left_to_pay = Decimal('100')
        refresh_late_payment_amount(invoice)
        self.assertEqual(invoice.late_payment_amount, Decimal('105.00'))
        invoice.left_to_pay = Decimal('0')
        refresh_late_payment_amount(invoice)
        self.assertIsNone(invoice.late_payment_amount)
        self.assertEqual(invoice.late_payment_due_date, date(2026, 2, 14))
        invoice.left_to_pay = Decimal('50')
        refresh_late_payment_amount(invoice)
        self.assertEqual(invoice.late_payment_amount, Decimal('52.50'))

    def test_refresh_without_surcharge_does_nothing(self):
        invoice = self.invoice()
        refresh_late_payment_amount(invoice)
        self.assertIsNone(invoice.late_payment_amount)

    def test_refresh_due_date_follows_new_due_date(self):
        self.enable()
        invoice = self.invoice()
        set_late_payment_fields(invoice)
        invoice.due_date = date(2026, 3, 15)
        refresh_late_payment_due_date(invoice)
        self.assertEqual(invoice.late_payment_due_date, date(2026, 4, 14))
        self.assertEqual(invoice.late_payment_amount, Decimal('105.11'))

    def test_set_fields_stores_amount_and_date(self):
        self.enable()
        invoice = self.invoice()
        set_late_payment_fields(invoice)
        self.assertEqual(invoice.late_payment_amount, Decimal('105.11'))
        self.assertEqual(invoice.late_payment_due_date, date(2026, 2, 14))

    def test_set_fields_empty_when_not_applicable(self):
        self.enable()
        for invoice in (self.invoice(payment_type_token_final='DIRECT_DEBIT'),
                        self.invoice(payment_type_token_final='BANK_TRANSFER'),
                        self.invoice(left_to_pay=Decimal('0')),
                        self.invoice(due_date=None)):
            invoice.late_payment_amount = Decimal('1')
            set_late_payment_fields(invoice)
            self.assertIsNone(invoice.late_payment_amount)
            self.assertIsNone(invoice.late_payment_due_date)

    def test_stored_values_survive_a_config_change(self):
        self.enable('5')
        invoice = self.invoice()
        set_late_payment_fields(invoice)
        ConfigProject.objects.filter(token='late_payment_surcharge_percent').update(value='10')
        late = get_late_payment_barcode(self.barcode_data(invoice), invoice)
        self.assertEqual(late['amount'], Decimal('105.11'))

    def test_barcode_uses_stored_amount_and_limit_date(self):
        self.enable()
        invoice = self.invoice()
        set_late_payment_fields(invoice)
        late = get_late_payment_barcode(self.barcode_data(invoice), invoice)
        self.assertEqual(late['barcode_values']['ident'], '140226')
        self.assertEqual(late['valid_from'], date(2026, 1, 16))
        self.assertTrue(late['barcode'])

    def test_no_barcode_without_stored_fields(self):
        invoice = self.invoice()
        self.assertIsNone(get_late_payment_barcode(self.barcode_data(invoice), invoice))


class TestLatePaymentSplit(TestCase):
    """Cobrament amb el segon codi: el rebut original salda els 100 i el recàrrec va a un segon rebut."""

    def setUp(self):
        paid = PaymentStatus.objects.create(token='PAID_TEST', name='Pagat')
        ConfigProject.objects.create(token='payment_status_paid_token', value=paid.token)
        for token in ('invoice_status_cancelled_token', 'payment_status_piggy_token',
                      'payment_status_cancelled_token', 'payment_status_payoff_token'):
            ConfigProject.objects.create(token=token, value=f'{token}_TEST')
        pending = PaymentStatus.objects.create(token='PENDING_TEST', name='Pendent')
        ConfigProject.objects.create(token='payment_status_pending_token', value=pending.token)
        self.paid = paid
        self.invoice = Invoice.objects.create(
            token='F1', left_to_pay=Decimal('100.00'), total_final=Decimal('100.00'),
            late_payment_amount=Decimal('105.00'),
            late_payment_due_date=date(2026, 2, 14), due_date=date(2026, 1, 15),
        )
        self.payment = Payment.objects.create(
            token='F101', name='Factura F1', invoice=self.invoice, amount=Decimal('100.00'),
            due_date=date(2026, 1, 15), payment_type='Codi de barres', payment_type_token='BARCODE',
        )

    def split(self, amount, payment=None):
        return split_late_payment_surcharge(payment or self.payment, amount, date(2026, 1, 20))

    def test_creates_second_paid_payment_for_the_surcharge(self):
        surcharge = self.split('105.00')
        self.assertEqual(surcharge.amount, Decimal('5.00'))
        self.assertEqual(surcharge.status, self.paid)
        self.assertEqual(surcharge.invoice, self.invoice)
        self.assertEqual(surcharge.token, 'F101R')
        self.assertEqual(surcharge.payment_date, date(2026, 1, 20))
        self.assertEqual(Payment.objects.filter(invoice=self.invoice).count(), 2)

    def test_ordinary_amount_does_nothing(self):
        self.assertIsNone(self.split('100.00'))
        self.assertEqual(Payment.objects.filter(invoice=self.invoice).count(), 1)

    def test_other_amount_does_nothing(self):
        self.assertIsNone(self.split('103.00'))

    def test_without_late_payment_does_nothing(self):
        self.invoice.late_payment_amount = None
        self.invoice.save()
        self.payment.refresh_from_db()
        self.assertIsNone(self.split('105.00'))

    def test_creates_movement_and_status_log(self):
        surcharge = self.split('105.00')
        self.assertEqual(surcharge.movements.count(), 1)
        self.assertTrue(surcharge.movements.first().is_positive)

    def test_does_nothing_when_other_payments_are_pending(self):
        Payment.objects.create(token='F102', invoice=self.invoice, amount=Decimal('20.00'))
        self.assertIsNone(self.split('105.00'))

    def test_returned_surcharge_is_paid_again(self):
        surcharge = self.split('105.00')
        Payment.objects.filter(pk=surcharge.pk).update(status=PaymentStatus.objects.get(token='PENDING_TEST'))
        again = self.split('105.00')
        self.assertEqual(again.id, surcharge.id)
        self.assertEqual(Payment.objects.filter(invoice=self.invoice).count(), 2)

    def test_is_idempotent(self):
        self.assertIsNotNone(self.split('105.00'))
        self.assertIsNone(self.split('105.00'))
        self.assertEqual(Payment.objects.filter(invoice=self.invoice).count(), 2)
