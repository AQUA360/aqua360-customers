from datetime import date
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase

from billing.models import Invoice, InvoiceSequence, InvoiceSerie
from billing.utils.invoice_number_format import (
    InvoiceNumberFormatError, generate_formatted_serie_final, preview_number_format,
    validate_number_format,
)
from billing.utils.invoice_service import generate_serie_final


class TestNumberFormatValidation(SimpleTestCase):
    def test_free_separators_are_kept(self):
        self.assertEqual(preview_number_format('{SERIE}-{ANY}.{NUM:4}'), 'FC-2026.0123')
        self.assertEqual(preview_number_format('{SERIE}{ANY2}{NUM}'), 'FC26000123')
        self.assertEqual(preview_number_format('F {NUM:3} / {MES}'), 'F 123 / 12')

    def test_needs_exactly_one_number(self):
        for bad in ('{SERIE}/{ANY}', '{NUM}{NUM}', ''):
            with self.assertRaises(InvoiceNumberFormatError):
                validate_number_format(bad)

    def test_rejects_unknown_variable_bad_braces_and_width(self):
        for bad in ('{FOO}{NUM}', '{NUM}{', '}{NUM}', '{NUM:0}', '{NUM:99}', '{ANY:4}{NUM}'):
            with self.assertRaises(InvoiceNumberFormatError, msg=bad):
                validate_number_format(bad)

    def test_too_long(self):
        with self.assertRaises(InvoiceNumberFormatError):
            validate_number_format('x' * 100 + '{NUM}')


class TestGenerateFormattedSerieFinal(TestCase):
    def setUp(self):
        self.invoice = SimpleNamespace(
            issue_date=date(2026, 12, 17), type=SimpleNamespace(token='INV', pk=1),
            origin=SimpleNamespace(token='READ', pk=2), exploitation=None, company=None, category=None)

    def serie(self, number_format, token='FC'):
        return InvoiceSerie.objects.create(token=token, name=token, number_format=number_format)

    def test_counter_increments(self):
        serie = self.serie('{SERIE}/{ANY}/{NUM:6}')
        self.assertEqual(generate_formatted_serie_final(serie, self.invoice), 'FC/2026/000001')
        self.assertEqual(generate_formatted_serie_final(serie, self.invoice), 'FC/2026/000002')

    def test_resets_only_with_the_date_variables_of_the_format(self):
        yearly = self.serie('{SERIE}/{ANY}/{NUM}', 'FA')
        continuous = self.serie('{SERIE}-{NUM}', 'FB')
        generate_formatted_serie_final(yearly, self.invoice)
        generate_formatted_serie_final(continuous, self.invoice)
        next_year = SimpleNamespace(**{**self.invoice.__dict__, 'issue_date': date(2027, 1, 2)})
        self.assertEqual(generate_formatted_serie_final(yearly, next_year), 'FA/2027/000001')
        self.assertEqual(generate_formatted_serie_final(continuous, next_year), 'FB-000002')

    def test_origin_and_type_variables_split_counters(self):
        serie = self.serie('{ORIGEN}{TIPUS}{NUM:3}')
        other = SimpleNamespace(**{**self.invoice.__dict__, 'origin': SimpleNamespace(token='REG', pk=3)})
        self.assertEqual(generate_formatted_serie_final(serie, self.invoice), 'READINV001')
        self.assertEqual(generate_formatted_serie_final(serie, other), 'REGINV001')
        self.assertEqual(generate_formatted_serie_final(serie, self.invoice), 'READINV002')

    def test_continues_after_existing_invoices(self):
        serie = self.serie('{SERIE}/{NUM:4}/{ANY}')
        # bulk_create: sense les senyals de post_save d'Invoice
        Invoice.objects.bulk_create([
            Invoice(serie_final='FC/0041/2026'),
            Invoice(serie_final='FC/0007/2026'),
            Invoice(serie_final='FC/9999/2025'),
        ])
        self.assertEqual(generate_formatted_serie_final(serie, self.invoice), 'FC/0042/2026')

    def test_generate_serie_final_uses_format_only_when_configured(self):
        self.serie('{SERIE}.{NUM:2}', 'FZ')
        self.assertEqual(generate_serie_final('FZ', '202612', invoice=self.invoice), 'FZ.01')
        InvoiceSerie.objects.create(token='FY', name='FY')
        self.assertEqual(generate_serie_final('FY', '202612', invoice=self.invoice), 'FY/202612/000001')
        self.assertTrue(InvoiceSequence.objects.filter(prefix='FY/202612').exists())


class TestSerieSerializerNumberFormat(TestCase):
    def test_valid_empty_and_invalid_formats(self):
        from billing.serializers.value_objects_serializer import InvoiceSerieSerializer
        ok = InvoiceSerieSerializer(data={'token': 'X1', 'name': 'X1', 'number_format': '{SERIE} {ANY}-{NUM:5}'})
        self.assertTrue(ok.is_valid(), ok.errors)
        empty = InvoiceSerieSerializer(data={'token': 'X2', 'name': 'X2', 'number_format': ''})
        self.assertTrue(empty.is_valid(), empty.errors)
        self.assertIsNone(empty.validated_data['number_format'])
        bad = InvoiceSerieSerializer(data={'token': 'X3', 'name': 'X3', 'number_format': '{SERIE}/{ANY}'})
        self.assertFalse(bad.is_valid())
        self.assertIn('number_format', bad.errors)
