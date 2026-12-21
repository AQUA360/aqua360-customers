"""Tradueix al castellà els catàlegs que les migracions de dades van crear en català.

Les migracions que creen avisos de factura, estats i informes no coneixen l'idioma de la
instal·lació: les files queden en català (o en anglès) també en una instal·lació en castellà.
Aquest script, només si l'idioma és `es`, posa el text de `initial_data/es` a les files
que encara tenen el text original (el del català o l'antic en anglès). Una fila
que algú ha canviat a mà no es toca. Es pot repetir sense efectes.
"""
import json

from django.apps import apps
from django.conf import settings

# (model, camp que identifica la fila, fitxer, textos antics que no són al fitxer català)
CATALOGS = (
    ('billing.InvoiceWarning', 'token', 'billing.InvoiceWarning.json', {}),
    ('billing.PaymentCommitmentStatus', 'token', 'billing.PaymentCommitmentStatus.json', {}),
    ('communication.CommunicationStatus', 'token', 'communication.CommunicationStatus.json', {}),
    ('contract.BailStatus', 'token', 'contract.BailStatus.json', {'-1': {'name': 'Cancelled'}}),
    ('statistics.AvailableReport', 'function_name', 'statistics.AvailableReport.json', {}),
)
TRANSLATABLE = ('name', 'description', 'download_button_name')


def _language():
    language = getattr(settings, 'LANGUAGE', None) or getattr(settings, 'LANGUAGE_CODE', None) or 'ca'
    language = str(language).lower().replace('_', '-')
    return 'es' if language == 'es' or language.startswith('es-') else 'ca'


def run():
    if _language() != 'es':
        print('LANGUAGE is not es: nothing to translate')
        return

    changed = 0
    for model_label, key_field, filename, legacy in CATALOGS:
        model = apps.get_model(model_label)
        names = {field.name for field in model._meta.fields}
        spanish = json.load(open(settings.BASE_DIR / 'initial_data' / 'es' / filename, encoding='utf-8'))
        catalan = json.load(open(settings.BASE_DIR / 'initial_data' / 'ca' / filename, encoding='utf-8'))
        catalan_by_key = {entry['fields'].get(key_field): entry['fields'] for entry in catalan}
        for entry in spanish:
            fields = entry['fields']
            key = fields.get(key_field)
            if not key:
                continue
            original = dict(catalan_by_key.get(key, {}))
            original.update(legacy.get(key, {}))
            instance = model.objects.filter(**{key_field: key}).first()
            if instance is None:
                continue
            updates = {}
            for field in TRANSLATABLE:
                if field not in names or field not in fields:
                    continue
                if getattr(instance, field) == original.get(field) and fields[field] != original.get(field):
                    updates[field] = fields[field]
            if updates:
                model.objects.filter(pk=instance.pk).update(**updates)
                changed += 1
    print(f'Catalogs translated to Spanish: {changed} rows updated')
