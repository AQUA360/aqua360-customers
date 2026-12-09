import os
import contextvars
from contextlib import contextmanager
from django.conf import settings
from django.utils import translation
from rest_framework.exceptions import ValidationError
from django.template.loaders.filesystem import Loader as FilesystemLoader
from django.template.loaders.app_directories import Loader as AppDirectoriesLoader

class PersonalizedTemplateLoaderMixin:
    def get_template_sources(self, template_name, *args, **kwargs):
        # If the template_name is not already personalized and is an HTML file
        if template_name.endswith('.html') and not template_name.endswith('_personalized.html'):
            base, ext = os.path.splitext(template_name)
            personalized_name = f"{base}_personalized{ext}"
            for source in super().get_template_sources(personalized_name, *args, **kwargs):
                yield source
        
        # Yield original template name as fallback
        for source in super().get_template_sources(template_name, *args, **kwargs):
            yield source


class PersonalizedFilesystemLoader(PersonalizedTemplateLoaderMixin, FilesystemLoader):
    pass

class PersonalizedAppDirectoriesLoader(PersonalizedTemplateLoaderMixin, AppDirectoriesLoader):
    pass

def build_template_candidates(default_rel_path, lang=None):
    """
    Builds the ordered list of template name candidates to try, in order of priority:
      1. personalized + language variant (e.g. 'invoice_template_personalized_es.html')
      2. language variant (e.g. 'invoice_template_es.html')
      3. personalized variant (e.g. 'invoice_template_personalized.html')
      4. default path
    Shared by resolve_template_path() (which picks the first one that exists on disk,
    for callers that open the file directly) and callers that pass the whole list to
    Django's render_to_string()/template loaders and let them resolve it.
    """
    if not default_rel_path:
        return [default_rel_path]

    base, ext = os.path.splitext(default_rel_path)

    candidates = []
    if lang:
        candidates.append(f"{base}_personalized_{lang}{ext}")
        candidates.append(f"{base}_{lang}{ext}")
    candidates.append(f"{base}_personalized{ext}")
    candidates.append(default_rel_path)
    return candidates


def resolve_template_path(default_rel_path, lang=None):
    """
    Resolves the template path to use (see build_template_candidates() for the
    priority order). Each candidate is only used if it actually exists on disk;
    otherwise falls back to the next one down to the default path.
    """
    if not default_rel_path:
        return default_rel_path

    base_dir = os.path.realpath(settings.BASE_DIR)
    for candidate in build_template_candidates(default_rel_path, lang=lang):
        # L'idioma ve del contracte: cap variant pot sortir del projecte, tampoc
        # a través d'un enllaç simbòlic (per això realpath i no només normpath).
        abs_candidate = os.path.realpath(candidate if os.path.isabs(candidate) else os.path.join(base_dir, candidate))
        if not abs_candidate.startswith(base_dir + os.sep):
            continue
        if os.path.exists(abs_candidate):
            return abs_candidate

    if os.path.isabs(default_rel_path):
        return default_rel_path
    return os.path.join(settings.BASE_DIR, default_rel_path)


# Idioma imposat per la petició (`?lang=`): preval sobre el del contracte/sol·licitud
_forced_language = contextvars.ContextVar("forced_document_language", default=None)


def normalize_language_code(value):
    """
    Normalitza un codi d'idioma ('ES', 'es-ES', 'es_ES' -> 'es'). Torna None si
    és buit o no és a settings.LANGUAGES.
    """
    code = (value or "").strip().lower().replace("_", "-").split("-")[0]
    valid_languages = {lang for lang, _ in settings.LANGUAGES}
    return code if code in valid_languages else None


def get_requested_language(request):
    """
    Llegeix i valida `?lang=` de la petició (no usa Accept-Language: al backoffice
    és l'idioma de la interfície de l'operari). Torna None si no s'ha enviat;
    si és invàlid, aixeca un 400 «Unsupported language.».
    """
    raw = request.query_params.get("lang") if hasattr(request, "query_params") else request.GET.get("lang")
    if raw is None:
        return None
    code = normalize_language_code(raw)
    if code is None:
        raise ValidationError({"lang": ["Unsupported language."]})
    return code


def language_differs(requested, instance):
    """True si s'ha demanat un idioma diferent del del contracte/sol·licitud."""
    return language_code_differs(requested, getattr(instance, "language", None))


def language_code_differs(requested, document_language_code):
    """True si `requested` (ja validat) difereix de l'idioma propi del document."""
    return bool(requested) and requested != resolve_document_language(
        document_language_code, ignore_forced=True
    )


def resolve_document_language(lang=None, ignore_forced=False):
    """
    Idioma efectiu d'un document: el imposat per la petició (`?lang=`), si n'hi ha;
    si no, `lang` si és vàlid (settings.LANGUAGES); si no, settings.LANGUAGE_CODE.
    """
    forced = None if ignore_forced else _forced_language.get()
    if forced:
        return forced
    valid_languages = {code for code, _ in settings.LANGUAGES}
    if lang and lang in valid_languages:
        return lang
    return settings.LANGUAGE_CODE


@contextmanager
def forced_document_language(lang):
    """Imposa l'idioma `lang` (ja validat) a tots els documents generats dins el bloc. `None` no fa res."""
    token = _forced_language.set(lang or None)
    try:
        yield
    finally:
        _forced_language.reset(token)


@contextmanager
def document_language(lang=None):
    """
    Context manager que activa l'idioma del document (translation.override) mentre
    es renderitza. Cal envoltar-hi TOT el render (context, serializers i plantilla),
    perquè es tradueixin també les cadenes que es calculen abans de la plantilla.
    Funciona igual des de Celery, on no hi ha cap idioma activat per petició.
    """
    with translation.override(resolve_document_language(lang)):
        yield


def pick_translated_text(base_text, translations, lang=None):
    """
    Tria el text traduït d'un diccionari {idioma: text} (com el que serialitza
    CompanySerializer a *_translations). Si no es passa l'idioma, usa l'activat
    (el del document, dins de document_language). Si no hi ha traducció per a
    l'idioma, o és buida, torna el text base.
    """
    lang = resolve_document_language(lang or translation.get_language())
    if isinstance(translations, dict):
        text = translations.get(lang)
        if text:
            return text
    return base_text
