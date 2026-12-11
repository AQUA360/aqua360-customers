from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from billing.models import Reading
from rest_framework import serializers

from billing.serializers.reading_serializer import ReadingSaveSerializer
from billing.utils.reading_service import (
    check_billing_period,
    find_overlapping_modified_readings,
    find_too_close_modified_readings,
    find_same_date_reading,
    get_estimated_reading,
    modify_existing_readings,
)
from contract.models import Contract, ContractStatus
from coredata.models import ConfigProject, Person
from service.models import Company, Meter, MeterStatus, SupplyPoint, SupplyPointStatus


class OverlapBase(TestCase):
    """Una lectura nova no pot trepitjar-ne una altra (mateixa data, mateix contracte i comptador)."""

    @classmethod
    def setUpTestData(cls):
        """Crea el contracte, els dos comptadors i la configuració mínima per estimar."""
        for token, value in [
            ('contract_active_token', 'ACTIVE'),
            ('contract_terminated_status', 'TERMINATED'),
            ('token_meter_status_no_meter', 'NO_METER'),
            ('reading_estimate_limit_percentage', '33'),
        ]:
            ConfigProject.objects.get_or_create(token=token, defaults={'value': value})

        company = Company.objects.create(name="Test Company EMC")
        holder = Person.objects.create(name="Holder", surname="EMC", token="holder-emc")
        contract_status, _ = ContractStatus.objects.get_or_create(
            token='ACTIVE', defaults={'name': 'Actiu'}
        )
        sp_status, _ = SupplyPointStatus.objects.get_or_create(
            token='SP_ACTIVE', defaults={'name': 'Actiu'}
        )
        meter_status, _ = MeterStatus.objects.get_or_create(token="1", defaults={'name': "Actiu"})

        cls.old_meter = Meter.objects.create(code="METER-EMC-OLD", status=meter_status)
        cls.new_meter = Meter.objects.create(code="METER-EMC-NEW", status=meter_status)
        cls.supply_point = SupplyPoint.objects.create(
            name="Supply Point EMC", token="SP-EMC", meter=cls.new_meter, status=sp_status
        )
        cls.today = timezone.now().date()
        cls.contract = Contract.objects.create(
            company=company,
            token="CON-EMC",
            total_persons=3,
            registration_date=cls.today - timedelta(days=400),
            status=contract_status,
            is_active=True,
            supply_point_default=cls.supply_point,
            holder=holder,
        )
        cls.contract.supply_points.add(cls.supply_point)
        Contract.objects.filter(id=cls.contract.id).update(
            created_at=timezone.now() - timedelta(days=400)
        )
        cls.contract.refresh_from_db()

    def _reading(self, days_ago, reading_value, **kwargs):
        """Crea una lectura del contracte `days_ago` dies enrere."""
        kwargs.setdefault('meter', self.new_meter)
        return Reading.objects.create(
            supply_point=self.supply_point,
            contract=self.contract,
            reading_date=self.today - timedelta(days=days_ago),
            reading_value=reading_value,
            calculated_value=0,
            **kwargs,
        )

    def _find(self, days_ago, **kwargs):
        return find_same_date_reading(
            self.supply_point, kwargs.pop('meter', self.new_meter), self.contract,
            self.today - timedelta(days=days_ago), **kwargs,
        )

    def _payload(self, *items):
        return [{
            'supply_point_id': self.supply_point.id,
            'contract_id': self.contract.id,
            'readings': list(items),
        }]

    def _item(self, days_ago, value, **kwargs):
        return {
            'meter_id': self.new_meter.id,
            'reading_date': str(self.today - timedelta(days=days_ago)),
            'reading_value': value,
            **kwargs,
        }


