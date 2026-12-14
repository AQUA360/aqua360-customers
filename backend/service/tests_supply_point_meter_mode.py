from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from rest_framework.test import APIClient

from billing.models import Reading, ReadingBatch, ReadingBatchStatus
from coredata.models import ConfigProject
from logger.models import LogSupplyPointChange
from order.models import Order, OrderStatus, OrderType
from service.models import Meter, MeterStatus, SupplyPoint, SupplyPointMeterHistory

URL = '/service/supply-point/set-meter-mode/'


class SupplyPointMeterModeTest(TestCase):
    """Punt sense comptador: comptador fictici i «sense comptador» com al pas 6, sense contracte."""

    @classmethod
    def setUpTestData(cls):
        for token, value in (
            ('token_meter_status_no_meter', 'NO_METER'),
            ('order_status_pending_token', 'PENDING'),
            ('order_status_completed_token', 'COMPLETED'),
            ('order_status_cancelled_token', 'CANCELLED'),
            ('reading_batch_pending_token', 'RB_PENDING'),
            ('reading_batch_processing_token', 'RB_PROCESSING'),
            ('reading_batch_pending_processing_token', 'RB_PENDING_PROC'),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={'value': value})
        ConfigProject.objects.filter(token='order_type_install_meter_token').delete()
        cls.status_no_meter, _ = MeterStatus.objects.get_or_create(token='NO_METER', defaults={'name': 'Sense comptador'})
        cls.status_other, _ = MeterStatus.objects.get_or_create(token='OTHER', defaults={'name': 'Altre'})
        cls.pending, _ = OrderStatus.objects.get_or_create(token='PENDING', defaults={'name': 'Pendent'})
        cls.completed, _ = OrderStatus.objects.get_or_create(token='COMPLETED', defaults={'name': 'Completada'})
        cls.cancelled, _ = OrderStatus.objects.get_or_create(token='CANCELLED', defaults={'name': 'Cancel·lada'})
        cls.install_type, _ = OrderType.objects.get_or_create(token='install_meter', defaults={'name': 'Instal·lació'})
        cls.batch_status, _ = ReadingBatchStatus.objects.get_or_create(token='RB_PENDING', defaults={'name': 'Pendent'})
        cls.done_batch_status, _ = ReadingBatchStatus.objects.get_or_create(token='RB_DONE', defaults={'name': 'Fet'})
        cls.user = get_user_model().objects.create_superuser(username='meter-mode', password='x')

    def setUp(self):
        self.sp = SupplyPoint.objects.create(token='SP-NO-METER')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        # La resposta serialitza el punt sencer (fraus, cobraments...): no és el que es prova aquí.
        serializer = mock.patch('service.views.supply_point_view.SupplyPointSerializer')
        serializer.start().return_value.data = {}
        self.addCleanup(serializer.stop)

    def _post(self, mode='fictional', supply_point=None, client=None):
        return (client or self.client).post(URL, {
            'supply_point_id': (supply_point or self.sp).id, 'mode': mode,
        }, format='json')

    def test_fictional_creates_meter_assigns_and_logs_history(self):
        response = self._post('fictional')

        self.assertEqual(response.status_code, 200, response.content)
        self.sp.refresh_from_db()
        meter = self.sp.meter
        self.assertIsNotNone(meter)
        self.assertEqual(response.data['meter_id'], meter.id)
        self.assertIsNone(response.data['order_id'])
        self.assertTrue(meter.code.startswith('SC'))
        self.assertEqual(meter.status, self.status_no_meter)
        self.assertTrue(meter.is_active)
        self.assertIsNotNone(meter.installation_at)
        self.assertFalse(getattr(meter, 'caliber', None))
        history = SupplyPointMeterHistory.objects.get(supply_point=self.sp)
        self.assertIsNone(history.old_meter)
        self.assertEqual(history.new_meter, meter)
        self.assertEqual(LogSupplyPointChange.objects.filter(supply_point=self.sp, action='meter').count(), 1)
        self.assertEqual(Order.objects.count(), 0)
        self.assertFalse(Reading.objects.filter(meter=meter).exists())

    def test_none_creates_fictitious_meter_and_order_without_contract(self):
        response = self._post('none')

        self.assertEqual(response.status_code, 200, response.content)
        self.sp.refresh_from_db()
        self.assertEqual(self.sp.meter.status, self.status_no_meter)
        order = Order.objects.get()
        self.assertEqual(response.data['order_id'], order.id)
        self.assertEqual(order.type, self.install_type)
        self.assertEqual(order.status, self.pending)
        self.assertEqual(order.supply_point, self.sp)
        self.assertIsNone(order.contract)
        self.assertIsNone(order.contract_request)
        self.assertEqual(order.created_by, self.user)
        self.assertIn(f'/SP{self.sp.id}/', order.token)

    def test_none_reuses_open_installation_order(self):
        existing = Order.objects.create(
            token='OPEN-1', type=self.install_type, status=self.pending, supply_point=self.sp,
        )

        response = self._post('none')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data['order_id'], existing.id)
        self.assertEqual(Order.objects.count(), 1)

    def test_none_ignores_completed_installation_order(self):
        Order.objects.create(token='DONE-1', type=self.install_type, status=self.completed, supply_point=self.sp)

        response = self._post('none')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Order.objects.count(), 2)

    def test_none_ignores_cancelled_installation_order(self):
        # Una ordre cancel·lada pot seguir activa i sense data de completada: no s'ha de reutilitzar.
        cancelled = Order.objects.create(
            token='CANC-1', type=self.install_type, status=self.cancelled, supply_point=self.sp,
        )

        response = self._post('none')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertNotEqual(response.data['order_id'], cancelled.id)
        self.assertEqual(Order.objects.count(), 2)

    def test_supply_point_with_meter_is_rejected(self):
        meter = Meter.objects.create(code='REAL-1', status=self.status_other)
        self.sp.meter = meter
        self.sp.save()

        for mode in ('fictional', 'none'):
            response = self._post(mode)
            self.assertEqual(response.status_code, 400, response.content)
            self.assertEqual(response.data['code'], 'supply_point_has_meter')
        self.sp.refresh_from_db()
        self.assertEqual(self.sp.meter, meter)
        self.assertEqual(Meter.objects.count(), 1)
        self.assertEqual(Order.objects.count(), 0)

    def test_invalid_mode_and_missing_data(self):
        self.assertEqual(self._post('other').status_code, 400)
        response = self.client.post(URL, {'mode': 'none'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Meter.objects.count(), 0)

    def test_unknown_supply_point(self):
        response = self.client.post(URL, {'supply_point_id': 0 + 999999, 'mode': 'none'}, format='json')
        self.assertEqual(response.status_code, 404)

    def test_active_reading_batch_blocks(self):
        batch = ReadingBatch.objects.create(token='B-1', status=self.batch_status)
        Reading.objects.create(supply_point=self.sp, batch=batch, is_active=True)

        for mode in ('fictional', 'none'):
            response = self._post(mode)
            self.assertEqual(response.status_code, 409, response.content)
            self.assertEqual(response.data['code'], 'active_reading_batch')
        self.sp.refresh_from_db()
        self.assertIsNone(self.sp.meter)
        self.assertEqual(Meter.objects.count(), 0)

    def test_finished_reading_batch_does_not_block(self):
        batch = ReadingBatch.objects.create(token='B-2', status=self.done_batch_status)
        Reading.objects.create(supply_point=self.sp, batch=batch, is_active=True)

        self.assertEqual(self._post('fictional').status_code, 200)

    def test_user_without_permission_gets_403(self):
        user = get_user_model().objects.create_user(username='meter-mode-no-perm', password='x')
        client = APIClient()
        client.force_authenticate(user)

        response = self._post('fictional', client=client)

        self.assertEqual(response.status_code, 403)
        self.sp.refresh_from_db()
        self.assertIsNone(self.sp.meter)

    def test_user_with_change_supplypoint_permission_is_allowed(self):
        user = get_user_model().objects.create_user(username='meter-mode-perm', password='x')
        user.user_permissions.add(Permission.objects.get(codename='change_supplypoint', content_type__app_label='service'))
        client = APIClient()
        client.force_authenticate(user)

        self.assertEqual(self._post('fictional', client=client).status_code, 200)

    def test_failure_creating_order_rolls_everything_back(self):
        with mock.patch(
            'service.services.meter_change_service._create_install_meter_order',
            side_effect=RuntimeError('boom'),
        ):
            client = APIClient(raise_request_exception=False)
            client.force_authenticate(self.user)
            response = self._post('none', client=client)

        self.assertEqual(response.status_code, 500)
        self.sp.refresh_from_db()
        self.assertIsNone(self.sp.meter)
        self.assertEqual(Meter.objects.count(), 0)
        self.assertFalse(SupplyPointMeterHistory.objects.filter(supply_point=self.sp).exists())
        self.assertEqual(LogSupplyPointChange.objects.filter(supply_point=self.sp).count(), 0)
