"""Tria de la sèrie de numeració d'una factura segons les regles `InvoiceSerieRule`.

Es fa servir en confirmar la factura. Cada sèrie té el seu comptador (`InvoiceSequence`
per prefix), així que aquest codi mai no el toca ni el reinicia. Sense cap regla
coincident, o amb la funció desactivada (veure `invoice_serie_origin`), la factura
segueix la sèrie de sempre.
"""
from billing.models import InvoiceSerieRule
from billing.utils.invoice_serie_origin import BAIL_ORIGIN_TOKEN, is_serie_by_origin_disabled
from coredata.models import ConfigProject

KIND_ORIGIN_CONFIG_TOKENS = {
    'consumption': 'origin_reading_token',
    'registration': 'origin_contract_token',
    'connection': 'origin_connection_token',
    'supply': 'origin_supply_token',
    'other': 'origin_other_token',
}
KIND_UNPAID_FEE = 'unpaid_fee'
KIND_BAIL = 'bail'


def get_invoice_business_kind(invoice):
    """Tipus de negoci de la factura. Mateix criteri que el filtre `invoice_kinds`
    del llistat: es dedueix de l'origen i, per a les despeses d'impagats, de la
    tarifa de despesa de devolució."""
    origin = getattr(invoice, 'origin', None)
    if origin is None:
        return None
    if origin.token == BAIL_ORIGIN_TOKEN:
        return KIND_BAIL
    return_fee_token = ConfigProject.objects.filter(
        token='invoice_return_price_rate_token'
    ).exclude(value__isnull=True).exclude(value='').values_list('value', flat=True).first()
    if return_fee_token and invoice.line_items.filter(is_active=True, price_rate__token=return_fee_token).exists():
        return KIND_UNPAID_FEE
    configured = dict(
        ConfigProject.objects.filter(
            token__in=KIND_ORIGIN_CONFIG_TOKENS.values()
        ).values_list('token', 'value')
    )
    for kind, config_token in KIND_ORIGIN_CONFIG_TOKENS.items():
        if configured.get(config_token) == origin.token:
            return kind
    return None


def get_serie_for_invoice(invoice):
    """Sèrie de la primera regla activa (per `position`) on coincideixen tots els
    criteris informats, o None si no n'hi ha cap o la funció està desactivada."""
    if is_serie_by_origin_disabled():
        return None
    rules = list(
        InvoiceSerieRule.objects.filter(is_active=True)
        .select_related('serie').order_by('position', 'id')
    )
    if not rules:
        return None

    cache = {}

    def kind():
        if 'kind' not in cache:
            cache['kind'] = get_invoice_business_kind(invoice)
        return cache['kind']

    def product_ids():
        if 'products' not in cache:
            cache['products'] = set(
                invoice.line_items.filter(is_active=True).exclude(product__isnull=True).values_list('product_id', flat=True)
            )
        return cache['products']

    for rule in rules:
        if rule.origin_id and rule.origin_id != invoice.origin_id:
            continue
        if rule.invoice_type_id and rule.invoice_type_id != invoice.type_id:
            continue
        if rule.business_kind and rule.business_kind != kind():
            continue
        if rule.product_id and rule.product_id not in product_ids():
            continue
        return rule.serie
    return None
