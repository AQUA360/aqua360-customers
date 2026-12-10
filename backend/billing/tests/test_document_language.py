import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, override_settings
from django.utils import translation

from billing.views import contract_sepa_pdf_view, invoice_pdf_view, sepa_pdf_view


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


class InvoiceTemplateNameResolutionTests(SimpleTestCase):
    """`resolve_invoice_template_name` tria la variant per idioma i cau al base si no n'hi ha."""

    def _project(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        templates = Path(tmp.name) / "billing" / "templates"
        templates.mkdir(parents=True)
        for name in files:
            (templates / name).write_text("x", encoding="utf-8")
        return override_settings(BASE_DIR=tmp.name)

    def test_language_variant_is_chosen_with_temporary_templates(self):
        base = "invoice_template.html"
        with self._project([base, "invoice_template_es.html", "invoice_template_personalized_gl.html"]):
            self.assertEqual(invoice_pdf_view.resolve_invoice_template_name(base, "es"), "invoice_template_es.html")
            self.assertEqual(
                invoice_pdf_view.resolve_invoice_template_name(base, "gl"), "invoice_template_personalized_gl.html"
            )

    def test_language_without_variant_falls_back_to_the_base(self):
        base = "simplified_invoice_template.html"
        with self._project([base, "simplified_invoice_template_es.html"]):
            for language in ("ca", "en", "zz"):
                with self.subTest(language=language):
                    self.assertEqual(invoice_pdf_view.resolve_invoice_template_name(base, language), base)

    def test_stock_templates_resolve_to_the_base_in_every_language(self):
        # Les plantilles d'estoc no tenen variants per idioma
        for base in ("invoice_template.html", "invoice_request_template.html", "simplified_invoice_template.html"):
            for language in ("ca", "es", "gl", "en"):
                with self.subTest(base=base, language=language):
                    self.assertEqual(invoice_pdf_view.resolve_invoice_template_name(base, language), base)
