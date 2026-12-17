import io
import xml.etree.ElementTree as ET
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from billing.utils.barcode_service import get_barcode_values
from coredata.utils.test_environment import (
    TEST_BIC, TEST_IBAN, TEST_BARCODE_TRANSMITTER, is_test_env, masked_account, masked_bank, masked_swift, neutralize_sepa_tree,
)
from coredata.utils.pdf_utils import stamp_test_document

SEPA_XML = (
    '<Document xmlns="urn:iso:std:iso:20022:tech:xsd:pain.008.001.02">'
    '<A><IBAN>ES1234567890123456789012</IBAN><BIC>ABCDESMMXXX</BIC></A>'
    '<B><IBAN>ES9999999999999999999999</IBAN></B></Document>'
)


class IsTestEnvTests(SimpleTestCase):
    @override_settings(ENV="test")
    def test_test(self):
        self.assertTrue(is_test_env())

    @override_settings(ENV=" TEST ")
    def test_ignores_case_and_spaces(self):
        self.assertTrue(is_test_env())

    def test_other_values_are_not_test(self):
        for value in ("", "prod", "staging", "local", None):
            with override_settings(ENV=value):
                self.assertFalse(is_test_env(), value)


class NeutralizeSepaTests(SimpleTestCase):
    @override_settings(ENV="test")
    def test_masks_accounts_in_test(self):
        root = neutralize_sepa_tree(ET.fromstring(SEPA_XML))
        ibans = [e.text for e in root.iter() if e.tag.endswith("IBAN")]
        self.assertEqual(ibans, [TEST_IBAN, TEST_IBAN])
        self.assertEqual([e.text for e in root.iter() if e.tag.endswith("BIC")], [TEST_BIC])

    @override_settings(ENV="prod")
    def test_untouched_outside_test(self):
        root = neutralize_sepa_tree(ET.fromstring(SEPA_XML))
        self.assertEqual(ET.tostring(root, encoding="unicode"), ET.tostring(ET.fromstring(SEPA_XML), encoding="unicode"))


class BarcodeTests(TestCase):
    def values(self):
        company = SimpleNamespace(vat="B12345678")
        return get_barcode_values({
            "company": company, "company_bank": None, "reference": "123", "ident": "1234567", "total_final": Decimal("10.50"),
        })

    @override_settings(ENV="test")
    def test_transmitter_masked_in_test(self):
        self.assertEqual(self.values()["transmitter"], TEST_BARCODE_TRANSMITTER)

    @override_settings(ENV="prod")
    def test_transmitter_real_outside_test(self):
        self.assertEqual(self.values()["transmitter"], "12345678")


class MailBlockTests(SimpleTestCase):
    args = (["a@example.com"], "Assumpte", "<p>x</p>", "from@example.com", [])

    @override_settings(ENV="test", TEST_EMAIL_RECIPIENT="")
    def test_no_mail_sent_in_test(self):
        from communication.utils import communication_service as cs
        with mock.patch.object(cs, "EmailMultiAlternatives") as email_cls:
            cs._send_via_smtp(*self.args, None, None)
            cs._send_via_msgraph(*self.args)
        email_cls.assert_not_called()

    @override_settings(ENV="prod")
    def test_mail_sent_outside_test(self):
        from communication.utils import communication_service as cs
        with mock.patch.object(cs, "EmailMultiAlternatives") as email_cls:
            cs._send_via_msgraph(*self.args)
        email_cls.return_value.send.assert_called_once()


class MaskedBankTests(SimpleTestCase):
    @override_settings(ENV="test")
    def test_object_is_copied_and_masked(self):
        bank = SimpleNamespace(iban="ES1111111111111111111111", swift="REALESMMXXX", name="x")
        masked = masked_bank(bank)
        self.assertEqual((masked.iban, masked.swift, masked.name), (TEST_IBAN, TEST_BIC, "x"))
        self.assertEqual(bank.iban, "ES1111111111111111111111")  # l'original no es toca

    @override_settings(ENV="test")
    def test_dict_masked_and_none_kept(self):
        self.assertEqual(masked_bank({"iban": "ES1", "swift": "B", "id": 1}), {"iban": TEST_IBAN, "swift": TEST_BIC, "id": 1})
        self.assertIsNone(masked_bank(None))
        self.assertEqual(masked_account("ES1"), TEST_IBAN)
        self.assertIsNone(masked_account(None))

    @override_settings(ENV="test")
    def test_swift_masked_with_bic(self):
        self.assertEqual(masked_swift("REALESMMXXX"), TEST_BIC)
        self.assertIsNone(masked_swift(None))

    @override_settings(ENV="prod")
    def test_untouched_outside_test(self):
        bank = SimpleNamespace(iban="ES1", swift="B")
        self.assertIs(masked_bank(bank), bank)
        self.assertEqual(masked_account("ES1"), "ES1")
        self.assertEqual(masked_swift("B"), "B")


class StampTests(SimpleTestCase):
    def pdf(self):
        import fitz
        doc = fitz.open()
        doc.new_page().insert_text((72, 100), "Factura")
        out = io.BytesIO(doc.tobytes())
        doc.close()
        return out

    def text(self, buf):
        import fitz
        doc = fitz.open(stream=buf.getvalue(), filetype="pdf")
        return "".join(page.get_text() for page in doc)

    @override_settings(ENV="test")
    def test_stamps_text_in_test(self):
        text = self.text(stamp_test_document(self.pdf()))
        self.assertIn("NO VALID PER AL PAGAMENT", text)
        self.assertIn("Factura", text)

    @override_settings(ENV="prod")
    def test_untouched_outside_test(self):
        buf = self.pdf()
        self.assertIs(stamp_test_document(buf), buf)


class SendTestEmailCommandTests(SimpleTestCase):
    @override_settings(ENV="test", TEST_EMAIL_RECIPIENT="")
    def test_command_blocked_in_test(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError
        with mock.patch("django.core.mail.EmailMessage.send") as send:
            with self.assertRaises(CommandError):
                call_command("send_test_email", "--to", "a@example.com")
        send.assert_not_called()
