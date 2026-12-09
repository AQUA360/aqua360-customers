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
