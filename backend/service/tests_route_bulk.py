"""Tests de rutes: la posició de ruta és del punt de subministrament (no de la
finca). Ruta dels punts, assignació (un punt, finca o bateria), afegir carrer,
importació i còpia (opscript) de les posicions de les finques als punts."""
import importlib
import io

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from coredata.models import City, Street, StreetNumber
from service.models import Cluster, ClusterNozzle, Property, Route, RoutePosition, SupplyPoint
from service.serializers.route_serializer import RoutePositionSerializer
from service.utils import route_bulk_service
from service.utils.route_scope import (
    effective_route,
    position_supply_points_q,
    route_supply_points_q,
    serialize_effective_route,
    without_route_q,
)
from service.views.route_position_view import RoutePositionViewSet
from service.views.route_view import RouteViewSet


def _file(content, name='rutes.csv'):
    buf = io.BytesIO(content.encode('utf-8-sig'))
    buf.name = name
    return buf


class RouteTestMixin:
    def setUp(self):
        self.city = City.objects.create(token='C1', name='Ciutat')
        self.street = Street.objects.create(name='Major', token='ST-MAJOR', city=self.city)
        self.monthly = Route.objects.create(token='M1', name='Mensual')
        self.quarterly = Route.objects.create(token='T1', name='Trimestral')

    def make_property(self, token, number=None, street_number=None):
        if street_number is None and number is not None:
            street_number = StreetNumber.objects.create(street=self.street, number=number)
        return Property.objects.create(
            token=token,
            address_street=self.street,
            address_street_number=street_number,
            address_city=self.city,
        )

    def make_position(self, route, position):
        return RoutePosition.objects.create(route=route, position=position, token=f'{route.token}_{position}')

    def make_cluster(self, token, supply_points):
        cluster = Cluster.objects.create(token=token)
        for index, supply_point in enumerate(supply_points, start=1):
            nozzle = ClusterNozzle.objects.create(cluster=cluster, token=f'{token}/{index}', col=index, row=1)
            supply_point.cluster_nozzle = nozzle
            supply_point.save(update_fields=['cluster_nozzle'])
        return cluster


