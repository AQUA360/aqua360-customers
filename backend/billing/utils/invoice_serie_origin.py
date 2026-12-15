"""Origen «Fiança» i desactivació de les sèries per regles (`InvoiceSerieRule`).

En confirmar una factura, el número definitiu surt de la sèrie que triïn les regles, amb
el seu propi comptador (el comptador `InvoiceSequence` és per prefix de sèrie).

Les instal·lacions amb numeració pròpia (`generate_serie_final_personalized`) poden
desactivar-ho amb el ConfigProject `invoice_serie_by_origin_disabled` = `true`: llavors
les regles s'ignoren i no es poden editar.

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


def get_bail_origin():
    """Origen «Fiança», o None si la instal·lació no l'ha creat (llavors les factures
    de devolució de fiança segueixen amb l'origen de contracte, com sempre)."""
    from pricing.models import ProductOrigin
    return ProductOrigin.objects.filter(token=BAIL_ORIGIN_TOKEN).first()
