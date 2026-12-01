from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from billing.models import Biller, Billing, Reading, ReadingBatch, ReadingBatchStatus
from billing.permissions import parse_apply_flag
from billing.utils.reading_date_normalization import (
    apply_reading_date_plan, clamp_margin_days, nearest_cycle_start, plan_batch_reading_dates,
)
from billing.views.reading_batch_generate_view import ReadingBatchSummaryView
from coredata.models import ConfigProject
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

    def test_parse_apply_flag(self):
        self.assertTrue(all(parse_apply_flag(v) for v in (True, 1, '1', 'true', ' Yes ', 'on')))
        self.assertFalse(any(parse_apply_flag(v) for v in (False, 0, 2, -1, 1.0, None, '', 'no', [1])))

    def test_clamp_margin(self):
        self.assertEqual(clamp_margin_days('7'), 7)
        self.assertEqual(clamp_margin_days(99), 99)
        self.assertEqual(clamp_margin_days(-3), 0)
        self.assertEqual(clamp_margin_days('x'), 5)


class NormalizationFixture:
    @classmethod
    def setUpTestData(cls):
        cls.sp_status = SupplyPointStatus.objects.create(token='SP_NORM', name='Actiu')
        cls.meter_status = MeterStatus.objects.create(token='M_NORM', name='Actiu')

    def setUp(self):
        self.batch = ReadingBatch.objects.create(name='Lot')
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

    def _normalize(self, margin_days=5, target_date=None):
        plan = plan_batch_reading_dates(self.batch, margin_days, target_date)
        return plan, apply_reading_date_plan(plan)


@patch('billing.utils.reading_date_normalization.timezone.localdate', return_value=TODAY)
class TestNormalizeBatchReadingDates(NormalizationFixture, TestCase):
    def test_plan_does_not_change_readings(self, _today):
        reading = self._reading(date(2026, 9, 27))
        plan = plan_batch_reading_dates(self.batch, 5)
        reading.refresh_from_db()
        self.assertEqual([(item['new_date'], item['status']) for item in plan], [(date(2026, 10, 1), 'move')])
        self.assertEqual(reading.reading_date, date(2026, 9, 27))

    def test_moves_reading_within_margin(self, _today):
        reading = self._reading(date(2026, 9, 27))
        _plan, moved = self._normalize()
        reading.refresh_from_db()
        self.assertEqual(moved, 1)
        self.assertEqual(reading.reading_date, date(2026, 10, 1))
        self.assertEqual(reading.original_reading_date, date(2026, 9, 27))
        self.assertEqual(reading.consumption_days, (date(2026, 10, 1) - date(2026, 7, 2)).days)

    def test_keeps_reading_outside_margin(self, _today):
        reading = self._reading(date(2026, 9, 20))
        plan, moved = self._normalize()
        reading.refresh_from_db()
        self.assertEqual((plan, moved), ([], 0))
        self.assertEqual(reading.reading_date, date(2026, 9, 20))
        self.assertIsNone(reading.original_reading_date)

    def test_skips_future_date(self, _today):
        reading = self._reading(date(2026, 12, 29))
        plan, moved = self._normalize()
        reading.refresh_from_db()
        self.assertEqual([item['status'] for item in plan], ['future'])
        self.assertEqual(moved, 0)
        self.assertEqual(reading.reading_date, date(2026, 12, 29))

    def test_skips_when_another_reading_in_between(self, _today):
        reading = self._reading(date(2026, 9, 27))
        Reading.objects.create(meter=self.meter, supply_point=self.sp, reading_date=date(2026, 9, 29), reading_value=140)
        plan, moved = self._normalize()
        reading.refresh_from_db()
        self.assertEqual([item['status'] for item in plan], ['conflict'])
        self.assertEqual(reading.reading_date, date(2026, 9, 27))

    def test_skips_close_readings(self, _today):
        close = self._reading(date(2026, 9, 27), is_close=True)
        self._normalize()
        close.refresh_from_db()
        self.assertEqual(close.reading_date, date(2026, 9, 27))

    def test_moves_copies_together(self, _today):
        reading = self._reading(date(2026, 10, 3))
        sp2 = SupplyPoint.objects.create(token='NORM-SP2', meter=self.meter, status=self.sp_status)
        copy = Reading.objects.create(
            meter=self.meter, supply_point=sp2, batch=self.batch, copied_from=reading,
            reading_date=date(2026, 10, 3), reading_value=150,
        )
        self._normalize()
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
        self._normalize()
        reading.refresh_from_db()
        self.assertEqual(reading.reading_date, date(2026, 9, 1))

    def test_moves_reading_to_target_date(self, _today):
        near = self._reading(date(2026, 9, 28))
        self._normalize(target_date=date(2026, 9, 25))
        near.refresh_from_db()
        self.assertEqual(near.reading_date, date(2026, 9, 25))
        self.assertEqual(near.original_reading_date, date(2026, 9, 28))

    def test_target_date_ignores_margin(self, _today):
        far = self._reading(date(2026, 10, 30))
        self._normalize(margin_days=0, target_date=date(2026, 9, 25))
        far.refresh_from_db()
        self.assertEqual(far.reading_date, date(2026, 9, 25))
        self.assertEqual(far.original_reading_date, date(2026, 10, 30))

    def test_two_readings_of_same_meter_never_share_date(self, _today):
        first = self._reading(date(2026, 9, 27))
        second = self._reading(date(2026, 10, 5))
        plan, moved = self._normalize(target_date=date(2026, 10, 1))
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual([item['status'] for item in plan], ['move', 'conflict'])
        self.assertEqual(moved, 1)
        self.assertEqual((first.reading_date, second.reading_date), (date(2026, 10, 1), date(2026, 10, 5)))

    def test_skips_reading_with_future_date(self, _today):
        reading = self._reading(date(2026, 12, 5))
        plan, moved = self._normalize(target_date=date(2026, 11, 28))
        reading.refresh_from_db()
        self.assertEqual([item['status'] for item in plan], ['future'])
        self.assertEqual(reading.reading_date, date(2026, 12, 5))

    def test_recalculates_next_reading_days(self, _today):
        reading = self._reading(date(2026, 9, 27))
        following = Reading.objects.create(
            meter=self.meter, supply_point=self.sp, previous_reading=reading,
            reading_date=date(2026, 10, 30), reading_value=180, consumption_days=33,
        )
        self._normalize()
        following.refresh_from_db()
        self.assertEqual(following.consumption_days, (date(2026, 10, 30) - date(2026, 10, 1)).days)

    def test_apply_rechecks_against_current_state(self, _today):
        reading = self._reading(date(2026, 9, 27))
        plan = plan_batch_reading_dates(self.batch, 5)
        Reading.objects.create(meter=self.meter, supply_point=self.sp, reading_date=date(2026, 9, 30), reading_value=140)
        moved = apply_reading_date_plan(plan)
        reading.refresh_from_db()
        self.assertEqual((moved, plan[0]['status']), (0, 'conflict'))
        self.assertEqual(reading.reading_date, date(2026, 9, 27))

    def test_skips_readings_in_a_billing(self, _today):
        billing = Billing.objects.create()
        reading = self._reading(date(2026, 9, 27))
        following = Reading.objects.create(
            meter=self.meter, supply_point=self.sp, previous_reading=reading, billing=billing,
            reading_date=date(2026, 10, 30), reading_value=180, consumption_days=33,
        )
        plan, moved = self._normalize()
        self.assertEqual(([item['status'] for item in plan], moved), (['conflict'], 0))
        Reading.objects.filter(id=following.id).update(billing=None)
        Reading.objects.filter(id=reading.id).update(billing=billing)
        plan, moved = self._normalize()
        self.assertEqual(([item['status'] for item in plan], moved), (['conflict'], 0))

    def test_normalization_keeps_first_original_date(self, _today):
        reading = self._reading(date(2026, 9, 27))
        self._normalize()
        self._normalize(target_date=date(2026, 9, 29))
        reading.refresh_from_db()
        self.assertEqual(reading.reading_date, date(2026, 9, 29))
        self.assertEqual(reading.original_reading_date, date(2026, 9, 27))


