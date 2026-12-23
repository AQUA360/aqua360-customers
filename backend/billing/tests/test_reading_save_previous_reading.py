from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from billing.models import Invoice, Reading
from billing.views.reading_view import ReadingViewSet
from contract.models import Contract, ContractStatus
from coredata.models import ConfigProject
from service.models import Company, Meter, MeterStatus, SupplyPoint, SupplyPointStatus


class ReadingSaveTestBase(TestCase):
    """Dades comunes: contracte, punt de subministrament, comptador i primera lectura."""

    @classmethod
    def setUpTestData(cls):
        ConfigProject.objects.get_or_create(token='contract_active_token', defaults={'value': 'ACTIVE'})
        ConfigProject.objects.get_or_create(token='contract_terminated_status', defaults={'value': 'TERMINATED'})
        ConfigProject.objects.get_or_create(token='invoice_status_pending_token', defaults={'value': 'PENDING'})
        ConfigProject.objects.get_or_create(token='invoice_status_cancelled_token', defaults={'value': 'CANCELLED'})
        cls.contract_status, _ = ContractStatus.objects.get_or_create(token='ACTIVE', defaults={'name': 'Alta'})
        cls.sp_status, _ = SupplyPointStatus.objects.get_or_create(token='SP_ACTIVE', defaults={'name': 'Actiu'})
        cls.meter_status, _ = MeterStatus.objects.get_or_create(token='1', defaults={'name': 'Actiu'})
        cls.company = Company.objects.create(name='Company save reading')
        cls.user = get_user_model().objects.create_superuser(username='save-reading', password='x', email='')

    def setUp(self):
        self.meter = Meter.objects.create(code='SAVE-READING', status=self.meter_status)
        self.sp = SupplyPoint.objects.create(token='SAVE-READING-SP', meter=self.meter, status=self.sp_status)
        self.contract = Contract.objects.create(
            company=self.company, token='SAVE-READING-C', status=self.contract_status,
            is_active=True, supply_point_default=self.sp,
        )
        self.contract.supply_points.add(self.sp)
        self.first = Reading.objects.create(
            meter=self.meter, contract=self.contract, supply_point=self.sp,
            reading_date=date(2026, 4, 1), reading_value=0, calculated_value=0,
        )


class TestReadingSavePreviousReading(ReadingSaveTestBase):
    """
    Creating a reading must only reuse the previous reading when it has no
    value yet. A previous reading with value 0 or already billed must be kept
    untouched and a new reading created instead.
    """

    def _add_previous(self, reading_value):
        return Reading.objects.create(
            meter=self.meter, contract=self.contract, supply_point=self.sp, previous_reading=self.first,
            reading_date=date(2026, 6, 30), reading_value=reading_value, calculated_value=0, consumption_days=90,
        )

    def _create_reading(self, reading_value):
        view = ReadingViewSet.as_view({'post': 'create'})
        request = APIRequestFactory().post('/billing/reading/', {
            'meter': self.meter.id,
            'supply_point': self.sp.id,
            'contract': self.contract.id,
            'reading_date': '2026-09-30',
            'reading_value': reading_value,
            'is_control': False,
            'origin': 'manual',
        }, format='json')
        force_authenticate(request, user=self.user)
        response = view(request)
        self.assertEqual(response.status_code, 201, response.data)
        return Reading.objects.get(id=response.data['id'])

    def test_zero_value_previous_reading_is_kept(self):
        previous = self._add_previous(0)

        new_reading = self._create_reading(0)

        self.assertNotEqual(new_reading.id, previous.id)
        previous.refresh_from_db()
        self.assertEqual(previous.reading_date, date(2026, 6, 30))
        self.assertEqual(new_reading.previous_reading_id, previous.id)
        self.assertEqual(new_reading.consumption_days, 92)

    def test_billed_previous_reading_without_value_is_kept(self):
        previous = self._add_previous(None)
        invoice = Invoice.objects.create(contract=self.contract, type_final='F')
        invoice.readings.add(previous)

        new_reading = self._create_reading(10)

        self.assertNotEqual(new_reading.id, previous.id)
        previous.refresh_from_db()
        self.assertEqual(previous.reading_date, date(2026, 6, 30))
        self.assertIsNone(previous.reading_value)

    def test_previous_reading_without_value_is_reused(self):
        previous = self._add_previous(None)

        new_reading = self._create_reading(10)

        self.assertEqual(new_reading.id, previous.id)
        self.assertEqual(new_reading.reading_date, date(2026, 9, 30))
        self.assertEqual(new_reading.reading_value, Decimal('10'))
        self.assertEqual(Reading.objects.filter(contract=self.contract).count(), 2)


