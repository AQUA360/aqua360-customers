"""Permisos de les vistes de persones (#2654) i del catàleg MainPermission (#2646).

- Persones: GET requereix `view_person` (abans `DjangoModelPermissions` no
  exigia res per GET) i l'escriptura, add/change/delete. Qui pot llegir un
  mòdul relacionat (p. ex. `billing.view_invoice`) també pot consultar el
  llistat i el detall, però no els logs ni escriure.
- MainPermission: el llegeix qualsevol usuari autenticat (pantalles de grups),
  però només el superusuari canònic el pot modificar.
- Carrers i tipus de via: lectura amb un permís d'un mòdul que fa servir adreces;
  escriptura amb el permís del model. Festius: lectura també des d'incidències.
"""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from auth.roles import CANONICAL_SUPERUSER_USERNAME
from coredata.models import MainPermission
from coredata.views.main_permission_view import MainPermissionViewSet
from coredata.views.person_view import PersonViewSet


def _perm(label):
    app_label, codename = label.split('.')
    return Permission.objects.get(content_type__app_label=app_label, codename=codename)


class ViewPermissionsTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.no_perms = User.objects.create_user('no-perms-2654', 'no-perms-2654@example.com', 'x')
        cls.person_viewer = User.objects.create_user('person-viewer-2654', 'person-viewer-2654@example.com', 'x')
        cls.person_viewer.user_permissions.add(_perm('coredata.view_person'))
        cls.all_main_perms = User.objects.create_user('main-perms-2646', 'main-perms-2646@example.com', 'x')
        cls.all_main_perms.user_permissions.add(
            _perm('coredata.add_mainpermission'),
            _perm('coredata.change_mainpermission'),
            _perm('coredata.delete_mainpermission'),
        )
        cls.admin = User.objects.create_user('admin-2646', 'admin-2646@example.com', 'x', is_staff=True)
        cls.residual_superuser = User.objects.create_superuser('other-super-2646', 'other-super-2646@example.com', 'x')
        cls.superuser = User.objects.filter(username=CANONICAL_SUPERUSER_USERNAME).first() or \
            User.objects.create_superuser(CANONICAL_SUPERUSER_USERNAME, 'customers-2646@example.com', 'x')
        cls.main_permission = MainPermission.objects.create(
            name='test-2646', view_key='view_test_2646', change_key='change_test_2646',
            affected_models='coredata.person',
        )
        cls.factory = APIRequestFactory()

    def _call(self, view, method, path, user, data=None, **kwargs):
        request = getattr(self.factory, method)(path, data or {}, format='json')
        force_authenticate(request, user=User.objects.get(pk=user.pk))
        return view(request, **kwargs)

    # Persones

    def test_person_list_and_detail_require_view_person(self):
        list_view = PersonViewSet.as_view({'get': 'list'})
        self.assertEqual(self._call(list_view, 'get', '/coredata/person/', self.no_perms).status_code, 403)
        self.assertEqual(self._call(list_view, 'get', '/coredata/person/', self.person_viewer).status_code, 200)
        detail_view = PersonViewSet.as_view({'get': 'retrieve'})
        self.assertEqual(self._call(detail_view, 'get', '/coredata/person/1/', self.no_perms, pk=1).status_code, 403)

    def test_person_read_from_related_module(self):
        invoice_viewer = User.objects.create_user('invoice-viewer-2654', 'invoice-viewer-2654@example.com', 'x')
        invoice_viewer.user_permissions.add(_perm('billing.view_invoice'))
        pricing_viewer = User.objects.create_user('pricing-viewer-2654', 'pricing-viewer-2654@example.com', 'x')
        pricing_viewer.user_permissions.add(_perm('pricing.view_pricerate'))
        list_view = PersonViewSet.as_view({'get': 'list'})
        self.assertEqual(self._call(list_view, 'get', '/coredata/person/', invoice_viewer).status_code, 200)
        self.assertEqual(self._call(list_view, 'get', '/coredata/person/', pricing_viewer).status_code, 403)
        create_view = PersonViewSet.as_view({'post': 'create'})
        self.assertEqual(self._call(create_view, 'post', '/coredata/person/', invoice_viewer).status_code, 403)

    def test_person_detail_hides_banks_for_related_reader(self):
        from coredata.models import Person
        person = Person.objects.create(token='PERSON-BANKS-2654', name='Prova')
        invoice_viewer = User.objects.create_user('invoice-banks-2654', 'invoice-banks-2654@example.com', 'x')
        invoice_viewer.user_permissions.add(_perm('billing.view_invoice'))
        from unittest.mock import patch
        from rest_framework import serializers

        # El PersonSerializer complet depèn de ConfigProject; aquí només interessa
        # que el camp `banks` es retiri o no segons el permís.
        class _PersonBanksSerializer(serializers.Serializer):
            id = serializers.IntegerField()
            banks = serializers.ListField(default=list)

            def to_representation(self, instance):
                return {'id': instance.pk, 'banks': [{'iban': 'ES00'}]}

        detail_view = PersonViewSet.as_view({'get': 'retrieve'})
        path = f'/coredata/person/{person.pk}/'
        with patch.object(PersonViewSet, 'get_serializer_class', return_value=_PersonBanksSerializer):
            response = self._call(detail_view, 'get', path, invoice_viewer, pk=person.pk)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data['banks'], [])
            response = self._call(detail_view, 'get', path, self.person_viewer, pk=person.pk)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data['banks'], [{'iban': 'ES00'}])

    def test_person_write_requires_write_permissions(self):
        create_view = PersonViewSet.as_view({'post': 'create'})
        for user in (self.no_perms, self.person_viewer):
            with self.subTest(user=user.username):
                self.assertEqual(self._call(create_view, 'post', '/coredata/person/', user).status_code, 403)
        update_view = PersonViewSet.as_view({'patch': 'partial_update'})
        self.assertEqual(
            self._call(update_view, 'patch', '/coredata/person/1/', self.person_viewer, pk=1).status_code, 403,
        )

    def test_person_head_like_get(self):
        invoice_viewer = User.objects.create_user('invoice-viewer-head-2654', 'invoice-viewer-head-2654@example.com', 'x')
        invoice_viewer.user_permissions.add(_perm('billing.view_invoice'))
        list_view = PersonViewSet.as_view({'get': 'list'})
        self.assertEqual(self._call(list_view, 'head', '/coredata/person/', self.no_perms).status_code, 403)
        for user in (self.person_viewer, invoice_viewer):
            with self.subTest(user=user.username):
                self.assertEqual(self._call(list_view, 'head', '/coredata/person/', user).status_code, 200)

    def test_person_logs_not_readable_from_related_module(self):
        invoice_viewer = User.objects.create_user('invoice-viewer-logs-2654', 'invoice-viewer-logs-2654@example.com', 'x')
        invoice_viewer.user_permissions.add(_perm('billing.view_invoice'))
        logs_view = PersonViewSet.as_view({'get': 'logs'})
        self.assertEqual(self._call(logs_view, 'get', '/coredata/person/1/logs/', invoice_viewer, pk=1).status_code, 403)

    def test_person_permissions_action_reports_related_read(self):
        invoice_viewer = User.objects.create_user('invoice-viewer-perms-2654', 'invoice-viewer-perms-2654@example.com', 'x')
        invoice_viewer.user_permissions.add(_perm('billing.view_invoice'))
        view = PersonViewSet.as_view({'get': 'permissions'})
        path = '/coredata/person/permissions/'
        data = self._call(view, 'get', path, invoice_viewer).data
        self.assertTrue(data['can_view'])
        self.assertFalse(data['can_change'])
        self.assertFalse(self._call(view, 'get', path, self.no_perms).data['can_view'])

    def test_person_permissions_action_open(self):
        view = PersonViewSet.as_view({'get': 'permissions'})
        self.assertEqual(self._call(view, 'get', '/coredata/person/permissions/', self.no_perms).status_code, 200)

    # MainPermission

    def test_main_permission_readable_by_authenticated(self):
        view = MainPermissionViewSet.as_view({'get': 'list'})
        self.assertEqual(self._call(view, 'get', '/coredata/main-permission/', self.no_perms).status_code, 200)

    def test_main_permission_write_only_canonical_superuser(self):
        update_view = MainPermissionViewSet.as_view({'patch': 'partial_update'})
        create_view = MainPermissionViewSet.as_view({'post': 'create'})
        delete_view = MainPermissionViewSet.as_view({'delete': 'destroy'})
        pk = self.main_permission.pk
        path = f'/coredata/main-permission/{pk}/'
        for user in (self.no_perms, self.all_main_perms, self.admin, self.residual_superuser):
            with self.subTest(user=user.username):
                self.assertEqual(
                    self._call(update_view, 'patch', path, user, {'is_default': True}, pk=pk).status_code, 403,
                )
                self.assertEqual(
                    self._call(create_view, 'post', '/coredata/main-permission/', user, {'name': 'x'}).status_code,
                    403,
                )
                self.assertEqual(self._call(delete_view, 'delete', path, user, pk=pk).status_code, 403)
        self.main_permission.refresh_from_db()
        self.assertFalse(self.main_permission.is_default)

        response = self._call(update_view, 'patch', path, self.superuser, {'all_recommended': True}, pk=pk)
        self.assertEqual(response.status_code, 200)
        self.main_permission.refresh_from_db()
        self.assertTrue(self.main_permission.all_recommended)