class TestReadingOverlapControl(OverlapBase):
    def test_finds_reading_with_same_date(self):
        """Una lectura amb valor a la mateixa data es detecta."""
        existing = self._reading(10, 100)
        self.assertEqual(self._find(10), existing)

    def test_ignores_other_dates_controls_and_deleted(self):
        """Altres dates, controls, lectures esborrades i altres comptadors no compten."""
        self._reading(11, 100)
        self._reading(10, 100, is_control=True)
        self._reading(10, 100, is_active=False)
        self._reading(10, 100, meter=self.old_meter)
        self.assertIsNone(self._find(10))

    def test_excludes_own_reading(self):
        """En modificar una lectura, ella mateixa no compta com a duplicada."""
        existing = self._reading(10, 100)
        self.assertIsNone(self._find(10, exclude_id=existing.id))

    def test_estimate_does_not_overlap_existing_reading(self):
        """Una estimada a la data de l'última lectura no la trepitja."""
        self._reading(100, 50)
        self._reading(0, 100)
        before = Reading.objects.count()

        reading = get_estimated_reading(
            self.supply_point, self.contract, self.today, offset_days=30,
            max_day_limit=self.today,
        )

        self.assertIsNone(reading)
        self.assertEqual(Reading.objects.count(), before)

    def test_manual_reading_on_same_date_is_rejected(self):
        """El servidor rebutja una lectura manual amb la data d'una altra."""
        self._reading(100, 50)
        self._reading(10, 100)
        before = Reading.objects.count()

        serializer = ReadingSaveSerializer(data={
            'supply_point': self.supply_point.id,
            'contract': self.contract.id,
            'meter': self.new_meter.id,
            'reading_date': str(self.today - timedelta(days=10)),
            'reading_value': 120,
            'is_control': False,
            'origin': 'manual',
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)
        with self.assertRaises(serializers.ValidationError):
            serializer.save()
        self.assertEqual(Reading.objects.count(), before)


    def test_modify_detects_new_reading_on_existing_date(self):
        """Una lectura nova de 'modificar lectures' amb la data d'una de la base es detecta."""
        self._reading(10, 100)
        data = self._payload(self._item(10, 110, id=-1))
        self.assertEqual(
            find_overlapping_modified_readings(data, []),
            [str(self.today - timedelta(days=10))],
        )

    def test_modify_detects_date_changed_onto_another_reading(self):
        """Canviar la data d'una lectura del bloc a la d'una altra també es detecta."""
        self._reading(10, 100)
        moved = self._reading(30, 90)
        data = self._payload(self._item(10, 90, id=moved.id))
        self.assertEqual(
            find_overlapping_modified_readings(data, [moved.id]),
            [str(self.today - timedelta(days=10))],
        )

    def test_modify_detects_duplicates_in_same_save(self):
        """Dues lectures noves amb la mateixa data al mateix desat es detecten."""
        data = self._payload(self._item(5, 100, id=-1), self._item(5, 105, id=-2))
        self.assertEqual(
            find_overlapping_modified_readings(data, []),
            [str(self.today - timedelta(days=5))],
        )

    def test_modify_allows_replaced_deleted_and_unchanged_readings(self):
        """Substituir o esborrar la lectura d'aquella data, o deixar-la igual, no és un trepitjament."""
        existing = self._reading(10, 100)
        replaced = self._payload(self._item(10, 120, id=-1))
        self.assertEqual(find_overlapping_modified_readings(replaced, [existing.id]), [])
        self.assertEqual(find_overlapping_modified_readings(replaced, [], [existing.id]), [])
        unchanged = self._payload(self._item(10, 100, id=existing.id))
        self.assertEqual(find_overlapping_modified_readings(unchanged, []), [])

    def test_modify_allows_meter_change_close_and_initial(self):
        """El tancament del comptador vell i la inicial del nou comparteixen data."""
        data = self._payload(
            self._item(5, 100, id=-1, is_close=True, meter_id=self.old_meter.id),
            self._item(5, 0, id=-2, is_initial=True),
        )
        self.assertEqual(find_overlapping_modified_readings(data, []), [])

    def test_modify_endpoint_function_rejects_overlap_without_changes(self):
        """modify_existing_readings retorna 400 i no crea res si hi ha trepitjament."""
        self._reading(10, 100)
        before = Reading.objects.count()
        response = modify_existing_readings(self._payload(self._item(10, 110, id=-1)), [])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Reading.objects.count(), before)


@patch('billing.utils.reading_service.effective_route',
       return_value=SimpleNamespace(biller=SimpleNamespace(period_type='trimestral')))
class TestModifiedReadingsTooClose(OverlapBase):
    """«Modificar lectures»: una lectura massa propera a una altra no es pot desar."""

    def test_new_reading_one_day_after_another_is_too_close(self, _route):
        self._reading(200, 50)
        self._reading(100, 80)
        self._reading(10, 100)
        data = self._payload(self._item(9, 101, id=-1))
        self.assertEqual(
            find_too_close_modified_readings(data, []),
            [str(self.today - timedelta(days=9))],
        )

    def test_new_reading_one_day_before_another_is_too_close(self, _route):
        self._reading(200, 50)
        self._reading(100, 80)
        self._reading(10, 100)
        data = self._payload(self._item(11, 99, id=-1))
        self.assertEqual(
            find_too_close_modified_readings(data, []),
            [str(self.today - timedelta(days=11))],
        )

    def test_reading_a_period_away_is_allowed(self, _route):
        self._reading(300, 50)
        self._reading(200, 80)
        data = self._payload(self._item(110, 101, id=-1))
        self.assertEqual(find_too_close_modified_readings(data, []), [])

    def test_modify_rejects_too_close_without_changes(self, _route):
        self._reading(200, 50)
        self._reading(100, 80)
        self._reading(10, 100)
        before = Reading.objects.count()
        response = modify_existing_readings(self._payload(self._item(9, 101, id=-1)), [])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Reading.objects.count(), before)

    def test_unchanged_close_readings_do_not_block(self, _route):
        self._reading(200, 50)
        self._reading(100, 80)
        near_a = self._reading(10, 100)
        near_b = self._reading(9, 101)
        data = self._payload(self._item(10, 100, id=near_a.id), self._item(9, 101, id=near_b.id))
        self.assertEqual(find_too_close_modified_readings(data, []), [])


class TestBillingPeriodWithoutRoute(OverlapBase):
    def test_point_without_route_uses_default_period(self):
        """Sense ruta ni facturador es compta un trimestre en lloc de fallar."""
        previous = self._reading(100, 80)
        self._reading(200, 50)
        with patch('billing.utils.reading_service.effective_route', return_value=None):
            too_close = check_billing_period(
                self.today - timedelta(days=50), self.supply_point, self.new_meter,
                self.contract, previous,
            )
            far = check_billing_period(
                self.today - timedelta(days=5), self.supply_point, self.new_meter,
                self.contract, previous,
            )
        self.assertFalse(too_close)
        self.assertTrue(far)
