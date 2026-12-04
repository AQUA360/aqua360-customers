from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from billing.models import Reading, ReadingBatch, ReadingBatchStatus
from billing.utils.reading_service import modify_existing_readings
from contract.models import Contract, ContractStatus
from coredata.models import ConfigProject
from lecturapp.utils.batch_scope_service import pending_manual_batch_for_reading
from service.models import (
    Company, Meter, MeterStatus, Property, Route, RoutePosition, SupplyPoint, SupplyPointStatus,
)


class PendingManualBatchTests(TestCase):
    """Una lectura entrada a mà es lliga al lot obert del comptador perquè no surti pendent a l'app."""

    @classmethod
    def setUpTestData(cls):
        ConfigProject.objects.get_or_create(token='contract_active_token', defaults={'value': 'ACTIVE'})
        ConfigProject.objects.get_or_create(token='contract_terminated_status', defaults={'value': 'TERMINATED'})
        for config_token, value in (
            ('batch_status_finish_token', 'FINISH'),
            ('batch_status_cancel_token', 'CANCEL'),
            ('batch_status_billed_token', 'BILLED'),
        ):
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': value})
        cls.status_open = ReadingBatchStatus.objects.create(token='OPEN', name='Pendent')
        cls.status_billed = ReadingBatchStatus.objects.create(token='BILLED', name='Facturat')
        cls.contract_status, _ = ContractStatus.objects.get_or_create(token='ACTIVE', defaults={'name': 'Alta'})
        cls.sp_status, _ = SupplyPointStatus.objects.get_or_create(token='SP_ACTIVE', defaults={'name': 'Actiu'})
        meter_status, _ = MeterStatus.objects.get_or_create(token='1', defaults={'name': 'Actiu'})
        cls.company = Company.objects.create(name='Company lot pendent')
        cls.user = get_user_model().objects.create_superuser(username='lot-pendent', password='x', email='')

        cls.route = Route.objects.create(name='R-manual')
        position = RoutePosition.objects.create(route=cls.route, position=1)
        cls.property = Property.objects.create(name='Finca')
        cls.meter = Meter.objects.create(code='M-MANUAL', status=meter_status)
        # El punt és de la ruta per la seva posició (la finca ja no hi intervé)
        cls.supply_point = SupplyPoint.objects.create(
            token='SP-MANUAL', meter=cls.meter, property=cls.property, status=cls.sp_status,
            route_position=position,
        )
        cls.contract = Contract.objects.create(
            company=cls.company, token='C-MANUAL', status=cls.contract_status,
            is_active=True, supply_point_default=cls.supply_point,
        )
        cls.contract.supply_points.add(cls.supply_point)
        cls.previous = Reading.objects.create(
            meter=cls.meter, contract=cls.contract, supply_point=cls.supply_point,
            reading_date=date(2026, 1, 1), reading_value=100, calculated_value=0,
        )
        cls.today = timezone.now().date()

    def _batch(self, **kwargs):
        kwargs.setdefault('status', self.status_open)
        batch = ReadingBatch.objects.create(token='LOT', name='Lot', **kwargs)
        batch.routes.add(self.route)
        return batch

    def test_finds_open_manual_batch_of_the_meter(self):
        batch = self._batch()
        self.assertEqual(pending_manual_batch_for_reading(self.meter, self.today), batch)
        self.assertEqual(pending_manual_batch_for_reading(self.meter, self.today.isoformat()), batch)

    def test_fixed_meter_batch(self):
        batch = ReadingBatch.objects.create(token='LOT-FIX', status=self.status_open)
        batch.fix_meters.add(self.meter)
        self.assertEqual(pending_manual_batch_for_reading(self.meter, self.today), batch)

    def test_reading_before_batch_creation_is_not_assigned(self):
        self._batch()
        self.assertIsNone(pending_manual_batch_for_reading(self.meter, self.today - timedelta(days=1)))

    def test_closed_inactive_or_telecontrol_batches_are_ignored(self):
        self._batch(status=self.status_billed)
        self._batch(is_active=False)
        self._batch(include_telecontrol=True, include_manual=False)
        self.assertIsNone(pending_manual_batch_for_reading(self.meter, self.today))

    def test_telecontrol_meter_only_if_forced_manual(self):
        self._batch()
        self.meter.has_remote_reading = True
        self.assertIsNone(pending_manual_batch_for_reading(self.meter, self.today))
        self.meter.force_manual_reading = True
        self.assertIsNotNone(pending_manual_batch_for_reading(self.meter, self.today))

    def test_batch_that_already_has_a_reading_is_skipped(self):
        batch = self._batch()
        Reading.objects.create(
            meter=self.meter, contract=self.contract, supply_point=self.supply_point,
            reading_date=self.today, reading_value=120, batch=batch,
        )
        self.assertIsNone(pending_manual_batch_for_reading(self.meter, self.today))

    def test_annulled_reading_in_batch_does_not_count(self):
        batch = self._batch()
        Reading.objects.create(
            meter=self.meter, contract=self.contract, supply_point=self.supply_point,
            reading_date=self.today, reading_value=120, batch=batch, is_control=True, is_active=False,
        )
        self.assertEqual(pending_manual_batch_for_reading(self.meter, self.today), batch)

    def test_several_candidate_batches_assign_none(self):
        self._batch()
        self._batch()
        self.assertIsNone(pending_manual_batch_for_reading(self.meter, self.today))

    def _save(self, item, readings_to_update=()):
        modify_existing_readings(
            readings_data=[{
                'supply_point_id': self.supply_point.id,
                'contract_id': self.contract.id,
                'bag_to_maintain': 0,
                'readings': [item],
            }],
            readings_to_update=list(readings_to_update),
            user=self.user,
        )

    def _save_new_reading(self, **overrides):
        item = {
            'id': -1,
            'reading_date': self.today.isoformat(),
            'reading_value': 130,
            'leak_value': 0,
            'calculated_value': 30,
            'consumption_days': 30,
            'meter_id': self.meter.id,
            'origin': 'Manual',
            'batch_id': None,
        }
        item.update(overrides)
        self._save(item)
        return Reading.objects.filter(contract=self.contract, reading_value=item['reading_value']).latest('id')

    def test_new_manual_reading_from_contract_goes_to_pending_batch(self):
        batch = self._batch()
        self.assertEqual(self._save_new_reading().batch, batch)

    def test_chosen_batch_is_kept(self):
        self._batch()
        chosen = ReadingBatch.objects.create(token='LOT-TRIAT', status=self.status_open)
        self.assertEqual(self._save_new_reading(batch_id=chosen.id).batch, chosen)

    def test_estimated_or_control_readings_are_not_assigned(self):
        self._batch()
        self.assertIsNone(self._save_new_reading(is_estimated=True).batch)
        self.assertIsNone(self._save_new_reading(reading_value=140, is_control=True).batch)

    def test_modified_reading_without_batch_goes_to_pending_batch(self):
        batch = self._batch()
        existing = Reading.objects.create(
            meter=self.meter, contract=self.contract, supply_point=self.supply_point,
            previous_reading=self.previous, reading_date=self.today, reading_value=125,
            calculated_value=25, consumption_days=30,
        )
        self._save({
            'id': existing.id,
            'reading_date': self.today.isoformat(),
            'reading_value': 135,
            'leak_value': 0,
            'calculated_value': 35,
            'consumption_days': 30,
            'meter_id': self.meter.id,
            'origin': 'Manual',
            'batch_id': None,
        }, readings_to_update=[existing.id])
        modified = Reading.objects.get(contract=self.contract, reading_value=135, is_control=False)
        self.assertEqual(modified.batch, batch)

    def test_modification_data_offers_pending_batch(self):
        from rest_framework.test import APIRequestFactory, force_authenticate
        from billing.views.reading_view import ReadingViewSet

        for config_token, value in (
            ('reading_batch_billed_token', 'BILLED'),
            ('billing_batch_cancelled', 'CANCELLED'),
            ('contract_termination_cancelled_token', 'TERM_CANCELLED'),
            ('reading_estimate_limit_percentage', '80'),
            ('invoice_status_pending_token', 'PENDING'),
            ('invoice_status_cancelled_token', 'CANCELLED'),
        ):
            ConfigProject.objects.get_or_create(token=config_token, defaults={'value': value})
        batch = self._batch()
        # Una lectura en un lot sense estat no ha de fer caure la finestra
        Reading.objects.create(
            meter=self.meter, contract=self.contract, supply_point=self.supply_point,
            reading_date=date(2026, 2, 1), reading_value=110,
            batch=ReadingBatch.objects.create(token='LOT-SENSE-ESTAT'),
        )
        request = APIRequestFactory().post(
            '/billing/reading/get-modification-data/',
            {'contract_id': self.contract.id, 'supply_point_id': self.supply_point.id},
            format='json',
        )
        force_authenticate(request, user=self.user)
        response = ReadingViewSet.as_view({'post': 'get_modification_data'})(request)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['pending_batch_id'], batch.id)
        self.assertEqual(response.data['pending_batch_meter_id'], self.meter.id)
        offered = {b['id']: b for b in response.data['batches']}
        self.assertEqual(offered[batch.id]['created_date'], timezone.localdate(batch.created_at))