class StreetHolidayPermissionsTestCase(TestCase):
    """Carrers, tipus de via i festius (#2654): abans `DjangoModelPermissions` (o
    `DjangoModelPermissions | AddressPermission`) deixava llegir tothom i, amb l'OR,
    escriure a qui només llegia un mòdul d'adreces."""

    @classmethod
    def setUpTestData(cls):
        from coredata.models import Street, StreetType
        cls.no_perms = User.objects.create_user('no-perms-street-2654', 'no-perms-street-2654@example.com', 'x')
        cls.pricing_viewer = User.objects.create_user('pricing-street-2654', 'pricing-street-2654@example.com', 'x')
        cls.pricing_viewer.user_permissions.add(_perm('pricing.view_pricerate'))
        cls.meter_viewer = User.objects.create_user('meter-street-2654', 'meter-street-2654@example.com', 'x')
        cls.meter_viewer.user_permissions.add(_perm('service.view_meter'))
        cls.person_editor = User.objects.create_user('person-street-2654', 'person-street-2654@example.com', 'x')
        cls.person_editor.user_permissions.add(
            _perm('coredata.view_person'), _perm('coredata.add_person'), _perm('coredata.change_person'),
        )
        cls.street_viewer = User.objects.create_user('street-viewer-2654', 'street-viewer-2654@example.com', 'x')
        cls.street_viewer.user_permissions.add(_perm('coredata.view_street'))
        cls.street_editor = User.objects.create_user('street-editor-2654', 'street-editor-2654@example.com', 'x')
        cls.street_editor.user_permissions.add(_perm('coredata.view_street'), _perm('coredata.change_street'))
        cls.incident_viewer = User.objects.create_user('incident-holiday-2654', 'incident-holiday-2654@example.com', 'x')
        cls.incident_viewer.user_permissions.add(_perm('notification.view_incident'))
        cls.holiday_editor = User.objects.create_user('holiday-editor-2654', 'holiday-editor-2654@example.com', 'x')
        cls.holiday_editor.user_permissions.add(_perm('coredata.view_holiday'), _perm('coredata.add_holiday'))
        cls.street_type = StreetType.objects.create(name='Carrer prova 2654', abbreviation='CP')
        cls.street = Street.objects.create(name='Prova 2654', type=cls.street_type)
        cls.factory = APIRequestFactory()

    def _call(self, view, method, path, user, data=None, **kwargs):
        request = getattr(self.factory, method)(path, data or {}, format='json')
        force_authenticate(request, user=User.objects.get(pk=user.pk))
        return view(request, **kwargs)

    def test_street_read_needs_address_related_permission(self):
        from coredata.views.street_view import StreetViewSet
        list_view = StreetViewSet.as_view({'get': 'list'})
        for user in (self.no_perms, self.pricing_viewer):
            with self.subTest(user=user.username):
                self.assertEqual(self._call(list_view, 'get', '/coredata/street/', user).status_code, 403)
        for user in (self.street_viewer, self.meter_viewer, self.person_editor):
            with self.subTest(user=user.username):
                self.assertEqual(self._call(list_view, 'get', '/coredata/street/', user).status_code, 200)

    def test_street_write_needs_street_permission(self):
        from coredata.views.street_view import StreetViewSet
        update_view = StreetViewSet.as_view({'patch': 'partial_update'})
        pk = self.street.pk
        path = f'/coredata/street/{pk}/'
        # Abans l'OR amb AddressPermission deixava escriure amb view_street o change_person.
        for user in (self.street_viewer, self.person_editor, self.meter_viewer):
            with self.subTest(user=user.username):
                response = self._call(update_view, 'patch', path, user, {'name': 'Canviat'}, pk=pk)
                self.assertEqual(response.status_code, 403)
        response = self._call(update_view, 'patch', path, self.street_editor, {'name': 'Canviat'}, pk=pk)
        self.assertEqual(response.status_code, 200)

    def test_street_resolve_ids_follows_read_rule(self):
        from coredata.views.street_view import StreetViewSet
        view = StreetViewSet.as_view({'post': 'resolve_ids'})
        path = '/coredata/street/resolve-ids/'
        data = {'ids': [self.street.pk]}
        self.assertEqual(self._call(view, 'post', path, self.no_perms, data).status_code, 403)
        response = self._call(view, 'post', path, self.meter_viewer, data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item['id'] for item in response.data['streets']], [self.street.pk])

    def test_street_type_read_and_write(self):
        from coredata.views.street_view import StreetTypeViewSet
        list_view = StreetTypeViewSet.as_view({'get': 'list'})
        self.assertEqual(self._call(list_view, 'get', '/coredata/street-type/', self.no_perms).status_code, 403)
        self.assertEqual(self._call(list_view, 'get', '/coredata/street-type/', self.meter_viewer).status_code, 200)
        create_view = StreetTypeViewSet.as_view({'post': 'create'})
        response = self._call(create_view, 'post', '/coredata/street-type/', self.street_editor, {'name': 'X'})
        self.assertEqual(response.status_code, 403)

    def test_street_permissions_action_open(self):
        from coredata.views.street_view import StreetViewSet
        view = StreetViewSet.as_view({'get': 'permissions'})
        self.assertEqual(self._call(view, 'get', '/coredata/street/permissions/', self.no_perms).status_code, 200)

    def test_holiday_read(self):
        from coredata.views.holiday_view import HolidayViewSet
        list_view = HolidayViewSet.as_view({'get': 'list'})
        self.assertEqual(self._call(list_view, 'get', '/coredata/holiday/', self.no_perms).status_code, 403)
        for user in (self.incident_viewer, self.holiday_editor):
            with self.subTest(user=user.username):
                self.assertEqual(self._call(list_view, 'get', '/coredata/holiday/', user).status_code, 200)

    def test_holiday_write_needs_holiday_permission(self):
        from coredata.views.holiday_view import HolidayViewSet
        create_view = HolidayViewSet.as_view({'post': 'create'})
        data = {'date': '2026-12-25', 'name': 'Nadal'}
        self.assertEqual(self._call(create_view, 'post', '/coredata/holiday/', self.incident_viewer, data).status_code, 403)
        self.assertEqual(self._call(create_view, 'post', '/coredata/holiday/', self.holiday_editor, data).status_code, 201)


class ReturnReasonPermissionsTestCase(TestCase):
    """Motius de devolució (#3116): lectura amb el permís del model o de cobraments/factures."""

    @classmethod
    def setUpTestData(cls):
        cls.no_perms = User.objects.create_user('no-perms-3116', 'no-perms-3116@example.com', 'x')
        cls.payment_viewer = User.objects.create_user('payment-viewer-3116', 'payment-viewer-3116@example.com', 'x')
        cls.payment_viewer.user_permissions.add(_perm('billing.view_payment'))
        cls.factory = APIRequestFactory()

    def _get(self, user):
        from coredata.views.return_reason_view import ReturnReasonViewSet
        request = self.factory.get('/coredata/return-reason/')
        force_authenticate(request, user=User.objects.get(pk=user.pk))
        return ReturnReasonViewSet.as_view({'get': 'list'})(request)

    def test_return_reason_read(self):
        self.assertEqual(self._get(self.no_perms).status_code, 403)
        self.assertEqual(self._get(self.payment_viewer).status_code, 200)
