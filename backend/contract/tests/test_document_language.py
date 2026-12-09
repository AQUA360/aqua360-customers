from types import SimpleNamespace
from unittest import mock

from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.utils import translation

from contract.utils import contract_pdf_service, contract_termination_service
from coredata.tests_support_i18n import (
    compile_locale_catalogs,
    minimal_document_context,
)

# (plantilla, text per idioma). Els de `ca` són els literals de sempre.
EXPECTED = {
    "contract_template.html": {
        "ca": "CONTRACTE DE SUBMINISTRAMENT",
        "es": "CONTRATO DE SUMINISTRO",
        "gl": "CONTRATO DE SUBMINISTRACIÓN",
        "en": "SUPPLY CONTRACT",
    },
    "contract_termination_template.html": {
        "ca": "DOCUMENT DE BAIXA DE CONTRACTE",
        "es": "DOCUMENTO DE BAJA DE CONTRATO",
        "gl": "DOCUMENTO DE BAIXA DE CONTRATO",
        "en": "CONTRACT TERMINATION DOCUMENT",
    },
    "contract_use_change_template.html": {
        "ca": "Tipus subministre:",
        "es": "Tipo de suministro:",
        "gl": "Tipo de subministración:",
        "en": "Supply type:",
    },
}


class ContractDocumentTemplatesLanguageTests(SimpleTestCase):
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
                for language in ("es", "gl", "en"):
                    self.assertNotIn(texts[language], catalan)

    def test_templates_no_longer_force_catalan(self):
        # El `{% language 'ca' %}` anul·lava l'idioma del document
        for template in EXPECTED:
            with self.subTest(template=template):
                spanish = self._render(template, "es")
                self.assertNotIn(EXPECTED[template]["ca"], spanish)


class ContractDocumentLanguageActivationTests(SimpleTestCase):
    """L'idioma s'activa dins de la funció (també quan es crida des de Celery)."""

    def _capture(self, target, call):
        seen = {}

        def fake(*args, **kwargs):
            seen["language"] = translation.get_language()
            return b"pdf"

        with translation.override("ca"):
            with mock.patch(target, side_effect=fake):
                call()
        return seen.get("language")

    def test_contract_pdf_uses_instance_language(self):
        for language in ("es", "gl", "en", "ca"):
            with self.subTest(language=language):
                seen = self._capture(
                    "contract.utils.contract_pdf_service._generate_contract_pdf_bytes",
                    lambda: contract_pdf_service.generate_contract_pdf_bytes(
                        SimpleNamespace(language=language)
                    ),
                )
                self.assertEqual(seen, language)

    def test_contract_pdf_with_empty_language_uses_default(self):
        seen = self._capture(
            "contract.utils.contract_pdf_service._generate_contract_pdf_bytes",
            lambda: contract_pdf_service.generate_contract_pdf_bytes(
                SimpleNamespace(language="")
            ),
        )
        from django.conf import settings

        self.assertEqual(seen, settings.LANGUAGE_CODE)

    def test_use_change_pdf_uses_contract_language(self):
        with mock.patch.object(contract_pdf_service, "Contract") as contract_model:
            contract_model.objects.filter.return_value.values_list.return_value.first.return_value = "gl"
            seen = self._capture(
                "contract.utils.contract_pdf_service._contract_change_use_type_communication_pdf",
                lambda: contract_pdf_service.contract_change_use_type_communication_pdf(1, 2, 3),
            )
        self.assertEqual(seen, "gl")

    def test_termination_document_uses_contract_language(self):
        termination = SimpleNamespace(contract=SimpleNamespace(language="es"))
        seen = self._capture(
            "contract.utils.contract_termination_service._getTerminationDocument",
            lambda: contract_termination_service.getTerminationDocument(termination),
        )
        self.assertEqual(seen, "es")
