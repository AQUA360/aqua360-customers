"""Detect products and price rates that no accounting pricing declares.

Accounting is optional. Once at least one active accounting pricing exists,
every product that can still be billed should be claimed by a line-item
pricing (or by a ``covers_undeclared`` catch-all), otherwise its invoice
lines are silently left out of the accounting export.

Mirrors the matching in ``accounting_service._group_lineitem_amounts``:
a line is only claimed when its *product* is in ``AccountingPricing.products``
(or a catch-all applies), so a price rate is covered through its product.
"""
from datetime import date

from django.db.models import F, Q

from pricing.models import AccountingPricing, PriceRate, Product


def _lineitem_pricings(exploitation_id=None):
    pricings = AccountingPricing.objects.filter(
        is_active=True,
        accounting_concept__is_active=True,
        accounting_concept__category='lineitem',
    )
    if exploitation_id:
        pricings = pricings.filter(
            Q(exploitation__isnull=True) | Q(exploitation_id=exploitation_id)
        )
    return pricings


def accounting_is_configured():
    """Accounting counts as configured once any active pricing exists."""
    return AccountingPricing.objects.filter(is_active=True).exists()


def get_accounting_coverage_gaps(exploitation_id=None, today=None):
    """Return the active products / price rates with no accounting pricing.

    Price rates are only considered when active and when their active billing
    range contains ``today`` (open-ended ranges count).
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

    pricings = _lineitem_pricings(exploitation_id)
    if pricings.filter(covers_undeclared=True).exists():
        # A catch-all claims every line no specific pricing claimed.
        result['has_catch_all'] = True
        return result

    covered_product_ids = set(
        Product.objects.filter(accounting_pricings__in=pricings).values_list('id', flat=True)
    )

    products = Product.objects.filter(is_active=True)
    if exploitation_id:
        products = products.filter(
            Q(exploitation__isnull=True) | Q(exploitation_id=exploitation_id)
        )
    products = products.exclude(id__in=covered_product_ids)

    price_rates = PriceRate.objects.filter(
        is_active=True,
        billing_range_active__is_active=True,
    ).filter(
        Q(billing_range_active__start__isnull=True) | Q(billing_range_active__start__lte=today)
    ).filter(
        Q(billing_range_active__end__isnull=True) | Q(billing_range_active__end__gte=today)
    ).filter(
        Q(product__isnull=True) | Q(product__is_active=True)
    ).exclude(product_id__in=covered_product_ids)
    if exploitation_id:
        price_rates = price_rates.filter(
            Q(product__exploitation__isnull=True) | Q(product__exploitation_id=exploitation_id)
        )

    result['products'] = list(
        products.order_by('position', 'id').values('id', 'token', 'name')
    )
    result['price_rates'] = list(
        price_rates.order_by('token', 'id').values(
            'id', 'token', 'name', 'product_id',
            product_token=F('product__token'), product_name=F('product__name'),
        )
    )
    return result
