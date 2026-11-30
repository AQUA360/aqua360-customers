from datetime import date
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from billing.models import Biller, Reading, ReadingBatch
from billing.utils.reading_date_normalization import (
    clamp_margin_days, nearest_cycle_start, normalize_batch_reading_dates,
)
from service.models import Meter, MeterStatus, Route, RoutePosition, SupplyPoint, SupplyPointStatus

TODAY = date(2026, 11, 30)


class TestNearestCycleStart(SimpleTestCase):
    def test_quarter_by_default(self):
        self.assertEqual(nearest_cycle_start(date(2026, 3, 28)), date(2026, 4, 1))
        self.assertEqual(nearest_cycle_start(date(2026, 4, 4)), date(2026, 4, 1))
        self.assertEqual(nearest_cycle_start(date(2026, 12, 29)), date(2027, 1, 1))

    def test_biller_cycle(self):
        # Trimestres que comencen al febrer: 1/2, 1/5, 1/8, 1/11.
        self.assertEqual(nearest_cycle_start(date(2026, 4, 28), 'trimestral', 'feb'), date(2026, 5, 1))
        self.assertEqual(nearest_cycle_start(date(2026, 3, 30), 'mensual', 'jan'), date(2026, 4, 1))

    def test_clamp_margin(self):
        self.assertEqual(clamp_margin_days('7'), 7)
        self.assertEqual(clamp_margin_days(99), 15)
        self.assertEqual(clamp_margin_days(-3), 0)
        self.assertEqual(clamp_margin_days('x'), 5)


@patch('billing.utils.reading_date_normalization.timezone.localdate', return_value=TODAY)
class TestNormalizeBatchReadingDates(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.sp_status = SupplyPointStatus.objects.create(token='SP_NORM', name='Actiu')
        cls.meter_status = MeterStatus.objects.create(token='M_NORM', name='Actiu')

    def setUp(self):
        self.batch = ReadingBatch.objects.create(name='Lot', normalize_reading_dates=True, normalize_reading_dates_margin=5)
        self.meter = Meter.objects.create(code='NORM-1', status=self.meter_status)
        self.sp = SupplyPoint.objects.create(token='NORM-SP1', meter=self.meter, status=self.sp_status)
        self.previous = Reading.objects.create(
            meter=self.meter, supply_point=self.sp, reading_date=date(2026, 7, 2), reading_value=100,
        )

    def _reading(self, reading_date, **kwargs):
        return Reading.objects.create(
            meter=self.meter, supply_point=self.sp, batch=self.batch, previous_reading=self.previous,
            reading_date=reading_date, reading_value=150, consumption_days=0, **kwargs,
        )

    def test_moves_reading_within_margin(self, _today):
        reading = self._reading(date(2026, 9, 27))
        result = normalize_batch_reading_dates(self.batch)
        reading.refresh_from_db()
        self.assertEqual(result['normalized'], 1)
        self.assertEqual(reading.reading_date, date(2026, 10, 1))
        self.assertEqual(reading.original_reading_date, date(2026, 9, 27))
        self.assertEqual(reading.consumption_days, (date(2026, 10, 1) - date(2026, 7, 2)).days)

    def test_keeps_reading_outside_margin(self, _today):
        reading = self._reading(date(2026, 9, 20))
        result = normalize_batch_reading_dates(self.batch)
        reading.refresh_from_db()
        self.assertEqual(result['normalized'], 0)
        self.assertEqual(reading.reading_date, date(2026, 9, 20))
        self.assertIsNone(reading.original_reading_date)

    def test_skips_future_date(self, _today):
        reading = self._reading(date(2026, 12, 29))
        result = normalize_batch_reading_dates(self.batch)
        reading.refresh_from_db()
        self.assertEqual(result['skipped_future'], 1)
        self.assertEqual(reading.reading_date, date(2026, 12, 29))

    def test_skips_when_another_reading_in_between(self, _today):
        reading = self._reading(date(2026, 9, 27))
        Reading.objects.create(meter=self.meter, supply_point=self.sp, reading_date=date(2026, 9, 29), reading_value=140, is_control=False)
        result = normalize_batch_reading_dates(self.batch)
        reading.refresh_from_db()
        self.assertEqual(result['skipped_conflict'], 1)
        self.assertEqual(reading.reading_date, date(2026, 9, 27))

    def test_skips_close_and_initial_readings(self, _today):
        close = self._reading(date(2026, 9, 27), is_close=True)
        normalize_batch_reading_dates(self.batch)
        close.refresh_from_db()
        self.assertEqual(close.reading_date, date(2026, 9, 27))

    def test_moves_copies_together(self, _today):
        reading = self._reading(date(2026, 10, 3))
        sp2 = SupplyPoint.objects.create(token='NORM-SP2', meter=self.meter, status=self.sp_status)
        copy = Reading.objects.create(
            meter=self.meter, supply_point=sp2, batch=self.batch, copied_from=reading,
            reading_date=date(2026, 10, 3), reading_value=150,
        )
        normalize_batch_reading_dates(self.batch)
        reading.refresh_from_db()
        copy.refresh_from_db()
        self.assertEqual(reading.reading_date, date(2026, 10, 1))
        self.assertEqual(copy.reading_date, date(2026, 10, 1))
        self.assertEqual(copy.original_reading_date, date(2026, 10, 3))

    def test_uses_route_biller_cycle(self, _today):
        biller = Biller.objects.create(name='Mensual', period_type='mensual', initial_month='jan')
        route = Route.objects.create(name='Ruta', biller=biller)
        self.sp.route_position = RoutePosition.objects.create(route=route, position=1)
        self.sp.save()
        reading = self._reading(date(2026, 8, 29))
        normalize_batch_reading_dates(self.batch)
        reading.refresh_from_db()
        self.assertEqual(reading.reading_date, date(2026, 9, 1))

    def test_normalization_is_idempotent(self, _today):
        reading = self._reading(date(2026, 9, 27))
        normalize_batch_reading_dates(self.batch)
        result = normalize_batch_reading_dates(self.batch)
        reading.refresh_from_db()
        self.assertEqual(result['normalized'], 0)
        self.assertEqual(reading.original_reading_date, date(2026, 9, 27))
