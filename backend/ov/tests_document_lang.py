import base64
import io
import shutil
import tempfile
import zipfile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from coredata.tests_support_i18n import (
    compile_locale_catalogs,
    extract_pdf_text,
    seed_document_data,
)

CONTRACT_TITLE = {"ca": "CONTRACTE DE SUBMINISTRAMENT", "es": "CONTRATO DE SUMINISTRO", "gl": "CONTRATO DE SUBMINISTRACIÓN"}
INVOICE_LABEL = {"ca": "Quantitat", "es": "Cantidad", "gl": "Cantidade"}


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix="t3296-media-"))
class OVDocumentLangTests(TestCase):
    """`?lang=` als endpoints de documents de l'OV (contracte, factura i ZIP de factures)."""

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
        cls.user = get_user_model().objects.create_user("t3296-ov", password="not-used")
        cls.user.groups.add(Group.objects.get_or_create(name="ov")[0])

    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    # --- 3. PDF del contracte de la sol·licitud
    def _contract_pdf(self, **params):
        url = reverse("contract-request-pdf-ov", args=[self.data["contract_request"].token])
        return self.client.get(url, params)

    def test_contract_request_pdf_language_priority(self):
        response = self._contract_pdf()
        self.assertEqual(response.status_code, 200)
        self.assertIn(CONTRACT_TITLE["es"], extract_pdf_text(b"".join(response.streaming_content)))
        self.data["contract_request"].refresh_from_db()
        stored_name = self.data["contract_request"].contract_file_template.name
        self.assertTrue(stored_name)

        response = self._contract_pdf(lang="gl")
        self.assertEqual(response.status_code, 200)
        self.assertIn(CONTRACT_TITLE["gl"], extract_pdf_text(b"".join(response.streaming_content)))
        self.assertEqual(response["Content-Language"], "gl")
        # no s'ha sobreescrit el PDF desat
        self.data["contract_request"].refresh_from_db()
        self.assertEqual(self.data["contract_request"].contract_file_template.name, stored_name)

        # idioma igual al de la sol·licitud: es retorna el desat (en castellà)
        response = self._contract_pdf(lang="es")
        self.assertIn(CONTRACT_TITLE["es"], extract_pdf_text(b"".join(response.streaming_content)))

    def test_contract_request_pdf_invalid_lang_returns_400(self):
        for value in ("xx", ""):
            with self.subTest(value=value):
                self.assertEqual(self._contract_pdf(lang=value).status_code, 400)

    # --- 6. GET /ov/invoice-pdf/
    def _invoice_pdf(self, **params):
        query = {"contract_token": self.data["contract"].token, "invoice_token": self.data["invoice"].token, **params}
        return self.client.get(reverse("invoice-pdf-ov"), query)

    def test_invoice_pdf_language_priority(self):
        for params, expected in (({}, "es"), ({"lang": "gl"}, "gl"), ({"lang": "ca"}, "ca")):
            with self.subTest(params=params):
                response = self._invoice_pdf(**params)
                self.assertEqual(response.status_code, 200)
                text = extract_pdf_text(base64.b64decode(response.json()["pdf"]))
                self.assertIn(INVOICE_LABEL[expected], text)
                self.assertEqual(response["Content-Language"], expected)
        self.data["invoice"].refresh_from_db()
        self.assertIsNone(self.data["invoice"].invoice_file_id)

    def test_invoice_pdf_invalid_lang_returns_400(self):
        self.assertEqual(self._invoice_pdf(lang="xx").status_code, 400)

    # --- 7. POST /ov/invoices/download/
    def _batch(self, **params):
        query = {"contract_token": self.data["contract"].token, **params}
        return self.client.post(
            reverse("batch-invoice-download-ov") + "?" + "&".join(f"{k}={v}" for k, v in query.items()),
            {"invoice_tokens": [self.data["invoice"].token]},
            format="json",
        )

    def test_batch_download_applies_lang_to_every_invoice(self):
        response = self._batch(lang="gl")
        self.assertEqual(response.status_code, 200)
        archive = zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content)))
        text = extract_pdf_text(archive.read(archive.namelist()[0]))
        self.assertIn(INVOICE_LABEL["gl"], text)

    def test_batch_download_invalid_lang_returns_400(self):
        self.assertEqual(self._batch(lang="xx").status_code, 400)
