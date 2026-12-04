"""Permisos de lectura de tarifes i productes (#3116).

Abans, `DjangoModelPermissions` no exigia cap permís per GET. Ara cal el permís
del model o el d'una pantalla que els fa servir (contractes, sol·licituds,
reclamacions, factures, cobraments); aquests no donen escriptura.
"""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from pricing.views.price_rate_view import PriceRateViewSet
from pricing.views.product_view import ProductViewSet


def _user(username, *labels):
    user = User.objects.create_user(username, f'{username}@example.com', 'x')
    for label in labels:
        app_label, codename = label.split('.')
        user.user_permissions.add(Permission.objects.get(content_type__app_label=app_label, codename=codename))
    return user


class PricingViewPermissionsTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.no_perms = _user('no-perms-3116')
        cls.rate_viewer = _user('rate-viewer-3116', 'pricing.view_pricerate')
        cls.product_viewer = _user('product-viewer-3116', 'pricing.view_product')
        cls.contract_viewer = _user('contract-viewer-3116', 'contract.view_contract')
        cls.invoice_viewer = _user('invoice-viewer-3116', 'billing.view_invoice')
        cls.factory = APIRequestFactory()

    def _call(self, view, method, path, user, data=None):
        request = getattr(self.factory, method)(path, data or {}, format='json')
        force_authenticate(request, user=User.objects.get(pk=user.pk))
        return view(request)

    def _assert_read(self, view, path, allowed, denied):
        for user in denied:
            with self.subTest(user=user.username):
                self.assertEqual(self._call(view, 'get', path, user).status_code, 403)
        for user in allowed:
            with self.subTest(user=user.username):
                self.assertEqual(self._call(view, 'get', path, user).status_code, 200)

    def test_price_rate_read(self):
        allowed = (self.rate_viewer, self.contract_viewer, self.invoice_viewer)
        denied = (self.no_perms, self.product_viewer)
        self._assert_read(PriceRateViewSet.as_view({'get': 'list'}), '/pricing/price-rate/', allowed, denied)
        self._assert_read(PriceRateViewSet.as_view({'get': 'all'}), '/pricing/price-rate/all/', allowed, denied)

    def test_product_read(self):
        allowed = (self.product_viewer, self.contract_viewer, self.invoice_viewer)
        denied = (self.no_perms, self.rate_viewer)
        self._assert_read(ProductViewSet.as_view({'get': 'list'}), '/pricing/product/', allowed, denied)
        self._assert_read(ProductViewSet.as_view({'get': 'all_list'}), '/pricing/product/all/', allowed, denied)

    def test_fallback_does_not_give_write(self):
        for view, path in (
            (PriceRateViewSet.as_view({'post': 'create'}), '/pricing/price-rate/'),
            (ProductViewSet.as_view({'post': 'create'}), '/pricing/product/'),
        ):
            with self.subTest(path=path):
                self.assertEqual(self._call(view, 'post', path, self.contract_viewer).status_code, 403)

    def test_permissions_action_open(self):
        view = ProductViewSet.as_view({'get': 'permissions'})
        self.assertEqual(self._call(view, 'get', '/pricing/product/permissions/', self.no_perms).status_code, 200)
