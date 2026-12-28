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
        replaced = self._payload(self._item(10, 120, id=existing.id))
        self.assertEqual(find_overlapping_modified_readings(replaced, [existing.id]), [])
        new_at_same_date = self._payload(self._item(10, 120, id=-1))
        self.assertEqual(find_overlapping_modified_readings(new_at_same_date, [], [existing.id]), [])
        unchanged = self._payload(self._item(10, 100, id=existing.id))
        self.assertEqual(find_overlapping_modified_readings(unchanged, []), [])

    def test_modify_rejects_new_reading_when_listed_reading_is_not_replaced(self):
        """Indicar l'id d'una lectura a readings_to_update no la substitueix si no porta cap element."""
        existing = self._reading(10, 100)
        data = self._payload(self._item(10, 120, id=-1))
        self.assertEqual(
            find_overlapping_modified_readings(data, [existing.id]),
            [str(self.today - timedelta(days=10))],
        )

    def _second_contract(self):
        """Un segon contracte actiu amb el mateix punt (i comptador)."""
        contract = Contract.objects.create(
            company=self.contract.company, token="CON-EMC-2", total_persons=2,
            registration_date=self.today - timedelta(days=400), status=self.contract.status,
            is_active=True, supply_point_default=self.supply_point,
            holder=Person.objects.create(name="Holder2", surname="EMC", token="holder-emc-2"),
        )
        contract.supply_points.add(self.supply_point)
        return contract

    def test_modify_rejects_add_to_all_when_another_contract_has_the_date(self):
        """Amb add_to_all es valida també l'estat dels altres contractes abans de desar."""
        other = self._second_contract()
        Reading.objects.create(
            supply_point=self.supply_point, contract=other, meter=self.new_meter,
            reading_date=self.today - timedelta(days=10), reading_value=90, calculated_value=0,
        )
        data = self._payload(self._item(10, 120, id=-1, add_to_all=True))
        self.assertEqual(
            find_overlapping_modified_readings(data, []),
            [str(self.today - timedelta(days=10))],
        )
        without_copy = self._payload(self._item(10, 120, id=-1))
        self.assertEqual(find_overlapping_modified_readings(without_copy, []), [])

    def test_modify_rejects_date_change_that_duplicates_a_linked_copy(self):
        """Canviar la data d'una lectura es replica a les còpies: no pot duplicar-ne cap."""
        other = self._second_contract()
        original = self._reading(30, 90)
        copy = Reading.objects.create(
            supply_point=self.supply_point, contract=other, meter=self.new_meter,
            reading_date=original.reading_date, reading_value=90, calculated_value=0,
            copied_from=original,
        )
        Reading.objects.create(
            supply_point=self.supply_point, contract=other, meter=self.new_meter,
            reading_date=self.today - timedelta(days=10), reading_value=95, calculated_value=0,
        )
        data = self._payload(self._item(10, 90, id=original.id))
        self.assertEqual(
            find_overlapping_modified_readings(data, [original.id]),
            [str(self.today - timedelta(days=10))],
        )
        self.assertTrue(copy.is_active)

    def test_manual_reading_with_add_to_all_rejects_other_contract_duplicate(self):
        """El desament manual amb add_to_all no crea un duplicat en un altre contracte."""
        other = self._second_contract()
        self._reading(100, 50)
        Reading.objects.create(
            supply_point=self.supply_point, contract=other, meter=self.new_meter,
            reading_date=self.today - timedelta(days=10), reading_value=90, calculated_value=0,
        )
        before = Reading.objects.count()
        serializer = ReadingSaveSerializer(data={
            'supply_point': self.supply_point.id, 'contract': self.contract.id,
            'meter': self.new_meter.id, 'reading_date': str(self.today - timedelta(days=10)),
            'reading_value': 120, 'is_control': False, 'origin': 'manual', 'add_to_all': True,
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)
        with self.assertRaises(serializers.ValidationError):
            serializer.save()
        self.assertEqual(Reading.objects.count(), before)

    def test_manual_reading_reusing_pending_reading_still_rejects_duplicate_date(self):
        """Reutilitzar una lectura pendent no s'ha de saltar el control de data duplicada."""
        self._reading(100, 50)
        self._reading(10, 100)
        pending = self._reading(20, None)
        serializer = ReadingSaveSerializer(data={
            'supply_point': self.supply_point.id, 'contract': self.contract.id,
            'meter': self.new_meter.id, 'reading_date': str(self.today - timedelta(days=10)),
            'reading_value': 120, 'is_control': False, 'origin': 'manual',
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)
        with self.assertRaises(serializers.ValidationError):
            serializer.save()
        pending.refresh_from_db()
        self.assertEqual(pending.reading_date, self.today - timedelta(days=20))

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


class TestModifiedReadingsTooCloseDetails(OverlapBase):
    def test_uses_biller_of_the_selected_supply_point(self):
        """El facturador és el del punt que es modifica, no el predeterminat del contracte."""
        sp_status = self.supply_point.status
        monthly_point = SupplyPoint.objects.create(
            name="Supply Point EMC 2", token="SP-EMC-2", meter=self.old_meter, status=sp_status,
        )
        self.contract.supply_points.add(monthly_point)
        for days_ago, value in [(200, 50), (100, 80)]:
            Reading.objects.create(
                supply_point=monthly_point, contract=self.contract, meter=self.old_meter,
                reading_date=self.today - timedelta(days=days_ago), reading_value=value, calculated_value=0,
            )

        def route(point):
            period = 'mensual' if point.id == monthly_point.id else 'trimestral'
            return SimpleNamespace(biller=SimpleNamespace(period_type=period))

        data = [{
            'supply_point_id': monthly_point.id, 'contract_id': self.contract.id,
            'readings': [self._item(70, 100, id=-1, meter_id=self.old_meter.id)],
        }]
        with patch('billing.utils.reading_service.effective_route', side_effect=route):
            self.assertEqual(find_too_close_modified_readings(data, []), [])

    @patch('billing.utils.reading_service.effective_route',
           return_value=SimpleNamespace(biller=SimpleNamespace(period_type='trimestral')))
    def test_first_pair_of_regular_readings_is_checked(self, _route):
        """Entre la primera lectura normal i la nova també es comprova la separació."""
        self._reading(200, 0, is_initial=True)
        self._reading(110, 50)
        data = self._payload(self._item(109, 55, id=-1))
        self.assertEqual(
            find_too_close_modified_readings(data, []),
            [str(self.today - timedelta(days=109))],
        )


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


class TestBillingPeriodAfterMeterChange(OverlapBase):
    @patch('billing.utils.reading_service.effective_route', return_value=None)
    def test_previous_reading_after_close_allows_close_reading(self, _route):
        """Si l'anterior és la primera del comptador nou (la seva anterior és un tancament), es deixa afegir."""
        self._reading(200, 50)
        close = self._reading(10, 90, meter=self.old_meter, is_close=True)
        first_new = self._reading(10, 0, previous_reading=close)
        regular = self._reading(100, 80, previous_reading=None)
        date = self.today - timedelta(days=5)
        self.assertTrue(check_billing_period(date, self.supply_point, self.new_meter, self.contract, first_new))
        # Sense tancament previ, la mateixa lectura massa propera continua bloquejada.
        self.assertFalse(check_billing_period(
            self.today - timedelta(days=70), self.supply_point, self.new_meter, self.contract, regular))

    @patch('billing.utils.reading_service.effective_route', return_value=None)
    def test_close_exception_keeps_next_reading_limit(self, _route):
        """L'excepció només afecta l'anterior: una lectura massa propera a la següent continua bloquejada."""
        close = self._reading(120, 90, meter=self.old_meter, is_close=True)
        first_new = self._reading(120, 0, previous_reading=close)
        self._reading(30, 20, previous_reading=first_new)
        too_close_to_next = self.today - timedelta(days=31)
        self.assertFalse(check_billing_period(
            too_close_to_next, self.supply_point, self.new_meter, self.contract, first_new))
