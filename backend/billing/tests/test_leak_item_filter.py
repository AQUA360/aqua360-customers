from types import SimpleNamespace

from django.test import SimpleTestCase

from billing.templatetags.billing_filters import is_leak_item


def _item(token, name="CÀNON INDUSTRIAL — PART VARIABLE"):
    quantity = SimpleNamespace(token=token)
    return {"name": name, "description": "", "line_item_type": SimpleNamespace(quantity=quantity)}


class IsLeakItemTests(SimpleTestCase):
    def test_leak_quantity_is_leak(self):
        self.assertTrue(is_leak_item(_item("diferencia_fuita")))

    def test_leak_and_consumption_quantity_is_not_leak(self):
        # És el consum total d'una línia variable normal, no una línia de fuita.
        self.assertFalse(is_leak_item(_item("diferencia_fuita_consum")))

    def test_consumption_quantity_is_not_leak(self):
        self.assertFalse(is_leak_item(_item("consum")))

    def test_leak_name_without_token_is_leak(self):
        self.assertTrue(is_leak_item(_item(None, name="CÀNON INDUSTRIAL — CONSUM FUITA")))
