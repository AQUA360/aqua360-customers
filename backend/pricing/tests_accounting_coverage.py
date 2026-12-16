from django.test import TestCase

from pricing.models import (
    AccountingConcept,
    AccountingPricing,
    AccountingType,
    BillingRange,
    PriceRate,
    Product,
)
from pricing.utils.accounting_coverage import get_accounting_coverage_gaps
from service.models import Company, Exploitation


class AccountingCoverageGapsTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name='Aigües Test', vat='B00000001')
        self.exp_a = Exploitation.objects.create(token='A', name='A')
        self.exp_b = Exploitation.objects.create(token='B', name='B')
        accounting_type = AccountingType.objects.create(
            token='lineitem', name='Line items', add_taxes=False, add_subtotals=True,
        )
        self.concept = AccountingConcept.objects.create(
            token='700', name='Ingressos', category='lineitem', type=accounting_type,
        )

    def _product(self, token, exploitation=None):
        return Product.objects.create(
            token=token, name=token, company=self.company, exploitation=exploitation,
        )

    def _rate(self, token, product):
        rate = PriceRate.objects.create(token=token, name=token, product=product)
        rate.billing_range_active = BillingRange.objects.create(price_rate=rate, is_active=True)
        rate.save()
        return rate

    def _pricing(self, token, exploitation=None, products=(), price_rates=(), covers_undeclared=False):
        pricing = AccountingPricing.objects.create(
            token=token, name=token, accounting_concept=self.concept, company=self.company,
            exploitation=exploitation, covers_undeclared=covers_undeclared, is_active=True,
        )
        pricing.products.set(products)
        pricing.price_rates.set(price_rates)
        return pricing

    @staticmethod
    def _ids(items):
        return {item['id'] for item in items}

    def test_not_configured_returns_nothing(self):
        self._product('P')
        result = get_accounting_coverage_gaps()
        self.assertFalse(result['configured'])
        self.assertEqual(result['products'], [])

    def test_catch_all_of_one_exploitation_does_not_hide_the_other(self):
        product_b = self._product('PB', self.exp_b)
        product_a = self._product('PA', self.exp_a)
        self._pricing('REST-A', exploitation=self.exp_a, covers_undeclared=True)
        result = get_accounting_coverage_gaps()
        self.assertFalse(result['has_catch_all'])
        self.assertEqual(self._ids(result['products']), {product_b.id})
        self.assertEqual(result['products'][0]['exploitation_ids'], [self.exp_b.id])
        self.assertNotIn(product_a.id, self._ids(result['products']))

    def test_global_catch_all_covers_everything(self):
        self._product('P')
        self._pricing('REST', covers_undeclared=True)
        result = get_accounting_coverage_gaps()
        self.assertTrue(result['has_catch_all'])
        self.assertEqual(result['products'], [])

    def test_product_covered_in_one_exploitation_is_flagged_in_the_other(self):
        product_b = self._product('PB', self.exp_b)
        product_a = self._product('PA', self.exp_a)
        self._pricing('SPEC-A', exploitation=self.exp_a, products=[product_a, product_b])
        result = get_accounting_coverage_gaps()
        # product_b belongs to B, the pricing is scoped to A: not covered.
        self.assertEqual(self._ids(result['products']), {product_b.id})

    def test_global_product_flagged_when_covered_only_in_one_exploitation(self):
        product = self._product('GLOBAL')
        self._pricing('SPEC-A', exploitation=self.exp_a, products=[product])
        result = get_accounting_coverage_gaps()
        self.assertEqual(self._ids(result['products']), {product.id})
        self.assertEqual(result['products'][0]['exploitation_ids'], [self.exp_b.id])

    def test_global_product_covered_by_global_pricing(self):
        product = self._product('GLOBAL')
        self._pricing('SPEC', products=[product])
        self.assertEqual(get_accounting_coverage_gaps()['products'], [])

    def test_exploitation_filter_limits_evaluation(self):
        product_b = self._product('PB', self.exp_b)
        self._product('PA', self.exp_a)
        self._pricing('REST-A', exploitation=self.exp_a, covers_undeclared=True)
        self.assertTrue(get_accounting_coverage_gaps(self.exp_a.id)['has_catch_all'])
        result = get_accounting_coverage_gaps(self.exp_b.id)
        self.assertEqual(self._ids(result['products']), {product_b.id})

    def test_price_rate_level_only_covers_selected_rates(self):
        product = self._product('P')
        rate1 = self._rate('R1', product)
        rate2 = self._rate('R2', product)
        self._pricing('SPEC', products=[product], price_rates=[rate1])
        result = get_accounting_coverage_gaps()
        self.assertEqual(result['products'], [])
        self.assertEqual(self._ids(result['price_rates']), {rate2.id})

    def test_product_level_covers_all_rates(self):
        product = self._product('P')
        self._rate('R1', product)
        self._rate('R2', product)
        self._pricing('SPEC', products=[product])
        self.assertEqual(get_accounting_coverage_gaps()['price_rates'], [])

    def test_rate_covered_in_a_only_is_flagged_for_b(self):
        product = self._product('GLOBAL')
        rate = self._rate('R1', product)
        self._pricing('SPEC-A', exploitation=self.exp_a, products=[product], price_rates=[rate])
        result = get_accounting_coverage_gaps()
        self.assertEqual(self._ids(result['price_rates']), {rate.id})
        self.assertEqual(result['price_rates'][0]['exploitation_ids'], [self.exp_b.id])
