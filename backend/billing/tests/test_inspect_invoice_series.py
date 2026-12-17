import json
from datetime import date
from io import StringIO

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from billing.management.commands.inspect_invoice_series import (
    describe_sequence_prefix, infer_number_format, mask_of,
)
from billing.models import Invoice, InvoiceSequence, InvoiceSerie


class TestInferNumberFormat(SimpleTestCase):
    def test_default_format(self):
        self.assertEqual(infer_number_format('FC/202612/000123', 'FC', date(2026, 12, 17)),
                         '{SERIE}/{ANY}{MES}/{NUM:6}')

    def test_free_separators_and_two_digit_year(self):
        self.assertEqual(infer_number_format('F-26.00045', 'F', date(2026, 3, 1)), '{SERIE}-{ANY2}.{NUM:5}')

    def test_serie_token_with_digits(self):
        self.assertEqual(infer_number_format('F1/2026/0007', 'F1', date(2026, 5, 2)), '{SERIE}/{ANY}/{NUM:4}')

    def test_only_a_number(self):
        self.assertEqual(infer_number_format('12345678', None, date(2026, 5, 2)), '{NUM:8}')

    def test_numeric_only_number_is_all_sequential(self):
        # Sense separadors no es pot saber quines xifres són any/categoria: tot és el número.
        self.assertEqual(infer_number_format('22612345', None, date(2027, 5, 2)), '{NUM:8}')

    def test_unknown_digit_groups_stay_literal(self):
        self.assertEqual(infer_number_format('A7-00012', None, date(2027, 5, 2)), 'A7-{NUM:5}')

    def test_mask_and_prefix(self):
        self.assertEqual(mask_of('FC/202612/000123'), 'FC/999999/999999')
        self.assertEqual(describe_sequence_prefix('FC/202612'), ('FC', 'mensual (AAAAMM)', False))
        self.assertEqual(describe_sequence_prefix('FC/2026/F'), ('FC', 'anual (AAAA)', True))


class TestInspectCommand(TestCase):
    def test_report_is_read_only_and_masks_numbers(self):
        InvoiceSerie.objects.create(token='FC', name='Ordinària')
        InvoiceSequence.objects.create(prefix='FC/202612', last_number=2)
        Invoice.objects.bulk_create([
            Invoice(serie_final='FC/202612/000001', serie_token_final='FC', issue_date=date(2026, 12, 1)),
            Invoice(serie_final='FC/202612/000002', serie_token_final='FC', issue_date=date(2026, 12, 2)),
        ])
        before = (Invoice.objects.count(), InvoiceSequence.objects.count(), InvoiceSerie.objects.count())
        out = StringIO()
        call_command('inspect_invoice_series', stdout=out)
        data = json.loads(out.getvalue())
        self.assertEqual(before, (Invoice.objects.count(), InvoiceSequence.objects.count(), InvoiceSerie.objects.count()))
        self.assertEqual(data['formats_by_serie']['FC'][0]['format'], '{SERIE}/{ANY}{MES}/{NUM:6}')
        self.assertEqual(data['suggestion']['number_format_by_serie']['FC'], '{SERIE}/{ANY}{MES}/{NUM:6}')
        self.assertEqual(data['counters']['FC']['scopes'], {'mensual (AAAAMM)': 1})
        self.assertNotIn('000001', out.getvalue())
        with_examples = StringIO()
        call_command('inspect_invoice_series', '--examples', stdout=with_examples)
        self.assertIn('FC/202612/00000', with_examples.getvalue())
        call_command('inspect_invoice_series', '--format', 'text', stdout=StringIO())
