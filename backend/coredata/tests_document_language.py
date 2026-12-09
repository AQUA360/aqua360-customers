from django.conf import settings
from django.test import SimpleTestCase
from django.utils import translation

from coredata.utils.template_utils import (
    document_language,
    pick_translated_text,
    resolve_document_language,
)


class DocumentLanguageHelperTests(SimpleTestCase):
    def test_valid_language_is_kept(self):
        for code, _ in settings.LANGUAGES:
            with self.subTest(code=code):
                self.assertEqual(resolve_document_language(code), code)

    def test_empty_or_invalid_language_falls_back_to_default(self):
        for value in (None, "", "xx", "es-ES", "GL"):
            with self.subTest(value=value):
                self.assertEqual(
                    resolve_document_language(value), settings.LANGUAGE_CODE
                )

    def test_context_manager_activates_and_restores_language(self):
        with translation.override("ca"):
            with document_language("gl"):
                self.assertEqual(translation.get_language(), "gl")
            self.assertEqual(translation.get_language(), "ca")

    def test_context_manager_with_invalid_language_uses_default(self):
        with translation.override("en"):
            with document_language("xx"):
                self.assertEqual(translation.get_language(), settings.LANGUAGE_CODE)
            self.assertEqual(translation.get_language(), "en")

    def test_pick_translated_text_uses_translation_with_fallback(self):
        translations = {"es": "Texto", "gl": ""}
        self.assertEqual(pick_translated_text("Text", translations, "es"), "Texto")
        # Traducció buida o inexistent: text base
        self.assertEqual(pick_translated_text("Text", translations, "gl"), "Text")
        self.assertEqual(pick_translated_text("Text", translations, "en"), "Text")
        self.assertEqual(pick_translated_text("Text", None, "es"), "Text")

    def test_pick_translated_text_uses_active_language_by_default(self):
        translations = {"es": "Texto"}
        with document_language("es"):
            self.assertEqual(pick_translated_text("Text", translations), "Texto")
        with document_language("ca"):
            self.assertEqual(pick_translated_text("Text", translations), "Text")


class RequestedLanguageParamTests(SimpleTestCase):
    """`?lang=`: llegit i validat per un helper compartit per totes les vistes de documents."""

    def _request(self, **params):
        from rest_framework.request import Request
        from rest_framework.test import APIRequestFactory

        return Request(APIRequestFactory().get("/", params))

    def test_absent_returns_none(self):
        from coredata.utils.template_utils import get_requested_language

        self.assertIsNone(get_requested_language(self._request()))

    def test_valid_and_normalized_values(self):
        from coredata.utils.template_utils import get_requested_language

        for raw, expected in (("gl", "gl"), ("ES", "es"), ("es-ES", "es"), ("es_ES", "es"), (" en ", "en")):
            with self.subTest(raw=raw):
                self.assertEqual(get_requested_language(self._request(lang=raw)), expected)

    def test_invalid_values_raise_400(self):
        from rest_framework.exceptions import ValidationError

        from coredata.utils.template_utils import get_requested_language

        for raw in ("xx", "", "  ", "fr-FR"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValidationError) as raised:
                    get_requested_language(self._request(lang=raw))
                self.assertEqual(raised.exception.status_code, 400)
                self.assertIn("Unsupported language.", str(raised.exception.detail))

    def test_forced_language_wins_over_document_language(self):
        from coredata.utils.template_utils import (
            forced_document_language,
            language_code_differs,
            resolve_document_language,
        )

        self.assertEqual(resolve_document_language("es"), "es")
        with forced_document_language("gl"):
            self.assertEqual(resolve_document_language("es"), "gl")
            with document_language("es"):
                self.assertEqual(translation.get_language(), "gl")
        self.assertEqual(resolve_document_language("es"), "es")
        self.assertTrue(language_code_differs("gl", "es"))
        self.assertFalse(language_code_differs("es", "es"))
        self.assertFalse(language_code_differs(None, "es"))
