"""Talls públics (tiquet 3684): `GET /ov/supply-cuts/` i l'Excel de la pantalla de talls.

Totes les dades són inventades.
"""
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext
from openpyxl import load_workbook
from rest_framework.test import APIClient

from contract.models import Contract, ContractStatus
from coredata.models import Address, City, ConfigProject, Country, Street, StreetNumber, StreetType
from service.models import (
    Connection,
    Exploitation,
    SupplyCut,
    SupplyCutCause,
    SupplyCutStatus,
    SupplyPoint,
)
from service.utils import supply_cut_service
from service.utils.supply_cut_public_service import (
    EXCEL_CELL_MAX, PUBLIC_FIELDS, public_addresses, split_for_cells,
)


class PublicSupplyCutsMixin:
    @classmethod
    def build_catalog(cls):
        # El catàleg el sembren les migracions: s'hi fixen els valors que cal.
        def cause(token, name, temporary):
            obj, _ = SupplyCutCause.objects.get_or_create(token=token, defaults={'name': name})
            obj.is_temporary = temporary
            obj.save()
            return obj

        def status(token, name, review=False):
            obj, _ = SupplyCutStatus.objects.get_or_create(token=token, defaults={'name': name})
            obj.requires_review = review
            obj.save()
            return obj

        cls.cause_planned = cause('Planificada', 'Planificada', True)
        cls.cause_accidental = cause('Accidental', 'Accidental', True)
        cls.cause_permanent = cause('1', 'Impagament de Factures', False)
        cls.st_planned = status('0', 'Planificat')
        cls.st_active = status('1', 'Actiu')
        cls.st_finished = status('2', 'Acabat')
        cls.st_cancelled = status('3', 'Cancel·lat')
        cls.st_conflict = status('5', 'Conflicte', review=True)
        ConfigProject.objects.update_or_create(
            token='supply_cut_status_closed_tokens', defaults={'value': '2,3'})

        cls.country = Country.objects.create(name='Pais de prova', iso_code='XX')
        cls.city = City.objects.create(name='Ciutat de prova', token='CIU-TEST')
        cls.street_type = StreetType.objects.first() or StreetType.objects.create(name='Carrer', abbreviation='C')
        cls.street_type.abbreviation = cls.street_type.abbreviation or 'C'
        cls.street_type.save()
        cls.street_a = Street.objects.create(name='Carrer Prova A', city=cls.city, type=cls.street_type)
        cls.street_b = Street.objects.create(name='Carrer Prova B', city=cls.city, type=cls.street_type)
        cls.expl_1 = Exploitation.objects.create(token='EXP-T1', name='Explotacio de prova 1')
        cls.expl_2 = Exploitation.objects.create(token='EXP-T2', name='Explotacio de prova 2')
        # El senyal de desar un contracte llegeix l'estat de baixa.
        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': 'baixa-test'})
        cls._counter = 0

    @classmethod
    def make_point(cls, street=None, number=None, number_end=None, exploitation=None, with_address=True,
                   connection=None):
        cls._counter += 1
        address = None
        if with_address and street is not None:
            street_number = StreetNumber.objects.create(street=street, number=number, number_end=number_end)
            address = Address.objects.create(
                street=street, street_number=street_number, city=cls.city, country=cls.country,
                floor='3', door='B', stair='E', building='Edifici secret',
            )
        connection_obj = connection or Connection.objects.create(
            token=f'CON-T{cls._counter}', exploitation=exploitation, code_gis=f'GIS-T{cls._counter}')
        return SupplyPoint.objects.create(
            token=f'SP-T{cls._counter}', address=address, connection=connection_obj, is_active=True)

    @classmethod
    def make_cut(cls, points=(), cause=None, status=None, connec_ids=None, source=SupplyCut.SOURCE_GISWATER,
                 date_start=None, date_end=None, **extra):
        cls._counter += 1
        cut = SupplyCut.objects.create(
            token=f'CUT-T{cls._counter}',
            cause=cause if cause is not None else cls.cause_accidental,
            status=status if status is not None else cls.st_active,
            source=source,
            giswater_connec_ids=connec_ids,
            date_start=date_start or timezone.now() - timedelta(hours=1),
            date_end=date_end,
            **extra,
        )
        cut.supply_points.set(points)
        return cut


