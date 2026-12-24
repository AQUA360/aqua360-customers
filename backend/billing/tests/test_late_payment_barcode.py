from datetime import date
from decimal import Decimal

from django.test import TestCase

from billing.models import Invoice
from billing.utils.barcode_service import get_late_payment_barcode, get_late_payment_terms, set_late_payment_fields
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

    def test_set_fields_stores_percent_amount_and_date(self):
        self.enable()
        invoice = self.invoice()
        set_late_payment_fields(invoice)
        self.assertEqual(invoice.late_payment_percent, Decimal('5'))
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
        self.assertEqual(late['percent'], Decimal('5'))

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
