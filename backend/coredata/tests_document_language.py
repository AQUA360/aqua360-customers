import os
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from django.utils import translation

from coredata.tests_support_i18n import chosen_template_origin, render_document, temporary_templates
from coredata.utils.template_utils import (
    build_template_candidates,
    document_language,
    pick_translated_text,
    resolve_document_language,
    resolve_template_path,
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


class DocumentTemplateVariantMechanismTests(SimpleTestCase):
    """
    Mecanisme de variants per idioma, amb plantilles de prova temporals. Les
    plantilles d'estoc no tenen variants: l'idioma es personalitza amb fitxers
    `<base>_personalized_<idioma>.html` fora del repositori.
    """

    BASE = "doc_prova.html"

    def test_candidates_order(self):
        self.assertEqual(
            build_template_candidates(self.BASE, lang="es"),
            [
                "doc_prova_personalized_es.html",
                "doc_prova_es.html",
                "doc_prova_personalized.html",
                "doc_prova.html",
            ],
        )

    def test_candidates_without_language(self):
        self.assertEqual(
            build_template_candidates(self.BASE),
            ["doc_prova_personalized.html", "doc_prova.html"],
        )

    def test_language_variant_is_selected(self):
        files = {"doc_prova.html": "BASE", "doc_prova_es.html": "ES"}
        with temporary_templates(files):
            self.assertEqual(render_document(self.BASE, "es", {}), "ES")
            self.assertEqual(chosen_template_origin(self.BASE, "es"), "doc_prova_es.html")

    def test_language_without_variant_falls_back_to_base(self):
        files = {"doc_prova.html": "BASE", "doc_prova_es.html": "ES"}
        with temporary_templates(files):
            for language in ("gl", "en", "zz"):
                with self.subTest(language=language):
                    self.assertEqual(render_document(self.BASE, language, {}), "BASE")
                    self.assertEqual(chosen_template_origin(self.BASE, language), self.BASE)

    def test_personalized_language_variant_wins_over_the_rest(self):
        files = {
            "doc_prova.html": "BASE",
            "doc_prova_es.html": "ES",
            "doc_prova_personalized.html": "PERS",
            "doc_prova_personalized_es.html": "PERS-ES",
        }
        with temporary_templates(files):
            self.assertEqual(render_document(self.BASE, "es", {}), "PERS-ES")
            # Altre idioma: la personalitzada sense idioma guanya a la base
            self.assertEqual(render_document(self.BASE, "gl", {}), "PERS")

    def test_variant_wins_over_personalized_without_language(self):
        files = {
            "doc_prova.html": "BASE",
            "doc_prova_es.html": "ES",
            "doc_prova_personalized.html": "PERS",
        }
        with temporary_templates(files):
            self.assertEqual(render_document(self.BASE, "es", {}), "ES")

    def test_resolve_template_path_picks_language_variant_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("doc.html", "doc_gl.html", "doc_personalized_en.html"):
                (Path(tmp) / name).write_text("x", encoding="utf-8")
            with override_settings(BASE_DIR=tmp):
                real = os.path.realpath(tmp)
                self.assertEqual(resolve_template_path("doc.html", lang="gl"), os.path.join(real, "doc_gl.html"))
                self.assertEqual(
                    resolve_template_path("doc.html", lang="en"), os.path.join(real, "doc_personalized_en.html")
                )
                # Sense variant per a l'idioma: plantilla base
                self.assertEqual(resolve_template_path("doc.html", lang="es"), os.path.join(real, "doc.html"))
                self.assertEqual(resolve_template_path("doc.html"), os.path.join(real, "doc.html"))

    def test_resolve_template_path_ignores_language_variants_outside_the_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "doc.html").write_text("x", encoding="utf-8")
            with override_settings(BASE_DIR=tmp):
                self.assertEqual(
                    resolve_template_path("doc.html", lang="../../etc/x"),
                    os.path.join(tmp, "doc.html"),
                )

    def test_stock_templates_have_no_language_variants(self):
        # L'idioma per client va a fitxers `_personalized_<idioma>` fora del repositori
        codes = {code for code, _ in settings.LANGUAGES}
        for app in ("billing", "contract", "coredata"):
            for path in (Path(settings.BASE_DIR) / app / "templates").glob("*.html"):
                stem, _, code = path.name[: -len(".html")].rpartition("_")
                with self.subTest(file=f"{app}/{path.name}"):
                    self.assertFalse(code in codes and stem and not stem.endswith("_personalized"))
