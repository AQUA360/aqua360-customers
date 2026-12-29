"""Idioma de la instal·lació, per a les migracions de dades que creen catàlegs.

Una migració no sap en quin idioma està instal·lat el Customers: aquest helper ho
llegeix de la configuració efectiva (`LANGUAGE_CODE`, que ja pren `LANGUAGE` com a valor per defecte). Només distingeix
castellà (`es`) de la resta (`ca`): els textos que no tenen traducció queden en català.
"""
from django.conf import settings

DEFAULT_LANGUAGE = 'ca'


def installation_language():
    """'es' per a les instal·lacions en castellà; la resta, 'ca'."""
    language = getattr(settings, 'LANGUAGE_CODE', None) or getattr(settings, 'LANGUAGE', None) or DEFAULT_LANGUAGE
    language = str(language).lower().replace('_', '-')
    return 'es' if language == 'es' or language.startswith('es-') else DEFAULT_LANGUAGE


def localized(texts):
    """El text de l'idioma de la instal·lació d'un dict {'ca': ..., 'es': ...}; si no hi és, el català."""
    return texts.get(installation_language(), texts[DEFAULT_LANGUAGE])
