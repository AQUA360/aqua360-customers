from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from billing.management.commands.fix_invoice_customer_name_order import corrected_name
from billing.models import Invoice, Payment
from coredata.models import Person


class CorrectedNameTests(SimpleTestCase):
    def setUp(self):
        self.person = SimpleNamespace(name='Anna', surname='Serra Pla')

    def test_swapped_order_is_fixed(self):
        self.assertEqual(corrected_name('Serra Pla Anna', self.person), 'Anna Serra Pla')

    def test_uppercase_is_kept(self):
        self.assertEqual(corrected_name('SERRA PLA ANNA', self.person), 'ANNA SERRA PLA')

    def test_accents_and_spaces_are_ignored_when_matching(self):
        person = SimpleNamespace(name='Ángel', surname='Pla')
        self.assertEqual(corrected_name('PLA  ANGEL', person), 'ÁNGEL PLA')

    def test_already_correct_is_untouched(self):
        self.assertIsNone(corrected_name('Anna Serra Pla', self.person))

    def test_different_name_is_untouched(self):
        self.assertIsNone(corrected_name('Un altre titular', self.person))

    def test_person_without_surname_is_untouched(self):
        self.assertIsNone(corrected_name('Anna', SimpleNamespace(name='Anna', surname=None)))


class FixInvoiceCustomerNameOrderCommandTests(TestCase):
    def setUp(self):
        self.person = Person.objects.create(token='P-1', name='Anna', surname='Serra Pla')
        names = {'customer_token_final': 'P-1', 'customer_final': 'Serra Pla Anna'}
        self.invoice = Invoice(token='F-1', **names)
        self.payment = Payment(token='C-1', invoice=self.invoice, **names)
        Invoice.objects.bulk_create([self.invoice])
        Payment.objects.bulk_create([self.payment])

    def _names(self):
        self.invoice.refresh_from_db()
        self.payment.refresh_from_db()
        return self.invoice.customer_final, self.payment.customer_final

    def test_dry_run_changes_nothing(self):
        call_command('fix_invoice_customer_name_order', '--dry-run', stdout=StringIO())
        self.assertEqual(self._names(), ('Serra Pla Anna', 'Serra Pla Anna'))

    def test_fixes_names_without_firing_signals(self):
        with patch.object(Invoice, 'save') as invoice_save, patch.object(Payment, 'save') as payment_save:
            call_command('fix_invoice_customer_name_order', stdout=StringIO())
        invoice_save.assert_not_called()
        payment_save.assert_not_called()
        self.assertEqual(self._names(), ('Anna Serra Pla', 'Anna Serra Pla'))
