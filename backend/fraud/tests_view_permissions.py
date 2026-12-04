"""Permisos de lectura dels fraus (#3116): abans qualsevol usuari autenticat els llegia."""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from fraud.views.fraud_view import FraudViewSet


def _user(username, *labels):
    user = User.objects.create_user(username, f'{username}@example.com', 'x')
    for label in labels:
        app_label, codename = label.split('.')
        user.user_permissions.add(Permission.objects.get(content_type__app_label=app_label, codename=codename))
    return user


class FraudViewPermissionsTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.no_perms = _user('no-perms-fraud-3116')
        cls.fraud_viewer = _user('fraud-viewer-3116', 'fraud.view_fraud')
        cls.supply_point_viewer = _user('sp-viewer-fraud-3116', 'service.view_supplypoint')
        cls.factory = APIRequestFactory()

    def _call(self, view, method, user):
        request = getattr(self.factory, method)('/fraud/fraud/', {}, format='json')
        force_authenticate(request, user=User.objects.get(pk=user.pk))
        return view(request)

    def test_list_requires_view(self):
        view = FraudViewSet.as_view({'get': 'list'})
        self.assertEqual(self._call(view, 'get', self.no_perms).status_code, 403)
        self.assertEqual(self._call(view, 'get', self.fraud_viewer).status_code, 200)
        # Fitxa del punt de subministrament
        self.assertEqual(self._call(view, 'get', self.supply_point_viewer).status_code, 200)

    def test_fallback_does_not_give_write(self):
        view = FraudViewSet.as_view({'post': 'create'})
        self.assertEqual(self._call(view, 'post', self.supply_point_viewer).status_code, 403)