class TestReadingSaveOwnerChangePreviousReading(ReadingSaveTestBase):
    """
    Owner change: the old and the new contract share the supply point and have a
    reading the same day. A manual reading of the new contract must use the new
    contract's own reading as previous reading, not the old contract's one.
    """

    def setUp(self):
        super().setUp()
        self.old_last = Reading.objects.create(
            meter=self.meter, contract=self.contract, supply_point=self.sp, previous_reading=self.first,
            reading_date=date(2026, 10, 1), reading_value=100, calculated_value=100,
        )
        self.new_contract = Contract.objects.create(
            company=self.company, token='SAVE-READING-C2', status=self.contract_status,
            is_active=True, supply_point_default=self.sp,
        )
        self.new_contract.supply_points.add(self.sp)
        self.new_initial = Reading.objects.create(
            meter=self.meter, contract=self.new_contract, supply_point=self.sp,
            reading_date=date(2026, 10, 1), reading_value=100, calculated_value=0, is_initial=True,
        )

    def _create_new_contract_reading(self, reading_value, reading_date='2026-12-31', **extra):
        view = ReadingViewSet.as_view({'post': 'create'})
        request = APIRequestFactory().post('/billing/reading/', {
            'meter': self.meter.id,
            'supply_point': self.sp.id,
            'contract': self.new_contract.id,
            'reading_date': reading_date,
            'reading_value': reading_value,
            'is_control': False,
            'origin': 'manual',
            **extra,
        }, format='json')
        force_authenticate(request, user=self.user)
        response = view(request)
        self.assertEqual(response.status_code, 201, response.data)
        return Reading.objects.get(id=response.data['id'])

    def test_same_day_reading_of_old_contract_is_not_used_as_previous(self):
        new_reading = self._create_new_contract_reading(114)

        self.assertEqual(new_reading.previous_reading_id, self.new_initial.id)
        self.assertFalse(new_reading.is_initial)
        self.assertEqual(new_reading.calculated_value, 14)
        self.assertEqual(new_reading.real_consumption, 14)

    def test_pending_own_reading_is_reused_with_own_previous_reading(self):
        """Lot de lectures: el contracte nou té la lectura pendent (sense valor) i el vell un empat de data."""
        pending = Reading.objects.create(
            meter=self.meter, contract=self.new_contract, supply_point=self.sp,
            reading_date=date(2026, 10, 15), reading_value=None,
        )

        new_reading = self._create_new_contract_reading(114)

        self.assertEqual(new_reading.id, pending.id)
        self.assertFalse(new_reading.is_initial)
        self.assertEqual(new_reading.calculated_value, 14)
        self.assertEqual(new_reading.real_consumption, 14)

    def test_inactive_own_reading_is_not_used_as_previous(self):
        Reading.objects.filter(id=self.new_initial.id).update(is_active=False)

        # S'indica l'anterior perquè el resultat no depengui de l'ordre de l'empat de data
        new_reading = self._create_new_contract_reading(114, previous_reading_id=str(self.old_last.id))

        self.assertTrue(new_reading.is_initial)
        self.assertEqual(new_reading.calculated_value, 0)

    def test_reused_pending_reading_is_linked_to_own_previous(self):
        for link in (None, self.old_last):
            with self.subTest(link=link):
                pending = Reading.objects.create(
                    meter=self.meter, contract=self.new_contract, supply_point=self.sp,
                    reading_date=date(2026, 11, 15), reading_value=None, previous_reading=link,
                )

                new_reading = self._create_new_contract_reading(114)

                self.assertEqual(new_reading.id, pending.id)
                self.assertEqual(new_reading.previous_reading_id, self.new_initial.id)
                self.assertEqual(new_reading.calculated_value, 14)
                new_reading.delete()

    def test_without_own_reading_first_reading_is_initial(self):
        self.new_initial.delete()

        new_reading = self._create_new_contract_reading(114)

        self.assertTrue(new_reading.is_initial)
        self.assertEqual(new_reading.calculated_value, 0)

    def test_previous_reading_id_of_old_contract_is_replaced(self):
        view = ReadingViewSet.as_view({'post': 'create'})
        request = APIRequestFactory().post('/billing/reading/', {
            'meter': self.meter.id, 'supply_point': self.sp.id, 'contract': self.new_contract.id,
            'reading_date': '2026-12-31', 'reading_value': 120, 'is_control': False, 'origin': 'manual',
            'previous_reading_id': str(self.old_last.id),
        }, format='json')
        force_authenticate(request, user=self.user)
        response = view(request)
        self.assertEqual(response.status_code, 201, response.data)
        new_reading = Reading.objects.get(id=response.data['id'])

        self.assertEqual(new_reading.previous_reading_id, self.new_initial.id)
        self.assertEqual(new_reading.calculated_value, 20)
