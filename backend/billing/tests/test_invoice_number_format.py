from datetime import date
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase

from billing.models import Invoice, InvoiceSequence, InvoiceSerie
from billing.utils.invoice_number_format import (
    InvoiceNumberFormatError, error_code, generate_formatted_serie_final, preview_number_format,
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

    def test_error_codes_are_constants_never_exception_text(self):
        for bad, expected in (('{FOO}{NUM}', 'unknown_variable'), ('{SERIE}', 'number_count'),
                              ('{NUM}{', 'braces'), ('{NUM:99}', 'number_width'), ('', 'empty')):
            with self.assertRaises(InvoiceNumberFormatError) as ctx:
                validate_number_format(bad)
            self.assertEqual(error_code(ctx.exception), expected)
        self.assertEqual(error_code(InvoiceNumberFormatError('qualsevol cosa')), 'invalid')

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

    def test_formatted_counter_skips_numbers_already_issued(self):
        serie = self.serie('{SERIE}/{ANY}/{NUM:3}')
        generate_formatted_serie_final(serie, self.invoice)  # comptador a 1
        # Números emesos per un altre camí (p. ex. abans d'esborrar o canviar el format)
        Invoice.objects.bulk_create([Invoice(serie_final='FC/2026/002'), Invoice(serie_final='FC/2026/003')])
        self.assertEqual(generate_formatted_serie_final(serie, self.invoice), 'FC/2026/004')

    def test_legacy_counter_skips_numbers_issued_with_a_format(self):
        # La sèrie va tenir un format propi (comptador a part) i després se n'ha esborrat.
        InvoiceSerie.objects.create(token='FC', name='FC')
        InvoiceSequence.objects.create(prefix='FC/202612', last_number=41)
        Invoice.objects.bulk_create([Invoice(serie_final='FC/202612/000042')])
        self.assertEqual(generate_serie_final('FC', '202612', invoice=self.invoice), 'FC/202612/000043')
        self.assertEqual(InvoiceSequence.objects.get(prefix='FC/202612').last_number, 43)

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


class TestCustomersAccountWritePermission(SimpleTestCase):
    """La numeració de les factures només la modifica el compte `customers`."""

    def _allowed(self, method, username, authenticated=True, superuser=False):
        from rest_framework.test import APIRequestFactory
        from billing.permissions import CustomersAccountWritePermission
        request = getattr(APIRequestFactory(), method.lower())('/x/')
        request.user = SimpleNamespace(username=username, is_authenticated=authenticated, is_superuser=superuser)
        return CustomersAccountWritePermission().has_permission(request, None)

    def test_reading_is_open(self):
        self.assertTrue(self._allowed('GET', 'maria'))

    def test_only_customers_account_can_write(self):
        for method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            self.assertTrue(self._allowed(method, 'customers'), method)
            self.assertFalse(self._allowed(method, 'maria'), method)
            self.assertFalse(self._allowed(method, 'maria', superuser=True), method)  # superusuari qualsevol: no
            self.assertFalse(self._allowed(method, 'customers', authenticated=False), method)

    def test_series_and_rule_viewsets_use_it_but_not_the_read_only_ones(self):
        from billing.permissions import CustomersAccountWritePermission
        from billing.views.invoice_serie_rule_view import InvoiceSerieRuleViewSet
        from billing.views.invoice_serie_view import InvoiceSerieViewSet
        for viewset in (InvoiceSerieViewSet, InvoiceSerieRuleViewSet):
            self.assertIn(CustomersAccountWritePermission, viewset.permission_classes)