class PublicSupplyCutsQuerysetTests(PublicSupplyCutsMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        cls.sp1 = cls.make_point(cls.street_a, 2, exploitation=cls.expl_1)
        cls.sp2 = cls.make_point(cls.street_a, 8, exploitation=cls.expl_1)
        cls.sp3 = cls.make_point(cls.street_b, 5, exploitation=cls.expl_2)

    def ids(self, **kwargs):
        return set(supply_cut_service.public_supply_cuts(**kwargs).values_list('id', flat=True))

    def test_two_points_in_customers_is_public(self):
        cut = self.make_cut([self.sp1, self.sp2], connec_ids=None)
        self.assertIn(cut.id, self.ids())

    def test_one_point_but_three_connections_is_public(self):
        cut = self.make_cut([self.sp1], connec_ids=['a', 'b', 'c'])
        self.assertIn(cut.id, self.ids())

    def test_one_point_and_one_or_null_connection_is_not_public(self):
        one = self.make_cut([self.sp1], connec_ids=['a'])
        null = self.make_cut([self.sp1], connec_ids=None)
        empty = self.make_cut([self.sp1], connec_ids=[])
        self.assertTrue({one.id, null.id, empty.id}.isdisjoint(self.ids()))

    def test_connec_ids_that_are_not_a_list_do_not_break(self):
        json_null = self.make_cut([self.sp1], connec_ids=None)
        SupplyCut.objects.filter(pk=json_null.pk).update(giswater_connec_ids='scalar text')
        as_object = self.make_cut([self.sp1], connec_ids={'a': 1, 'b': 2})
        as_number = self.make_cut([self.sp1], connec_ids=7)
        ok = self.make_cut([self.sp1, self.sp2], connec_ids={'a': 1})
        ids = self.ids()
        self.assertEqual(ids & {json_null.id, as_object.id, as_number.id}, set())
        self.assertIn(ok.id, ids)
        # I les files es generen sense error.
        from service.utils.supply_cut_public_service import build_public_rows, public_supply_cuts_queryset
        rows = build_public_rows(public_supply_cuts_queryset())
        self.assertIsNone([r for r in rows if r['id'] == ok.id][0]['affected_connections'])

    def test_manual_source_is_not_public(self):
        cut = self.make_cut([self.sp1, self.sp2], source=SupplyCut.SOURCE_MANUAL)
        self.assertNotIn(cut.id, self.ids())

    def test_permanent_cause_is_not_public(self):
        cut = self.make_cut([self.sp1, self.sp2], cause=self.cause_permanent)
        self.assertNotIn(cut.id, self.ids())

    def test_without_cause_is_not_public(self):
        cut = self.make_cut([self.sp1, self.sp2])
        SupplyCut.objects.filter(pk=cut.pk).update(cause=None)
        self.assertNotIn(cut.id, self.ids())

    def test_without_status_is_not_public(self):
        cut = self.make_cut([self.sp1, self.sp2])
        SupplyCut.objects.filter(pk=cut.pk).update(status=None)
        self.assertNotIn(cut.id, self.ids())

    def test_closed_statuses_are_not_public(self):
        finished = self.make_cut([self.sp1, self.sp2], status=self.st_finished)
        cancelled = self.make_cut([self.sp1, self.sp2], status=self.st_cancelled)
        self.assertTrue({finished.id, cancelled.id}.isdisjoint(self.ids()))

    def test_closed_tokens_come_from_config(self):
        ConfigProject.objects.filter(token='supply_cut_status_closed_tokens').update(value='2,3,1')
        cut = self.make_cut([self.sp1, self.sp2], status=self.st_active)
        self.assertNotIn(cut.id, self.ids())

    def test_conflict_and_review_are_not_public(self):
        conflict = self.make_cut([self.sp1, self.sp2], status=self.st_conflict)
        review = self.make_cut([self.sp1, self.sp2], requires_review=True)
        inactive = self.make_cut([self.sp1, self.sp2], is_active=False)
        self.assertTrue({conflict.id, review.id, inactive.id}.isdisjoint(self.ids()))

    def test_stale_planned_is_not_public_and_matches_stale_logic(self):
        past = timezone.now() - timedelta(days=1)
        future = timezone.now() + timedelta(days=1)
        no_end = self.make_cut([self.sp1, self.sp2], status=self.st_planned, cause=self.cause_planned)
        ended = self.make_cut([self.sp1, self.sp2], status=self.st_planned, cause=self.cause_planned, date_end=past)
        valid = self.make_cut([self.sp1, self.sp2], status=self.st_planned, cause=self.cause_planned, date_end=future)
        ids = self.ids()
        self.assertNotIn(no_end.id, ids)
        self.assertNotIn(ended.id, ids)
        self.assertIn(valid.id, ids)
        for cut, public in ((no_end, False), (ended, False), (valid, True)):
            self.assertEqual(supply_cut_service.planned_cut_is_stale(cut), not public)

    def test_active_accidental_without_end_date_is_public(self):
        cut = self.make_cut([self.sp1, self.sp2], cause=self.cause_accidental, status=self.st_active)
        self.assertIsNone(cut.date_end)
        self.assertIn(cut.id, self.ids())

    def test_exploitation_filter_does_not_shrink_point_count(self):
        cut = self.make_cut([self.sp1, self.sp3])
        self.assertIn(cut.id, self.ids(exploitation_id=self.expl_1.id))
        self.assertIn(cut.id, self.ids(exploitation_id=self.expl_2.id))
        self.assertIn(cut.id, self.ids(exploitation_token='EXP-T2'))
        self.assertEqual(
            supply_cut_service.public_supply_cuts(exploitation_id=self.expl_1.id).get(pk=cut.pk).affected_points, 2)
        other = self.make_cut([self.sp1, self.sp2])
        self.assertNotIn(other.id, self.ids(exploitation_id=self.expl_2.id))


class PublicSupplyCutsAddressTests(PublicSupplyCutsMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()

    def test_range_without_floor_door_stair_building(self):
        points = [
            self.make_point(self.street_a, 4),
            self.make_point(self.street_a, 10, 12),
            self.make_point(self.street_b, 3),
            self.make_point(self.street_b, 3),
        ]
        lines = public_addresses(points)
        abbreviation = self.street_type.abbreviation
        self.assertEqual(lines, [
            f'{abbreviation}. Carrer Prova A 4-12',
            f'{abbreviation}. Carrer Prova B 3',
        ])
        joined = ' '.join(lines)
        for forbidden in ('Edifici', '3B', 'Escala'):
            self.assertNotIn(forbidden, joined)

    def test_same_street_name_in_different_cities_is_not_merged(self):
        other_city = City.objects.create(name='Altra ciutat', token='CIU-ALT')
        twin = Street.objects.create(name='Carrer Prova A', city=other_city, type=self.street_type)
        points = [self.make_point(self.street_a, 2), self.make_point(twin, 40)]
        abbreviation = self.street_type.abbreviation
        self.assertEqual(public_addresses(points), [
            f'{abbreviation}. Carrer Prova A (Altra ciutat) 40',
            f'{abbreviation}. Carrer Prova A (Ciutat de prova) 2',
        ])
        # Dos punts del mateix carrer (mateix id) continuen formant un sol rang.
        same = [self.make_point(self.street_a, 2), self.make_point(self.street_a, 6)]
        self.assertEqual(public_addresses(same), [f'{abbreviation}. Carrer Prova A 2-6'])

    def test_street_without_number_and_null_addresses(self):
        no_number = self.make_point(self.street_a, None)
        no_address = self.make_point(with_address=False)
        street_less = self.make_point(self.street_a, 5)
        Address.objects.filter(pk=street_less.address_id).update(street=None)
        street_less.refresh_from_db()
        lines = public_addresses([no_number, no_address, street_less])
        self.assertEqual(lines, [f'{self.street_type.abbreviation}. Carrer Prova A'])


class PublicSupplyCutsApiTests(PublicSupplyCutsMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        cls.sp1 = cls.make_point(cls.street_a, 2, exploitation=cls.expl_1)
        cls.sp2 = cls.make_point(cls.street_a, 8, exploitation=cls.expl_1)
        cls.sp3 = cls.make_point(cls.street_b, 5, exploitation=cls.expl_2)
        cls.cut = cls.make_cut(
            [cls.sp1, cls.sp2], cause=cls.cause_accidental, status=cls.st_active, connec_ids=['a', 'b', 'c'],
            exec_start=timezone.now() - timedelta(minutes=30),
        )
        cls.cut_2 = cls.make_cut(
            [cls.sp3, cls.sp1], cause=cls.cause_planned, status=cls.st_planned,
            date_end=timezone.now() + timedelta(days=2), date_start=timezone.now() + timedelta(days=1),
        )
        cls.hidden = cls.make_cut([cls.sp1], connec_ids=['a'])
        cls.ov_user = User.objects.create_user(username='ov-cuts-test', password='not-used')
        cls.ov_user.groups.add(Group.objects.get_or_create(name='ov')[0])
        cls.plain_user = User.objects.create_user(username='plain-cuts-test', password='not-used')
        cls.url = reverse('supply-cuts-ov')

    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def get_ov(self, **params):
        self.client.force_authenticate(self.ov_user)
        return self.client.get(self.url, params)

    def test_permissions(self):
        self.assertIn(self.client.get(self.url).status_code, (401, 403))
        self.client.force_authenticate(self.plain_user)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.get_ov().status_code, 200)

    def ov_ids(self):
        return {r['id'] for r in self.get_ov(limit=100).data['results']}

    def test_30_day_window_in_endpoint(self):
        now = timezone.now()
        recent = self.make_cut([self.sp1, self.sp2], date_start=now - timedelta(days=29))
        old = self.make_cut([self.sp1, self.sp2], date_start=now - timedelta(days=31))
        future = self.make_cut([self.sp1, self.sp2], date_start=now + timedelta(days=5))
        old_active = self.make_cut([self.sp1, self.sp2], status=self.st_active, date_start=now - timedelta(days=90))
        ids = self.ov_ids()
        self.assertIn(recent.id, ids)
        self.assertIn(future.id, ids)
        self.assertNotIn(old.id, ids)
        self.assertNotIn(old_active.id, ids)

    def test_window_uses_effective_start(self):
        now = timezone.now()
        # exec_start (real) preval sobre date_start (previsió).
        started_recently = self.make_cut(
            [self.sp1, self.sp2], date_start=now - timedelta(days=60), exec_start=now - timedelta(days=2))
        started_long_ago = self.make_cut(
            [self.sp1, self.sp2], date_start=now - timedelta(days=2), exec_start=now - timedelta(days=60))
        ids = self.ov_ids()
        self.assertIn(started_recently.id, ids)
        self.assertNotIn(started_long_ago.id, ids)

    def test_window_setting(self):
        cut = self.make_cut([self.sp1, self.sp2], date_start=timezone.now() - timedelta(days=10))
        with override_settings(PUBLIC_SUPPLY_CUTS_DAYS=5):
            self.assertNotIn(cut.id, self.ov_ids())
        with override_settings(PUBLIC_SUPPLY_CUTS_DAYS=15):
            self.assertIn(cut.id, self.ov_ids())

    def test_window_is_not_a_request_parameter(self):
        old = self.make_cut([self.sp1, self.sp2], date_start=timezone.now() - timedelta(days=31))
        data = self.get_ov(limit=100, days=365, now='2000-01-01').data
        self.assertNotIn(old.id, {r['id'] for r in data['results']})

    def test_partial_addresses_uses_represented_connections(self):
        shared = Connection.objects.create(token='CON-SH', code_gis='GIS-SH', exploitation=self.expl_1)
        p1 = self.make_point(self.street_a, 30, connection=shared)
        p2 = self.make_point(self.street_a, 32, connection=shared)
        missing = self.make_cut([p1, p2], connec_ids=['GIS-SH', 'GIS-MISSING'])
        complete = self.make_cut([p1, p2], connec_ids=['GIS-SH'])
        rows = {r['id']: r for r in self.get_ov(limit=100).data['results']}
        # Giswater envia A i B, però només existeix A (amb dos punts): parcial.
        self.assertTrue(rows[missing.id]['partial_addresses'])
        self.assertEqual(rows[missing.id]['affected_supply_points'], 2)
        # Dos punts d'una mateixa connexió no són dues connexions.
        self.assertFalse(rows[complete.id]['partial_addresses'])

    def test_invalid_exploitation_returns_400(self):
        for value in ('\u00b2', 'abc', '1.5'):
            self.assertEqual(self.get_ov(exploitation=value).status_code, 400)

    def test_read_only(self):
        self.client.force_authenticate(self.ov_user)
        self.assertEqual(self.client.post(self.url, {}).status_code, 405)

    def test_response_shape_and_content(self):
        response = self.get_ov()
        self.assertEqual(response.data['count'], 2)
        results = response.data['results']
        self.assertEqual([r['id'] for r in results], [self.cut_2.id, self.cut.id])  # la data d'inici més recent primer
        first = results[1]
        self.assertEqual(set(first), set(PUBLIC_FIELDS))
        self.assertEqual(first['cause'], self.cause_accidental.name)
        self.assertEqual(first['status'], 'Actiu')
        self.assertEqual(first['affected_supply_points'], 2)
        self.assertEqual(first['affected_connections'], 3)
        self.assertTrue(first['partial_addresses'])
        self.assertIsNotNone(first['date_end_label'])
        self.assertEqual(first['exploitations'], [{'id': self.expl_1.id, 'name': self.expl_1.name}])
        self.assertEqual(first['addresses'], [f'{self.street_type.abbreviation}. Carrer Prova A 2-8'])
        second = results[0]
        self.assertIsNone(second['date_end_label'])
        self.assertIsNone(second['affected_connections'])
        self.assertFalse(second['partial_addresses'])
        self.assertEqual(len(second['exploitations']), 2)

    def test_end_date_label_is_translated(self):
        # L'esperat es calcula amb el mateix msgid: no depèn que els .mo estiguin compilats.
        with translation.override('ca'):
            expected = gettext('No forecast end date')
            response = self.get_ov()
        self.assertEqual(response.data['results'][1]['date_end_label'], expected)

    def test_no_forbidden_fields(self):
        text = self.get_ov().content.decode()
        for forbidden in (
            'holder', 'supply_point_id', 'supply_point_ids', 'latitude', 'longitude',
            'token', 'giswater_connec_ids', 'Edifici secret', 'SP-T', 'CON-T', 'GIS-T',
        ):
            self.assertNotIn(forbidden, text)

    def test_exploitation_filter(self):
        only_two = self.get_ov(exploitation=self.expl_2.id).data
        self.assertEqual([r['id'] for r in only_two['results']], [self.cut_2.id])
        by_token = self.get_ov(exploitation_token='EXP-T1').data
        self.assertEqual(by_token['count'], 2)
        self.assertEqual(self.get_ov(exploitation='abc').status_code, 400)

    def test_newest_start_first_and_without_date_last(self):
        now = timezone.now()
        SupplyCut.objects.filter(pk=self.cut.pk).update(date_start=now - timedelta(days=3))
        no_date = self.make_cut([self.sp1, self.sp2])
        SupplyCut.objects.filter(pk=no_date.pk).update(date_start=None)
        recent = self.make_cut([self.sp1, self.sp2], date_start=now - timedelta(days=1))
        same_day_a = self.make_cut([self.sp1, self.sp2], date_start=now - timedelta(days=2))
        same_day_b = self.make_cut([self.sp1, self.sp2], date_start=now - timedelta(days=2))
        ids = [r['id'] for r in self.get_ov(limit=100).data['results']]
        self.assertEqual(
            ids, [self.cut_2.id, recent.id, same_day_b.id, same_day_a.id, self.cut.id, no_date.id])

    def make_contracts(self):
        def status(token):
            return ContractStatus.objects.get_or_create(token=token, defaults={'name': token})[0]

        ConfigProject.objects.update_or_create(token='contract_active_token', defaults={'value': 'alta-test'})
        active, closed = status('alta-test'), status('baixa-test')

        def contract(number, default=None, linked=(), status=active, is_active=True):
            obj = Contract.objects.create(
                token=number, supply_point_default=default, status=status, is_active=is_active)
            obj.supply_points.set(linked)

        # sp1 i sp2 són de l'explotació 1; sp3, de la 2.
        contract('N-3', default=self.sp3)
        contract('N-1', default=self.sp1, linked=[self.sp1, self.sp2])  # per les dues relacions
        contract('N-2', linked=[self.sp2])
        contract('N-BAIXA', default=self.sp1, status=closed)
        contract('N-INACTIU', linked=[self.sp1], is_active=False)

    def rows_by_id(self, **params):
        return {r['id']: r for r in self.get_ov(limit=100, **params).data['results']}

    def test_affected_contracts(self):
        self.make_contracts()
        rows = self.rows_by_id()
        # Només vigents, sense repetits i ordenats.
        self.assertEqual(rows[self.cut.id]['contracts'], ['N-1', 'N-2'])
        self.assertEqual(rows[self.cut_2.id]['contracts'], ['N-1', 'N-3'])

    def test_affected_contracts_follow_exploitation_filter(self):
        self.make_contracts()
        for params in ({'exploitation': self.expl_2.id}, {'exploitation_token': 'EXP-T2'}):
            self.assertEqual(self.rows_by_id(**params)[self.cut_2.id]['contracts'], ['N-3'])
        self.assertEqual(self.rows_by_id(exploitation=self.expl_1.id)[self.cut_2.id]['contracts'], ['N-1'])

    def test_no_contracts_without_active_status_config(self):
        self.make_contracts()
        ConfigProject.objects.filter(token='contract_active_token').delete()
        self.assertEqual([r['contracts'] for r in self.rows_by_id().values()], [[], []])

    def test_pagination(self):
        data = self.get_ov(limit=1).data
        self.assertEqual((data['count'], data['limit'], data['total_pages'], len(data['results'])), (2, 1, 2, 1))
        self.assertEqual(self.get_ov(page=9).status_code, 400)

    def test_no_n_plus_one(self):
        self.make_contracts()
        self.client.force_authenticate(self.ov_user)
        self.client.get(self.url)
        with CaptureQueriesContext(connection) as small:
            self.client.get(self.url)
        for _ in range(4):
            points = [self.make_point(self.street_a, 1, exploitation=self.expl_1),
                      self.make_point(self.street_b, 1, exploitation=self.expl_2)]
            self.make_cut(points)
            for point in points:
                Contract.objects.create(
                    token=f'N-{point.token}', supply_point_default=point,
                    status=ContractStatus.objects.get(token='alta-test'))
        cache.clear()
        with CaptureQueriesContext(connection) as large:
            self.client.get(self.url)
        self.assertLessEqual(len(large), len(small) + 1)


class PublicSupplyCutsExcelTests(PublicSupplyCutsMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        cls.sp1 = cls.make_point(cls.street_a, 2, exploitation=cls.expl_1)
        cls.sp2 = cls.make_point(cls.street_a, 8, exploitation=cls.expl_1)
        cls.sp3 = cls.make_point(cls.street_b, 5, exploitation=cls.expl_2)
        cls.make_cut([cls.sp1, cls.sp2])
        cls.make_cut([cls.sp3, cls.sp1], cause=cls.cause_planned, status=cls.st_planned,
                     date_end=timezone.now() + timedelta(days=2))
        cls.make_cut([cls.sp1], connec_ids=['a'])
        cls.make_cut([cls.sp1, cls.sp2], date_start=timezone.now() - timedelta(days=45))  # fora de la finestra
        cls.reader = User.objects.create_user(username='cuts-reader-test', password='not-used')
        cls.reader.user_permissions.add(Permission.objects.get(codename='view_supplycut', content_type__app_label='service'))
        cls.nobody = User.objects.create_user(username='cuts-nobody-test', password='not-used')
        cls.ov_user = User.objects.create_user(username='cuts-ov-test', password='not-used')
        cls.ov_user.groups.add(Group.objects.get_or_create(name='ov')[0])
        cls.url = reverse('supplycut-export-public-xlsx')

    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def rows(self, response):
        workbook = load_workbook(BytesIO(response.content))
        return list(workbook.active.iter_rows(values_only=True))

    def test_permissions(self):
        self.assertIn(self.client.get(self.url).status_code, (401, 403))
        self.client.force_authenticate(self.nobody)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_authenticate(self.reader)
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_same_rows_as_ov_endpoint(self):
        self.client.force_authenticate(self.ov_user)
        api_count = self.client.get(reverse('supply-cuts-ov')).data['count']
        self.client.force_authenticate(self.reader)
        response = self.client.get(self.url)
        self.assertTrue(response['Content-Type'].startswith('application/vnd.openxmlformats'))
        rows = self.rows(response)
        self.assertEqual(len(rows) - 1, api_count)
        self.assertEqual(api_count, 2)  # el tall de fa 45 dies no hi és
        self.assertEqual(len(rows[0]), len(PUBLIC_FIELDS))

    def test_excel_respects_30_day_window_like_endpoint(self):
        now = timezone.now()
        recent = self.make_cut([self.sp1, self.sp2], date_start=now - timedelta(days=29))
        old = self.make_cut([self.sp1, self.sp2], date_start=now - timedelta(days=31))
        old_active = self.make_cut([self.sp1, self.sp2], date_start=now - timedelta(days=90))
        future = self.make_cut([self.sp1, self.sp2], date_start=now + timedelta(days=3))
        self.client.force_authenticate(self.reader)
        excel_ids = {row[0] for row in self.rows(self.client.get(self.url))[1:]}
        self.client.force_authenticate(self.ov_user)
        api_ids = {r['id'] for r in self.client.get(reverse('supply-cuts-ov'), {'limit': 100}).data['results']}
        self.assertEqual(excel_ids, api_ids)
        self.assertTrue({recent.id, future.id} <= excel_ids)
        self.assertTrue({old.id, old_active.id}.isdisjoint(excel_ids))

    def test_excel_has_same_contracts_as_endpoint(self):
        ConfigProject.objects.update_or_create(token='contract_active_token', defaults={'value': 'alta-test'})
        active = ContractStatus.objects.get_or_create(token='alta-test', defaults={'name': 'Alta'})[0]
        for number, point in (('N-1', self.sp1), ('N-3', self.sp3)):
            Contract.objects.create(token=number, supply_point_default=point, status=active)
        for params in ({}, {'exploitation': self.expl_2.id}):
            self.client.force_authenticate(self.ov_user)
            api = self.client.get(reverse('supply-cuts-ov'), params).data['results']
            self.client.force_authenticate(self.reader)
            excel = self.rows(self.client.get(self.url, params))[1:]
            self.assertEqual(
                {row[0]: (row[-1] or '').split() for row in excel},
                {row['id']: row['contracts'] for row in api})

    def test_excel_keeps_contract_numbers_as_literal_text(self):
        ConfigProject.objects.update_or_create(token='contract_active_token', defaults={'value': 'alta-test'})
        active = ContractStatus.objects.get_or_create(token='alta-test', defaults={'name': 'Alta'})[0]
        numbers = ['-A123', '=1+1']
        for number in numbers:
            Contract.objects.create(token=number, supply_point_default=self.sp3, status=active)
        self.client.force_authenticate(self.reader)
        response = self.client.get(self.url, {'exploitation': self.expl_2.id})
        cell = list(load_workbook(BytesIO(response.content)).active.rows)[1][-1]
        self.assertEqual((cell.value, cell.data_type), ('\n'.join(sorted(numbers)), 's'))

    def test_excel_does_not_truncate_a_chunk_at_the_cell_limit(self):
        number = '-' + 'A' * (EXCEL_CELL_MAX - 1)
        self.client.force_authenticate(self.reader)
        with patch('service.utils.supply_cut_public_service.public_contracts', return_value=[number]):
            rows = self.rows(self.client.get(self.url))[1:]
        self.assertEqual({row[-1] for row in rows}, {number})

    def test_long_contract_list_is_split_not_truncated(self):
        self.assertEqual(split_for_cells([]), [''])
        self.assertEqual(split_for_cells(['AA', 'BB', 'CC'], limit=5), ['AA\nBB', 'CC'])

    def test_exploitation_filter_and_headers_translated(self):
        self.client.force_authenticate(self.reader)
        with translation.override('ca'):
            expected = gettext('Cause')
            response = self.client.get(self.url, {'exploitation': self.expl_2.id})
        rows = self.rows(response)
        self.assertEqual(len(rows) - 1, 1)
        self.assertEqual(rows[0][1], expected)
        self.assertEqual(self.client.get(self.url, {'exploitation': 'x'}).status_code, 400)
        self.assertEqual(self.client.get(self.url, {'exploitation': '\u00b2'}).status_code, 400)
