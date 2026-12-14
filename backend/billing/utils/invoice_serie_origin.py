"""Sèrie de numeració de les factures segons el seu origen.

Cada origen (`ProductOrigin`) pot tenir una sèrie (`InvoiceSerie`): en confirmar la
factura, el número definitiu surt d'aquesta sèrie, amb el seu propi comptador (el
comptador `InvoiceSequence` és per prefix de sèrie).

Les instal·lacions amb numeració pròpia (`generate_serie_final_personalized`) poden
desactivar-ho amb el ConfigProject `invoice_serie_by_origin_disabled` = `true`: llavors
el vincle s'ignora i no es pot editar.

Si la instal·lació té aquest fitxer personalitzat (còpia de customers-clients-data) la
funció es considera desactivada encara que el ConfigProject no hi sigui: així no depèn
de l'ordre en què es copien els fitxers i es migra. El comptador de sèrie no es
reinicia mai: cada prefix té el seu `InvoiceSequence` i aquest codi no el toca.
"""
import importlib.util
from functools import lru_cache

from coredata.models import ConfigProject

SERIE_BY_ORIGIN_DISABLED_TOKEN = 'invoice_serie_by_origin_disabled'
BAIL_ORIGIN_TOKEN = 'fianca'


PERSONALIZED_SERIE_FINAL_MODULE = 'billing.utils.generate_serie_final_personalized'


@lru_cache(maxsize=1)
def has_personalized_serie_final():
    """True si la instal·lació té numeració pròpia (fitxer personalitzat copiat)."""
    try:
        return importlib.util.find_spec(PERSONALIZED_SERIE_FINAL_MODULE) is not None
    except (ImportError, ValueError):
        return False


def is_serie_by_origin_disabled():
    if has_personalized_serie_final():
        return True
    value = ConfigProject.objects.filter(
        token=SERIE_BY_ORIGIN_DISABLED_TOKEN
    ).values_list('value', flat=True).first()
    return str(value or '').strip().lower() == 'true'


def get_serie_for_origin(origin):
    """Sèrie vinculada a l'origen, o None si no n'hi ha o la funció està desactivada."""
    if origin is None or not getattr(origin, 'invoice_serie_id', None):
        return None
    if is_serie_by_origin_disabled():
        return None
    return origin.invoice_serie


def get_bail_origin():
    """Origen «Fiança», o None si la instal·lació no l'ha creat (llavors les factures
    de devolució de fiança segueixen amb l'origen de contracte, com sempre)."""
    from pricing.models import ProductOrigin
    return ProductOrigin.objects.filter(token=BAIL_ORIGIN_TOKEN).first()