class TestRouteScope(RouteTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.position = self.make_position(self.quarterly, 1)
        self.monthly_position = self.make_position(self.monthly, 1)
        self.prop = self.make_property('P1', 1)
        self.sp_quarterly = SupplyPoint.objects.create(token='SP1', property=self.prop, route_position=self.position)
        self.sp_monthly = SupplyPoint.objects.create(token='SP2', property=self.prop,
                                                     route_position=self.monthly_position)
        self.sp_orphan = SupplyPoint.objects.create(token='SP3')
        # La posició de la finca és només una còpia històrica: no compta.
        old_prop = self.make_property('POLD', 2)
        Property.objects.filter(id=old_prop.id).update(route_position=self.position)
        self.sp_property_only = SupplyPoint.objects.create(token='SP4', property=old_prop)

    def test_route_membership_ignores_property(self):
        quarterly_ids = set(SupplyPoint.objects.filter(route_supply_points_q(self.quarterly)).values_list('id', flat=True))
        monthly_ids = set(SupplyPoint.objects.filter(route_supply_points_q(self.monthly)).values_list('id', flat=True))
        self.assertEqual(quarterly_ids, {self.sp_quarterly.id})
        self.assertEqual(monthly_ids, {self.sp_monthly.id})

    def test_position_membership_and_without_route(self):
        ids = set(SupplyPoint.objects.filter(position_supply_points_q(self.monthly_position)).values_list('id', flat=True))
        self.assertEqual(ids, {self.sp_monthly.id})
        orphans = set(SupplyPoint.objects.filter(without_route_q()).values_list('id', flat=True))
        self.assertEqual(orphans, {self.sp_orphan.id, self.sp_property_only.id})

    def test_route_helpers(self):
        self.assertEqual(effective_route(self.sp_quarterly), self.quarterly)
        self.assertEqual(effective_route(self.sp_monthly), self.monthly)
        self.assertIsNone(effective_route(self.sp_orphan))
        self.assertIsNone(effective_route(self.sp_property_only))
        data = serialize_effective_route(self.sp_monthly)
        self.assertEqual(data['route_token'], 'M1')
        self.assertNotIn('inherited', data)

    def test_route_counts(self):
        from service.utils.route_positions_service import route_count_total_readings
        self.assertEqual(route_count_total_readings(self.quarterly), 1)
        self.assertEqual(route_count_total_readings(self.monthly), 1)

    def test_position_serializer_lists_supply_points(self):
        data = RoutePositionSerializer(self.monthly_position).data
        self.assertEqual([sp['token'] for sp in data['supply_points']], ['SP2'])
        self.assertEqual(data['supply_points'][0]['property']['token'], 'P1')
        self.assertEqual([p['token'] for p in data['properties']], ['P1'])

    def test_position_update_replaces_supply_points(self):
        serializer = RoutePositionSerializer(
            self.position, data={'supply_points_ids': [self.sp_orphan.id]}, partial=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()
        self.sp_quarterly.refresh_from_db()
        self.sp_orphan.refresh_from_db()
        self.assertIsNone(self.sp_quarterly.route_position)
        self.assertEqual(self.sp_orphan.route_position, self.position)
        # El punt d'una altra posició no es toca i ningú canvia de finca.
        self.sp_monthly.refresh_from_db()
        self.assertEqual(self.sp_monthly.route_position, self.monthly_position)
        self.assertEqual(self.sp_quarterly.property, self.prop)

    def test_position_create_with_property_and_cluster(self):
        cluster = self.make_cluster('BAT', [self.sp_orphan])
        serializer = RoutePositionSerializer(data={
            'route_id': self.monthly.id, 'position': 2,
            'property_ids': [self.prop.id], 'cluster_ids': [cluster.id],
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)
        position = serializer.save()
        self.assertEqual(
            set(position.supply_points.values_list('token', flat=True)), {'SP1', 'SP2', 'SP3'})
        # La posició mensual s'ha quedat buida i s'elimina.
        self.assertFalse(RoutePosition.objects.filter(id=self.monthly_position.id).exists())


class TestAssignSupplyPoints(RouteTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.position = self.make_position(self.quarterly, 1)
        self.make_position(self.monthly, 1)
        self.make_position(self.monthly, 2)
        self.prop = self.make_property('P1', 1)
        self.sp_a = SupplyPoint.objects.create(token='SPA', property=self.prop, route_position=self.position)
        self.sp_b = SupplyPoint.objects.create(token='SPB', property=self.prop, route_position=self.position)

    def test_assign_new_position_and_remove(self):
        route_bulk_service.set_supply_point_route(self.sp_a, self.monthly)
        self.sp_a.refresh_from_db()
        new_position = self.sp_a.route_position
        self.assertEqual(new_position.route, self.monthly)
        self.assertEqual(new_position.position, 3)
        # Sense adreça pròpia del punt, la posició nova agafa la de la finca.
        self.assertEqual(new_position.address_street, self.street)

        route_bulk_service.set_supply_point_route(self.sp_b, None)
        self.sp_b.refresh_from_db()
        self.assertIsNone(self.sp_b.route_position)
        # La posició trimestral s'ha quedat sense punts i s'elimina.
        self.assertFalse(RoutePosition.objects.filter(id=self.position.id).exists())

    def test_assign_at_position_shifts_following(self):
        route_bulk_service.set_supply_point_route(self.sp_a, self.monthly, position=1)
        positions = list(RoutePosition.objects.filter(route=self.monthly).order_by('position').values_list('position', 'token'))
        self.assertEqual(positions, [(1, 'M1_1'), (2, 'M1_2'), (3, 'M1_3')])
        self.sp_a.refresh_from_db()
        self.assertEqual(self.sp_a.route_position.position, 1)

    def test_assign_existing_position(self):
        target = RoutePosition.objects.get(route=self.monthly, position=2)
        route_bulk_service.set_supply_point_route(self.sp_a, None, position_id=target.id)
        self.sp_a.refresh_from_db()
        self.assertEqual(self.sp_a.route_position, target)

    def test_same_route_keeps_position(self):
        route_bulk_service.set_supply_point_route(self.sp_a, self.quarterly)
        self.sp_a.refresh_from_db()
        self.assertEqual(self.sp_a.route_position, self.position)

    def test_include_cluster_moves_whole_battery(self):
        other = SupplyPoint.objects.create(token='SPC')
        self.make_cluster('BAT', [self.sp_a, other])
        route_bulk_service.set_supply_point_route(self.sp_a, self.monthly, include_cluster=True)
        self.sp_a.refresh_from_db()
        other.refresh_from_db()
        self.sp_b.refresh_from_db()
        self.assertEqual(self.sp_a.route_position.route, self.monthly)
        self.assertEqual(other.route_position, self.sp_a.route_position)
        # El punt de la finca que no és de la bateria no es mou.
        self.assertEqual(self.sp_b.route_position, self.position)

    def test_new_battery_point_joins_shared_position(self):
        cluster = self.make_cluster('BAT', [self.sp_a, self.sp_b])
        nozzle = ClusterNozzle.objects.create(cluster=cluster, token='BAT/3', col=3, row=1)
        new_point = SupplyPoint.objects.create(token='SPN', cluster_nozzle=nozzle)
        route_bulk_service.join_shared_route_position(new_point)
        new_point.refresh_from_db()
        self.assertEqual(new_point.route_position, self.position)

    def test_new_point_without_shared_position_stays_out(self):
        self.sp_b.route_position = RoutePosition.objects.get(route=self.monthly, position=1)
        self.sp_b.save()
        new_point = SupplyPoint.objects.create(token='SPN', property=self.prop)
        self.assertIsNone(route_bulk_service.join_shared_route_position(new_point))

    def test_assign_endpoint_by_cluster(self):
        other = SupplyPoint.objects.create(token='SPC')
        cluster = self.make_cluster('BAT', [other, self.sp_b])
        user = User.objects.create_superuser('customers', 'a@a.cat', 'x')
        request = APIRequestFactory().post(
            '/service/route-position/assign-supply-points/',
            {'cluster_ids': [cluster.id], 'route_id': self.monthly.id}, format='json')
        force_authenticate(request, user=user)
        response = RoutePositionViewSet.as_view({'post': 'assign_supply_points'})(request)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['supply_points'], 2)
        other.refresh_from_db()
        self.sp_b.refresh_from_db()
        self.assertEqual(other.route_position_id, response.data['route_position']['id'])
        self.assertEqual(self.sp_b.route_position_id, response.data['route_position']['id'])
        self.sp_a.refresh_from_db()
        self.assertEqual(self.sp_a.route_position, self.position)


class TestAddStreet(RouteTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.existing = self.make_position(self.monthly, 1)
        self.other_position = self.make_position(self.quarterly, 1)
        self.p1 = self.make_property('P1', 1)
        self.p2 = self.make_property('P2', 2)
        self.p2b = self.make_property('P2B', street_number=self.p2.address_street_number)
        self.p3 = self.make_property('P3', 3)
        self.p4 = self.make_property('P4', 4)
        self.s1 = SupplyPoint.objects.create(token='S1', property=self.p1)
        self.s2 = SupplyPoint.objects.create(token='S2', property=self.p2)
        self.s2b = SupplyPoint.objects.create(token='S2B', property=self.p2b)
        self.s3 = SupplyPoint.objects.create(token='S3', property=self.p3, route_position=self.other_position)
        self.s4 = SupplyPoint.objects.create(token='S4', property=self.p4)

    def plan(self, **extra):
        data = {'street_id': self.street.id}
        data.update(extra)
        params = route_bulk_service.parse_add_street_params(data)
        return route_bulk_service.build_add_street_plan(self.monthly, params)

    def test_preview_groups_by_number_and_skips_assigned(self):
        data = route_bulk_service.serialize_add_street_plan(self.plan())
        self.assertEqual(data['insert_at'], 2)
        self.assertEqual(data['shift'], 0)
        self.assertEqual(data['totals']['positions'], 3)  # 1, 2 (dos punts), 4
        self.assertEqual(data['totals']['supply_points'], 4)
        self.assertEqual(data['totals']['skipped'], 1)
        skipped = [sp for g in data['positions'] for sp in g['supply_points'] if sp['action'] == 'skip']
        self.assertEqual(skipped[0]['token'], 'S3')
        self.assertEqual(skipped[0]['current_route']['token'], 'T1')

    def test_group_by_property(self):
        data = route_bulk_service.serialize_add_street_plan(self.plan(group_by='property'))
        self.assertEqual(data['totals']['positions'], 4)

    def test_apply_even_numbers_desc_inserted_at_start(self):
        result = route_bulk_service.apply_add_street_plan(
            self.plan(parity='even', order='desc', insert_at=1, assigned='move'))
        self.assertEqual(result['created_positions'], 2)
        self.assertEqual(result['assigned_supply_points'], 3)
        self.existing.refresh_from_db()
        self.assertEqual((self.existing.position, self.existing.token), (3, 'M1_3'))
        for sp in (self.s2, self.s2b, self.s4):
            sp.refresh_from_db()
        self.assertEqual(self.s4.route_position.position, 1)
        self.assertEqual(self.s2.route_position.position, 2)
        self.assertEqual(self.s2b.route_position, self.s2.route_position)
        # La posició nova agafa l'adreça de la finca del punt.
        self.assertEqual(self.s2.route_position.address_street_number, self.p2.address_street_number)

    def test_move_assigned(self):
        route_bulk_service.apply_add_street_plan(self.plan(number_from=3, number_to=3, assigned='move'))
        self.s3.refresh_from_db()
        self.assertEqual(self.s3.route_position.route, self.monthly)
        # La posició d'on s'ha mogut el punt s'ha quedat buida i s'elimina.
        self.assertFalse(RoutePosition.objects.filter(id=self.other_position.id).exists())

    def test_endpoint(self):
        user = User.objects.create_superuser('admin_routes', 'a@a.cat', 'x')
        factory = APIRequestFactory()
        request = factory.post(f'/service/route/{self.monthly.id}/add-street/preview/',
                               {'street_id': self.street.id}, format='json')
        force_authenticate(request, user=user)
        response = RouteViewSet.as_view({'post': 'add_street_preview'})(request, pk=self.monthly.id)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['totals']['positions'], 3)

        request = factory.post(f'/service/route/{self.monthly.id}/add-street/preview/', {}, format='json')
        force_authenticate(request, user=user)
        response = RouteViewSet.as_view({'post': 'add_street_preview'})(request, pk=self.monthly.id)
        self.assertEqual(response.status_code, 400)


class TestRouteImport(RouteTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.old_position = self.make_position(self.monthly, 1)
        self.p_old = self.make_property('POLD', 9)
        self.p1 = self.make_property('P1', 1)
        self.p5 = self.make_property('P5', 5)
        self.make_property('PEMPTY', 7)
        self.sp = SupplyPoint.objects.create(token='SPX', property=self.p_old, route_position=self.old_position)
        self.s1 = SupplyPoint.objects.create(token='S1', property=self.p1)
        self.s5 = SupplyPoint.objects.create(token='S5', property=self.p5)

    def plan(self, content, mode, name='rutes.csv'):
        rows = route_bulk_service.read_import_file(_file(content, name))
        return route_bulk_service.build_import_plan(rows, mode)

    def test_preview_statuses(self):
        content = (
            "route_token;position;property_token;supply_point_token;street;street_number\n"
            "M1;2;P1;;;\n"
            "NEW;1;;SPX;;\n"
            "M1;3;;;Major;5\n"
            "M1;4;PNOEXIST;;;\n"
            "M1;5;P1;;;\n"
            "M1;6;PEMPTY;;;\n"
        )
        data = route_bulk_service.serialize_import_plan(self.plan(content, 'append'))
        statuses = [(r['row'], r['status'], r['action']) for r in data['rows']]
        self.assertEqual(statuses, [
            (2, 'ok', 'add'),
            (3, 'warning', 'create_route'),
            (4, 'ok', 'add'),
            (5, 'error', 'none'),
            (6, 'error', 'none'),
            (7, 'error', 'none'),
        ])
        self.assertEqual(data['totals']['errors'], 3)
        self.assertEqual(data['totals']['new_routes'], 1)

    def test_new_route_only_from_valid_rows(self):
        content = (
            "route_token;position;property_token\n"
            "NOVA1;1;PNOEXIST\n"
            "NOVA2;1;PNOEXIST\n"
            "NOVA2;2;P1\n"
        )
        plan = self.plan(content, 'append')
        data = route_bulk_service.serialize_import_plan(plan)
        self.assertEqual(data['totals']['new_routes'], 1)
        self.assertEqual([(r['row'], r['status'], r['action']) for r in data['rows']], [
            (2, 'error', 'none'),
            (3, 'error', 'none'),
            (4, 'ok', 'create_route'),
        ])
        route_bulk_service.apply_import_plan(plan)
        self.assertFalse(Route.objects.filter(token='NOVA1').exists())
        self.assertTrue(Route.objects.filter(token='NOVA2').exists())

    def test_append(self):
        content = (
            "ruta;posicio;finca;punt\n"
            "M1;10;P1;\n"
            "M1;20;P5;\n"
            "T1;1;;SPX\n"
        )
        result = route_bulk_service.apply_import_plan(self.plan(content, 'append'))
        self.assertEqual(result['positions_created'], 3)
        self.assertEqual(result['supply_points_assigned'], 3)
        for sp in (self.s1, self.s5, self.sp):
            sp.refresh_from_db()
        # Mode afegir: al final de la ruta, mantenint l'ordre del fitxer.
        self.assertEqual(self.s1.route_position.position, 2)
        self.assertEqual(self.s5.route_position.position, 3)
        self.assertEqual(self.sp.route_position.route, self.quarterly)
        # La posició d'on ha sortit el punt s'ha quedat buida i s'elimina.
        self.assertFalse(RoutePosition.objects.filter(id=self.old_position.id).exists())

    def test_replace(self):
        content = "route_token,position,property_token\nM1,4,P1\n"
        route_bulk_service.apply_import_plan(self.plan(content, 'replace'))
        self.sp.refresh_from_db()
        self.s1.refresh_from_db()
        self.assertIsNone(self.sp.route_position)
        self.assertFalse(RoutePosition.objects.filter(id=self.old_position.id).exists())
        self.assertEqual(self.s1.route_position.position, 4)
        self.assertEqual(self.s1.route_position.token, 'M1_4')

    def test_xlsx_template_roundtrip(self):
        from openpyxl import load_workbook
        content = route_bulk_service.build_import_template()
        workbook = load_workbook(io.BytesIO(content))
        sheet = workbook.worksheets[0]
        sheet.append(['M1', '', '', '7', 'P1'])
        out = io.BytesIO()
        workbook.save(out)
        out.seek(0)
        out.name = 'rutes.xlsx'
        rows = route_bulk_service.read_import_file(out)
        self.assertEqual(rows, [(2, {
            'route_token': 'M1', 'route_name': '', 'route_zone': '', 'position': '7', 'property_token': 'P1',
            'supply_point_token': '', 'street': '', 'street_number': '', 'notebook': '', 'reader_observation': '',
        })])

    def test_missing_route_column(self):
        with self.assertRaises(ValueError):
            route_bulk_service.read_import_file(_file("position;property_token\n1;P1\n"))

    def test_corrupted_file_hides_internal_error(self):
        broken = io.BytesIO(b'no es un excel')
        broken.name = 'rutes.xlsx'
        with self.assertLogs('service.utils.route_bulk_service', level='ERROR'):
            with self.assertRaises(route_bulk_service.RouteBulkError) as ctx:
                route_bulk_service.read_import_file(broken)
        self.assertEqual(ctx.exception.message, "No s'ha pogut llegir el fitxer. Comprova que no estigui malmès.")


class TestReadingBatchWithTwoRoutes(RouteTestMixin, TestCase):
    """Una finca amb un punt trimestral i un de mensual."""

    def setUp(self):
        super().setUp()
        from coredata.models import ConfigProject
        from service.models import Meter, MeterStatus
        ConfigProject.objects.create(token='contract_active_token', value='ACT')
        ConfigProject.objects.create(token='token_meter_status_no_meter', value='NOMETER')
        ConfigProject.objects.create(token='supply_point_status_activate_token', value='1')
        meter_status = MeterStatus.objects.create(token='OK', name='OK')
        self.position = self.make_position(self.quarterly, 1)
        self.prop = self.make_property('P1', 1)
        self.sp_quarterly = SupplyPoint.objects.create(
            token='SPQ', property=self.prop, route_position=self.position,
            meter=Meter.objects.create(code='MQ', status=meter_status))
        self.sp_monthly = SupplyPoint.objects.create(
            token='SPM', property=self.prop, route_position=self.position,
            meter=Meter.objects.create(code='MM', status=meter_status))
        route_bulk_service.set_supply_point_route(self.sp_monthly, self.monthly)

    def make_batch(self, route):
        from billing.models import ReadingBatch
        batch = ReadingBatch.objects.create(token=f'B-{route.token}', include_manual=True)
        batch.routes.add(route)
        return batch

    def test_batch_supply_points(self):
        from billing.utils.reading_batch_service import get_batch_supply_point_ids
        self.assertEqual(get_batch_supply_point_ids(self.make_batch(self.quarterly)), {self.sp_quarterly.id})
        self.assertEqual(get_batch_supply_point_ids(self.make_batch(self.monthly)), {self.sp_monthly.id})

    def test_batch_export_walk(self):
        from billing.tasks import _reading_batch_export_row_contexts
        monthly = _reading_batch_export_row_contexts(self.make_batch(self.monthly))
        quarterly = _reading_batch_export_row_contexts(self.make_batch(self.quarterly))
        self.assertEqual([(c['supply_point'].token, c['route_label']) for c in monthly], [('SPM', 'M1')])
        self.assertEqual([(c['supply_point'].token, c['route_label']) for c in quarterly], [('SPQ', 'T1')])


class TestCopyPropertyRoutePositionsScript(RouteTestMixin, TestCase):
    """L'opscript copia la posició de la finca als punts que no en tenen,
    sense tocar els que ja en tenen una, i omple l'adreça de la posició."""

    def test_copy(self):
        script = importlib.import_module(
            'service.opscripts.0004_supply_point_route_position_from_property')
        position = RoutePosition.objects.create(route=self.quarterly, position=1, token='T1_1')
        own_position = self.make_position(self.monthly, 1)
        prop = self.make_property('P1', 1)
        Property.objects.filter(id=prop.id).update(route_position=position)
        follows = SupplyPoint.objects.create(token='SPF', property=prop)
        inactive = SupplyPoint.objects.create(token='SPI', property=prop, is_active=False)
        own = SupplyPoint.objects.create(token='SPO', property=prop, route_position=own_position)
        orphan = SupplyPoint.objects.create(token='SPN')

        script.run()

        for sp in (follows, inactive, own, orphan):
            sp.refresh_from_db()
        self.assertEqual(follows.route_position, position)
        self.assertEqual(inactive.route_position, position)
        self.assertEqual(own.route_position, own_position)
        self.assertIsNone(orphan.route_position)
        position.refresh_from_db()
        self.assertEqual(position.address_street, self.street)
        self.assertEqual(position.address_street_number, prop.address_street_number)
        # La finca conserva la còpia històrica.
        prop.refresh_from_db()
        self.assertEqual(prop.route_position, position)
