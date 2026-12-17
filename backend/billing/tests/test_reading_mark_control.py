from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase

from billing.models import Reading
from billing.utils.reading_service import modify_existing_readings
from contract.models import Contract, ContractStatus, ContractTerminationRequest
from coredata.models import ConfigProject
from service.models import (
    Company, Meter, MeterStatus, Property, SupplyPoint, SupplyPointStatus,
)


class MarkReadingAsControlTests(TestCase):
    """Marcar una lectura com a control es desa a la primera, sense crear-ne una còpia normal."""

    @classmethod
    def setUpTestData(cls):
        ConfigProject.objects.get_or_create(token='contract_active_token', defaults={'value': 'ACTIVE'})
        ConfigProject.objects.get_or_create(token='contract_terminated_status', defaults={'value': 'TERMINATED'})
        contract_status, _ = ContractStatus.objects.get_or_create(token='ACTIVE', defaults={'name': 'Alta'})
        sp_status, _ = SupplyPointStatus.objects.get_or_create(token='SP_ACTIVE', defaults={'name': 'Actiu'})
        meter_status, _ = MeterStatus.objects.get_or_create(token='1', defaults={'name': 'Actiu'})
        company = Company.objects.create(name='Company lectura control')
        cls.user = get_user_model().objects.create_superuser(username='lectura-control', password='x', email='')
        cls.meter = Meter.objects.create(code='M-CONTROL', status=meter_status)
        cls.supply_point = SupplyPoint.objects.create(
            token='SP-CONTROL', meter=cls.meter, property=Property.objects.create(name='Finca'), status=sp_status,
        )
        cls.contract = Contract.objects.create(
            company=company, token='C-CONTROL', status=contract_status,
            is_active=True, supply_point_default=cls.supply_point,
        )
        cls.contract.supply_points.add(cls.supply_point)
        cls.previous = Reading.objects.create(
            meter=cls.meter, contract=cls.contract, supply_point=cls.supply_point,
            reading_date=date(2026, 1, 1), reading_value=100, calculated_value=0,
        )
        cls.reading = Reading.objects.create(
            meter=cls.meter, contract=cls.contract, supply_point=cls.supply_point,
            reading_date=date(2026, 4, 1), reading_value=130, calculated_value=30,
            consumption_days=90, previous_reading=cls.previous,
        )

    def _save_marked_as_control(self):
        return modify_existing_readings(**self._marked_as_control_kwargs())

    def _marked_as_control_kwargs(self):
        # El frontend envia la lectura de control amb els dies de consum a 0
        item = {
            'id': self.reading.id,
            'reading_date': '2026-04-01',
            'reading_value': 130,
            'leak_value': 0,
            'calculated_value': 30,
            'consumption_days': 0,
            'meter_id': self.meter.id,
            'origin': 'Manual',
            'batch_id': None,
            'is_control': True,
            'is_estimated': False,
        }
        return dict(
            readings_data=[{
                'supply_point_id': self.supply_point.id,
                'contract_id': self.contract.id,
                'bag_to_maintain': 0,
                'readings': [item],
            }],
            readings_to_update=[self.reading.id],
            user=self.user,
        )

    def test_marking_as_control_is_saved_at_the_first_attempt(self):
        self._save_marked_as_control()
        self.reading.refresh_from_db()
        self.assertTrue(self.reading.is_control)

    def test_marking_as_control_does_not_create_a_normal_copy(self):
        self._save_marked_as_control()
        self.assertEqual(
            Reading.objects.filter(contract=self.contract, reading_date=date(2026, 4, 1)).count(), 1,
        )
        self.assertFalse(self.reading.modified_readings.exists())

    def test_marking_as_control_keeps_previous_reading(self):
        self._save_marked_as_control()
        self.reading.refresh_from_db()
        self.assertEqual(self.reading.previous_reading_id, self.previous.id)

    def test_marking_as_control_is_rejected_for_a_termination_closing_reading(self):
        termination = ContractTerminationRequest.objects.create(contract=self.contract)
        termination.readings.add(self.reading)
        response = self._save_marked_as_control()
        self.assertEqual(response.status_code, 400)
        self.reading.refresh_from_db()
        self.assertFalse(self.reading.is_control)
        self.assertTrue(termination.readings.filter(id=self.reading.id).exists())

    def test_marking_as_control_ignores_inactive_termination(self):
        termination = ContractTerminationRequest.objects.create(contract=self.contract, is_active=False)
        termination.readings.add(self.reading)
        self._save_marked_as_control()
        self.reading.refresh_from_db()
        self.assertTrue(self.reading.is_control)
