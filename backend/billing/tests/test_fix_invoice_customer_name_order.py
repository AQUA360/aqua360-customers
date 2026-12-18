from types import SimpleNamespace

from django.test import SimpleTestCase

from billing.management.commands.fix_invoice_customer_name_order import corrected_name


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