@patch('billing.utils.reading_date_normalization.timezone.localdate', return_value=TODAY)
class TestNormalizeDatesEndpoint(NormalizationFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        ConfigProject.objects.update_or_create(token='reading_batch_pending_processing_token', defaults={'value': 'NORM_PP'})
        cls.pending_processing = ReadingBatchStatus.objects.create(token='NORM_PP', name='Pendent de processar')
        cls.user = get_user_model().objects.create_superuser(username='norm-dates', password='x', email='')

    def _post(self, data, user=None):
        view = ReadingBatchSummaryView.as_view({'post': 'normalize_dates'})
        request = APIRequestFactory().post(f'/billing/reading-batch-summary/{self.batch.id}/normalize-dates/', data, format='json')
        force_authenticate(request, user=user or self.user)
        return view(request, pk=self.batch.id)

    def test_preview_then_apply(self, _today):
        self.batch.status = self.pending_processing
        self.batch.save()
        reading = self._reading(date(2026, 9, 27))

        preview = self._post({'margin_days': 5})
        reading.refresh_from_db()
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.data['to_move'], 1)
        self.assertEqual(reading.reading_date, date(2026, 9, 27))

        applied = self._post({'margin_days': 5, 'apply': True})
        reading.refresh_from_db()
        self.assertEqual(applied.data['normalized'], 1)
        self.assertEqual(reading.reading_date, date(2026, 10, 1))

    def test_rejects_batch_outside_step_3(self, _today):
        self._reading(date(2026, 9, 27))
        response = self._post({'margin_days': 5, 'apply': True})
        self.assertEqual(response.status_code, 409)

    def test_apply_requires_change_permission(self, _today):
        self.batch.status = self.pending_processing
        self.batch.save()
        reading = self._reading(date(2026, 9, 27))
        viewer = get_user_model().objects.create_user(username='norm-viewer', password='x')
        viewer.user_permissions.add(Permission.objects.get(codename='view_reading', content_type__app_label='billing'))
        viewer = get_user_model().objects.get(pk=viewer.pk)

        preview = self._post({'margin_days': 5}, viewer)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(self._post({'margin_days': 5, 'apply': True}, viewer).status_code, 403)
        # Un valor que no és «cert» per a la vista tampoc no ho és per al permís: només previsualitza.
        self.assertFalse(self._post({'margin_days': 5, 'apply': 2}, viewer).data['applied'])
        reading.refresh_from_db()
        self.assertEqual(reading.reading_date, date(2026, 9, 27))

    def test_rejects_invalid_date(self, _today):
        self.batch.status = self.pending_processing
        self.batch.save()
        response = self._post({'margin_days': 5, 'target_date': 'x'})
        self.assertEqual(response.status_code, 400)
