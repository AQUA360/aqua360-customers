import shutil
import tempfile
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import translation
from rest_framework.test import APIClient

from billing.models import GeneralPaymentSepaDocument
from coredata.tests_support_i18n import (
    compile_locale_catalogs,
    extract_pdf_text,
    seed_document_data,
)

INVOICE_LABEL = {"ca": "Quantitat", "es": "Cantidad", "gl": "Cantidade", "en": "Quantity"}
SEPA_TITLE = {"ca": "Ordre de domiciliació SEPA", "es": "Orden de domiciliación SEPA", "gl": "Orde de domiciliación SEPA"}


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix="t3296-media-"))
class BillingDocumentLangEndpointsTests(TestCase):
    """`?lang=` als endpoints de factura i mandat SEPA."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        compile_locale_catalogs()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(settings.MEDIA_ROOT, ignore_errors=True)
        super().tearDownClass()

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_document_data(language="es")
        cls.user = get_user_model().objects.create_superuser("t3296-admin", password="not-used")

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _text_from_url(self, url):
        with default_storage.open(url.split("/media/", 1)[1], "rb") as stored:
            return extract_pdf_text(stored.read())

    # --- 5. GET /billing/download-invoice/<id>/
    def _download_invoice(self, **params):
        return self.client.get(reverse("download-invoice-pdf", args=[self.data["invoice"].id]), params)

    def test_download_invoice_with_other_lang_regenerates_without_saving(self):
        response = self._download_invoice(lang="gl")
        self.assertEqual(response.status_code, 200)
        self.assertIn(INVOICE_LABEL["gl"], self._text_from_url(response.json()["pdf_url"]))
        self.assertEqual(response["Content-Language"], "gl")
        self.assertIsNone(response.json()["document_id"])
        self.data["invoice"].refresh_from_db()
        self.assertIsNone(self.data["invoice"].invoice_file_id)

    def test_download_invoice_same_or_absent_lang_uses_default_flow(self):
        for params in ({}, {"lang": "es"}, {"lang": "ES"}):
            with self.subTest(params=params):
                with mock.patch(
                    "billing.views.invoice_pdf_view.generate_report_invoice_pdf",
                    return_value=("http://x/doc/", 7, None),
                ) as generate:
                    response = self._download_invoice(**params)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["document_id"], 7)
                self.assertNotIn("save_pdf", generate.call_args.kwargs)
                self.assertEqual(response["Content-Language"], "es")

    def test_download_invoice_invalid_lang_returns_400(self):
        self.assertEqual(self._download_invoice(lang="xx").status_code, 400)

    # --- 8. legacy OV
    def test_legacy_ov_invoice_pdf_lang(self):
        invoice = self.data["invoice"]
        url = reverse("billing-contract-invoice-ov-pdf", args=[self.data["contract"].token, invoice.token])
        self.assertEqual(self.client.get(url, {"lang": "xx"}).status_code, 400)
        response = self.client.get(url, {"lang": "gl"})
        self.assertEqual(response.status_code, 200)
        import base64

        self.assertIn(INVOICE_LABEL["gl"], extract_pdf_text(base64.b64decode(response.json())))
        invoice.refresh_from_db()
        self.assertIsNone(invoice.invoice_file_id)

    # --- 9. PDF temporal (esborrany)
    def test_temporary_pdf_uses_contract_language_even_if_active_language_differs(self):
        seen = {}

        def fake_generate(context, invoice, exploitation, temporary=False):
            seen["language"] = translation.get_language()

        url = reverse("invoice-generate-temporary-pdf", args=[self.data["invoice"].id])
        with mock.patch("billing.views.invoice_generate_temporary_pdf_view.generate", side_effect=fake_generate):
            with translation.override("en"):
                self.client.get(url)
                self.assertEqual(seen["language"], "es")  # el del contracte, no l'actiu
                self.client.get(url, {"lang": "gl"})
                self.assertEqual(seen["language"], "gl")
        self.assertEqual(self.client.get(url, {"lang": "xx"}).status_code, 400)

    # --- 13. POST /billing/contract/<id>/sepa/
    def _sepa(self, **params):
        url = reverse("billing-contract-sepa-pdf", args=[self.data["contract"].id])
        return self.client.post(url + "?" + "&".join(f"{k}={v}" for k, v in params.items()), {"direct_debit": "true"}, format="json")

    def test_contract_sepa_lang(self):
        response = self._sepa()
        self.assertEqual(response.status_code, 200)
        self.assertIn(SEPA_TITLE["es"], self._text_from_url(response.json()["pdf_url"]))
        saved = GeneralPaymentSepaDocument.objects.count()

        response = self._sepa(lang="gl")
        self.assertEqual(response.status_code, 200)
        self.assertIn(SEPA_TITLE["gl"], self._text_from_url(response.json()["pdf_url"]))
        self.assertIsNone(response.json()["sepa_document_id"])
        self.assertEqual(response["Content-Language"], "gl")
        # idioma diferent: no es desa cap document de mandat
        self.assertEqual(GeneralPaymentSepaDocument.objects.count(), saved)

        self.assertEqual(self._sepa(lang="xx").status_code, 400)

    # --- 14. POST /billing/sepa/download/<id>/
    def test_sepa_download_view_validates_lang_and_forces_language(self):
        from billing.views.sepa_pdf_view import SepaPDFDownloadViewSet

        seen = {}

        def fake_post(self_, request, id, contract_request):
            seen["language"] = translation.get_language()
            seen["contract_request"] = contract_request
            from django.http import JsonResponse

            return JsonResponse({})

        url = reverse("download-sepa-pdf", args=[1])
        body = {"value": "contract", "id": self.data["contract"].id}
        with mock.patch.object(SepaPDFDownloadViewSet, "_post", fake_post):
            self.client.post(url, body, format="json")
            self.assertEqual(seen["language"], "es")
            self.assertEqual(seen["contract_request"], self.data["contract"])
            self.client.post(url + "?lang=gl", body, format="json")
            self.assertEqual(seen["language"], "gl")
            self.assertEqual(self.client.post(url + "?lang=xx", body, format="json").status_code, 400)
            # el 404 quan el contracte no existeix es manté
            missing = {"value": "request", "id": 999999}
            self.assertEqual(self.client.post(url, missing, format="json").status_code, 404)
