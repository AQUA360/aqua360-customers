import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from contract.models import ContractUseType
from contract.models import ContractRequestType
from contract.utils.contract_pdf_service import contract_change_use_type_communication_pdf
from coredata.tests_support_i18n import (
    extract_pdf_text,
    language_marker_templates,
    marker,
    seed_document_data,
    temporary_templates,
)
from django.urls import reverse
from django.utils import translation

CONTRACT_TEMPLATE = "contract_template.html"
TERMINATION_TEMPLATE = "contract_termination_template.html"
USE_CHANGE_TEMPLATE = "contract_use_change_template.html"
CONTRACT_TITLE = {code: marker(CONTRACT_TEMPLATE, code) for code in ("es", "gl")}
# El català és el text de la plantilla d'estoc (no té variant)
TERMINATION_TITLE = {
    "ca": "DOCUMENT DE BAIXA DE CONTRACTE",
    "es": marker(TERMINATION_TEMPLATE, "es"),
    "gl": marker(TERMINATION_TEMPLATE, "gl"),
}


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix="t3296-media-"))
class ContractDocumentLangEndpointsTests(TestCase):
    """`?lang=` als endpoints que generen el contracte, el canvi d'ús i la baixa."""

    @classmethod
    def tearDownClass(cls):
        from django.conf import settings

        shutil.rmtree(settings.MEDIA_ROOT, ignore_errors=True)
        super().tearDownClass()

    @classmethod
    def setUpTestData(cls):
        cls.data = seed_document_data(language="es")
        cls.user = get_user_model().objects.create_superuser("t3296-admin", password="not-used")

    def setUp(self):
        # Variants per idioma de prova (temporals): les d'estoc no en tenen
        stack = temporary_templates(
            language_marker_templates(CONTRACT_TEMPLATE, TERMINATION_TEMPLATE, USE_CHANGE_TEMPLATE)
        )
        stack.__enter__()
        self.addCleanup(stack.__exit__, None, None, None)
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _pdf_text_from_url(self, response):
        from django.core.files.storage import default_storage

        url = response.json()["pdf_url"]
        path = url.split("/media/", 1)[1]
        with default_storage.open(path, "rb") as stored:
            return extract_pdf_text(stored.read())

    # --- 1. GET /contract/download/<id>/
    def _download(self, **params):
        request_id = self.data["contract_request"].id
        return self.client.get(reverse("download-contract-pdf", args=[request_id]), params)

    def test_download_without_lang_uses_request_language_and_saves(self):
        response = self._download()
        self.assertEqual(response.status_code, 200)
        self.assertIn(CONTRACT_TITLE["es"], self._pdf_text_from_url(response))
        self.assertEqual(response["Content-Language"], "es")
        self.data["contract_request"].refresh_from_db()
        self.assertTrue(self.data["contract_request"].contract_file_template)

    def test_download_with_other_lang_regenerates_without_saving(self):
        response = self._download(lang="gl")
        self.assertEqual(response.status_code, 200)
        text = self._pdf_text_from_url(response)
        self.assertIn(CONTRACT_TITLE["gl"], text)
        self.assertEqual(response["Content-Language"], "gl")
        self.data["contract_request"].refresh_from_db()
        self.assertFalse(self.data["contract_request"].contract_file_template)

    def test_download_with_same_lang_keeps_current_behaviour(self):
        response = self._download(lang="es-ES")
        self.assertEqual(response.status_code, 200)
        self.data["contract_request"].refresh_from_db()
        self.assertTrue(self.data["contract_request"].contract_file_template)

    def test_download_with_invalid_lang_returns_400(self):
        for value in ("xx", ""):
            with self.subTest(value=value):
                response = self._download(lang=value)
                self.assertEqual(response.status_code, 400)
                self.assertIn("Unsupported language.", str(response.json()))

    # --- 2. canvi d'ús (servei, amb idioma imposat)
    def test_use_change_pdf_honours_forced_language_and_translated_variant(self):
        from coredata.utils.template_utils import forced_document_language

        use_type = ContractUseType.objects.create(name="Us prova")
        contract_type = ContractRequestType.objects.create(token="t3296", name="Tipus prova")
        contract = self.data["contract"]
        # Empresa sense logo: el fallback de logo re-serialitza `company` i no ha de perdre el text legal traduït
        with translation.override("en"):
            pdf, _ = contract_change_use_type_communication_pdf(contract.id, use_type.id, contract_type.id)
        text = extract_pdf_text(pdf)
        self.assertIn(marker(USE_CHANGE_TEMPLATE, "es"), text)  # idioma del contracte, no l'actiu
        with forced_document_language("gl"):
            pdf, _ = contract_change_use_type_communication_pdf(contract.id, use_type.id, contract_type.id)
        text = extract_pdf_text(pdf)
        self.assertIn(marker(USE_CHANGE_TEMPLATE, "gl"), text)

    def test_communication_pdf_endpoint_validates_lang(self):
        url = reverse("contract-get-use-type-change-communication-pdf", args=[self.data["contract"].id])
        self.assertEqual(self.client.get(url, {"lang": "xx"}).status_code, 400)

    # --- 4. baixa
    def _termination(self, **params):
        url = f"/contract/contract-termination-request/{self.data['termination'].id}/download/"
        return self.client.get(url, params)

    def test_termination_download_language(self):
        for params, expected in (({}, "es"), ({"lang": "gl"}, "gl"), ({"lang": "ca"}, "ca")):
            with self.subTest(params=params):
                response = self._termination(**params)
                self.assertEqual(response.status_code, 200)
                self.assertIn(TERMINATION_TITLE[expected], self._pdf_text_from_url(response))

    def test_termination_download_invalid_lang_returns_400(self):
        self.assertEqual(self._termination(lang="xx").status_code, 400)
