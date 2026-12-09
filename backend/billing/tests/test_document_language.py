from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.conf import settings
from django.template.loader import get_template, render_to_string
from django.test import SimpleTestCase
from django.utils import translation

from billing.views import contract_sepa_pdf_view, invoice_pdf_view, sepa_pdf_view
from coredata.tests_support_i18n import (
    compile_locale_catalogs,
    minimal_document_context,
)

EXPECTED = {
    "invoice_template.html": {
        "ca": "Resum factura",
        "es": "Resumen factura",
        "gl": "Resumo factura",
        "en": "Invoice summary",
    },
    "invoice_request_template.html": {
        "ca": "Quantitat",
        "es": "Cantidad",
        "gl": "Cantidade",
        "en": "Quantity",
    },
    "simplified_invoice_template.html": {
        "ca": "<title>Factura d'aigua</title>",
        "es": "<title>Factura de agua</title>",
        "gl": "<title>Factura de auga</title>",
        "en": "<title>Water invoice</title>",
    },
    "sepa_template.html": {
        "ca": "Ordre de domiciliació SEPA",
        "es": "Orden de domiciliación SEPA",
        "gl": "Orde de domiciliación SEPA",
        "en": "SEPA Direct Debit Mandate",
    },
}


class BillingDocumentTemplatesLanguageTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        compile_locale_catalogs()

    def _render(self, template, language):
        with translation.override(language):
            return render_to_string(template, minimal_document_context())

    def test_each_template_renders_in_the_document_language(self):
        for template, texts in EXPECTED.items():
            for language, text in texts.items():
                with self.subTest(template=template, language=language):
                    self.assertIn(text, self._render(template, language))

    def test_catalan_is_not_translated_into_other_languages(self):
        for template, texts in EXPECTED.items():
            with self.subTest(template=template):
                catalan = self._render(template, "ca")
                for language in ("es", "gl"):
                    self.assertNotIn(texts[language], catalan)

    def test_invoice_footer_labels_are_translated(self):
        spanish = self._render("invoice_template.html", "es")
        self.assertIn("DATOS DE PAGO", spanish)
        self.assertIn("INFORMACIÓN AL CLIENTE", spanish)
        galician = self._render("invoice_template.html", "gl")
        self.assertIn("DATOS DE PAGAMENTO", galician)
        catalan = self._render("invoice_template.html", "ca")
        self.assertIn("DADES DE PAGAMENT", catalan)
        self.assertIn("INFORMACIÓ AL CLIENT", catalan)

    def test_sepa_template_in_use_is_the_translated_one(self):
        # `sepa_template.html` existeix a coredata/templates i a billing/templates;
        # guanya la de coredata (ordre d'INSTALLED_APPS). Les dues estan traduïdes.
        origin = Path(get_template("sepa_template.html").origin.name)
        self.assertEqual(origin.parts[-3:], ("coredata", "templates", "sepa_template.html"))
        for app in ("coredata", "billing"):
            content = (Path(settings.BASE_DIR) / app / "templates" / "sepa_template.html").read_text(
                encoding="utf-8"
            )
            self.assertIn('{% trans "Ordre de domiciliació SEPA" %}', content)
            self.assertNotIn("{% language 'ca' %}", content)

    def test_sepa_english_part_is_kept_in_every_language(self):
        for language in ("ca", "es", "gl", "en"):
            with self.subTest(language=language):
                rendered = self._render("sepa_template.html", language)
                self.assertIn("Creditor identifier", rendered)
                self.assertIn("Debtor signature", rendered)


class BillingDocumentLanguageActivationTests(SimpleTestCase):
    def _capture(self, target, call):
        seen = {}

        def fake(*args, **kwargs):
            seen["language"] = translation.get_language()
            return None

        with translation.override("ca"):
            with mock.patch(target, side_effect=fake):
                call()
        return seen.get("language")

    def test_invoice_document_language_follows_contract_priority(self):
        invoice = SimpleNamespace(
            connection_request=None,
            contract=SimpleNamespace(language="gl"),
            contract_request=SimpleNamespace(language="es"),
            contract_termination=None,
        )
        self.assertEqual(invoice_pdf_view.get_invoice_document_language(invoice), "gl")
        invoice = SimpleNamespace(
            connection_request=None,
            contract=None,
            contract_request=None,
            contract_termination=SimpleNamespace(contract=SimpleNamespace(language="es")),
        )
        self.assertEqual(invoice_pdf_view.get_invoice_document_language(invoice), "es")
        invoice = SimpleNamespace(
            connection_request=None, contract=None, contract_request=None, contract_termination=None
        )
        self.assertIsNone(invoice_pdf_view.get_invoice_document_language(invoice))

    def test_invoice_pdf_is_generated_in_contract_language(self):
        for language in ("es", "gl", "ca"):
            with self.subTest(language=language):
                invoice = SimpleNamespace(
                    connection_request=None,
                    contract=SimpleNamespace(language=language),
                    contract_request=None,
                    contract_termination=None,
                )
                seen = self._capture(
                    "billing.views.invoice_pdf_view._generate_report_invoice_pdf",
                    lambda: invoice_pdf_view.generate_report_invoice_pdf(invoice),
                )
                self.assertEqual(seen, language)

    def test_contract_sepa_pdf_is_generated_in_contract_language(self):
        for language in ("es", "gl", "ca"):
            with self.subTest(language=language):
                contract = SimpleNamespace(language=language)
                seen = self._capture(
                    "billing.views.contract_sepa_pdf_view._render_contract_sepa_pdf",
                    lambda: contract_sepa_pdf_view.render_contract_sepa_pdf(contract, {}),
                )
                self.assertEqual(seen, language)

    def test_sepa_download_view_uses_request_language(self):
        request = SimpleNamespace(data={"value": "request", "id": 1}, query_params={})
        contract_request = SimpleNamespace(language="gl")
        seen = {}

        def fake_post(self_, request, id, contract_request):
            seen["language"] = translation.get_language()

        with mock.patch.object(sepa_pdf_view, "get_object_or_404", return_value=contract_request):
            with translation.override("ca"):
                with mock.patch.object(sepa_pdf_view.SepaPDFDownloadViewSet, "_post", fake_post):
                    sepa_pdf_view.SepaPDFDownloadViewSet().post(request, 1)
        self.assertEqual(seen["language"], "gl")
