"""Permisos de lectura de les incidències (#3116): abans qualsevol usuari autenticat les llegia."""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from notification.views.incident_view import IncidentViewSet


def _user(username, *labels):
    user = User.objects.create_user(username, f'{username}@example.com', 'x')
    for label in labels:
        app_label, codename = label.split('.')
        user.user_permissions.add(Permission.objects.get(content_type__app_label=app_label, codename=codename))
    return user


class IncidentViewPermissionsTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.no_perms = _user('no-perms-incident-3116')
        cls.incident_viewer = _user('incident-viewer-3116', 'notification.view_incident')
        cls.contract_viewer = _user('contract-viewer-incident-3116', 'contract.view_contract')
        cls.factory = APIRequestFactory()

    def _call(self, view, method, path, user):
        request = getattr(self.factory, method)(path, {}, format='json')
        force_authenticate(request, user=User.objects.get(pk=user.pk))
        return view(request)

    def test_list_requires_view(self):
        view = IncidentViewSet.as_view({'get': 'list'})
        self.assertEqual(self._call(view, 'get', '/notification/incident/', self.no_perms).status_code, 403)
        self.assertEqual(self._call(view, 'get', '/notification/incident/', self.incident_viewer).status_code, 200)
        # Pestanya d'incidències del contracte
        self.assertEqual(self._call(view, 'get', '/notification/incident/', self.contract_viewer).status_code, 200)

    def test_fallback_does_not_give_write(self):
        view = IncidentViewSet.as_view({'post': 'create'})
        self.assertEqual(self._call(view, 'post', '/notification/incident/', self.contract_viewer).status_code, 403)

    def test_permissions_action_open(self):
        view = IncidentViewSet.as_view({'get': 'permissions'})
        self.assertEqual(self._call(view, 'get', '/notification/incident/permissions/', self.no_perms).status_code, 200)
