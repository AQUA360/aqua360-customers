from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase
from django.utils import translation

from contract.utils import contract_pdf_service, contract_termination_service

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
