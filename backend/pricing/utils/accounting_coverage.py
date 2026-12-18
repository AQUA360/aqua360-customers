"""Detect products and price rates that no accounting pricing declares.

Accounting is optional. Once at least one active accounting pricing exists,
every product that can still be billed should be claimed by a line-item
pricing (or by a ``covers_undeclared`` catch-all), otherwise its invoice
lines are silently left out of the accounting export.

Mirrors the matching in ``accounting_service._group_lineitem_amounts``:
a line is only claimed when its *product* is in ``AccountingPricing.products``
(or a catch-all applies). A price rate is covered through its product, except
when the pricing narrows to specific price rates (``PRICE_RATE`` level).

Coverage is evaluated per exploitation: a pricing scoped to exploitation A
never covers anything in exploitation B, while global pricings (no
exploitation) cover every exploitation. Global products / price rates are
checked against each exploitation.
"""
from datetime import date

from django.db.models import F, Q

from pricing.models import AccountingPricing, PriceRate, Product
from pricing.utils.accounting_service import _LEVEL_PRICE_RATE, _lineitem_spec
from service.models import Exploitation


def _lineitem_specs():
    pricings = AccountingPricing.objects.filter(
        is_active=True,
        accounting_concept__is_active=True,
        accounting_concept__category='lineitem',
    ).prefetch_related(
        'products', 'price_rates', 'line_item_types', 'price_intervals', 'price_variables',
    )
    return [_lineitem_spec(pricing) for pricing in pricings]


def accounting_is_configured():
    """Accounting counts as configured once any active pricing exists."""
    return AccountingPricing.objects.filter(is_active=True).exists()


def _scopes(exploitation_id):
    """Exploitations to evaluate; ``None`` stands for "no exploitation"."""
    if exploitation_id:
        return [exploitation_id]
    ids = list(Exploitation.objects.filter(is_active=True).values_list('id', flat=True))
    return ids or [None]


def _rate_covered(price_rate, specs):
    if price_rate['product_id'] is None:
        return False
    for spec in specs:
        if price_rate['product_id'] not in spec['product_ids']:
            continue
        if spec['level'] == _LEVEL_PRICE_RATE and price_rate['id'] not in spec['price_rate_ids']:
            continue
        # Product level covers every rate; deeper levels (line item type,
        # interval, variable) claim part of its lines, which we do not flag.
        return True
    return False


def get_accounting_coverage_gaps(exploitation_id=None, today=None):
    """Return the active products / price rates with no accounting pricing.

    Evaluated per exploitation (all active ones when ``exploitation_id`` is
    not given); an item is reported when it is uncovered in at least one of
    them, with the ids in ``exploitation_ids``. Price rates are only considered
    when active and when their active billing range contains ``today``
    (open-ended ranges count).
    """
    today = today or date.today()
    result = {
        'configured': accounting_is_configured(),
        'has_catch_all': False,
        'products': [],
        'price_rates': [],
    }
    if not result['configured']:
        return result

    specs = _lineitem_specs()
    scopes = _scopes(exploitation_id)

    scope_specs = {
        scope: [s for s in specs if s['exploitation_id'] in (None, scope)]
        for scope in scopes
    }
    open_scopes = [
        scope for scope in scopes
        if not any(s['covers_undeclared'] for s in scope_specs[scope])
    ]
    # Every exploitation has a catch-all: it claims every line.
    if not open_scopes:
        result['has_catch_all'] = True
        return result

    products = list(
        Product.objects.filter(is_active=True)
        .order_by('position', 'id')
        .values('id', 'token', 'name', 'exploitation_id')
    )
    price_rates = list(
        PriceRate.objects.filter(is_active=True, billing_range_active__is_active=True)
        .filter(Q(billing_range_active__start__isnull=True) | Q(billing_range_active__start__lte=today))
        .filter(Q(billing_range_active__end__isnull=True) | Q(billing_range_active__end__gte=today))
        .filter(Q(product__isnull=True) | Q(product__is_active=True))
        .order_by('token', 'id')
        .values(
            'id', 'token', 'name', 'product_id',
            product_token=F('product__token'), product_name=F('product__name'),
            product_exploitation_id=F('product__exploitation_id'),
        )
    )

    def uncovered_scopes(owner_exploitation_id, is_covered):
        return [
            scope for scope in open_scopes
            if owner_exploitation_id in (None, scope)
            and not is_covered(scope_specs[scope])
        ]

    def with_scopes(item, scope_ids, drop):
        item = {k: v for k, v in item.items() if k not in drop}
        item['exploitation_ids'] = [scope for scope in scope_ids if scope is not None]
        return item

    for product in products:
        scope_ids = uncovered_scopes(
            product['exploitation_id'],
            lambda scoped: any(product['id'] in s['product_ids'] for s in scoped),
        )
        if scope_ids:
            result['products'].append(with_scopes(product, scope_ids, {'exploitation_id'}))

    for price_rate in price_rates:
        scope_ids = uncovered_scopes(
            price_rate['product_exploitation_id'],
            lambda scoped: _rate_covered(price_rate, scoped),
        )
        if scope_ids:
            result['price_rates'].append(
                with_scopes(price_rate, scope_ids, {'product_exploitation_id'})
            )
    return result
