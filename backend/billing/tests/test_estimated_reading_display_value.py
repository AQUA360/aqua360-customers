from datetime import date
from decimal import Decimal

from django.test import TestCase

from billing.models import Reading
from billing.utils.estimated_reading_value import get_displayed_reading_value
from contract.models import Contract
from coredata.models import ConfigProject
from service.models import Meter


class DisplayedReadingValueTests(TestCase):
    """Una lectura estimada es mostra com la darrera lectura real més el
    consum estimat acumulat de les estimades seguides."""

    @classmethod
    def setUpTestData(cls):
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
        ):
            ConfigProject.objects.get_or_create(token=token, defaults={"value": value})
        cls.meter = Meter.objects.create(code="MTR-EST-DISPLAY")
        cls.contract = Contract.objects.create(token="EST-DISPLAY-1")
        cls.other_contract = Contract.objects.create(token="EST-DISPLAY-2")
        cls.real = cls._reading(date(2026, 1, 31), 100)
        cls.first_estimate = cls._reading(date(2026, 2, 28), 100, 10, estimated=True)
        cls.second_estimate = cls._reading(date(2026, 3, 31), 100, 15, estimated=True)

    @classmethod
    def _reading(cls, reading_date, value, calculated=None, estimated=False, **extra):
        data = {
            "meter": cls.meter,
            "contract": cls.contract,
            "reading_date": reading_date,
            "reading_value": Decimal(value),
            "calculated_value": Decimal(calculated) if calculated is not None else None,
            "is_estimated": estimated,
        }
        data.update(extra)
        return Reading.objects.create(**data)

    def test_real_reading_keeps_its_value(self):
        self.assertEqual(get_displayed_reading_value(self.real), Decimal("100"))

    def test_single_estimate_adds_its_consumption(self):
        self.assertEqual(get_displayed_reading_value(self.first_estimate), Decimal("110"))

    def test_consecutive_estimates_add_all_estimated_consumption(self):
        self.assertEqual(get_displayed_reading_value(self.second_estimate), Decimal("125"))

    def test_estimates_before_last_real_reading_are_not_added(self):
        self._reading(date(2026, 4, 30), 130)
        estimate = self._reading(date(2026, 5, 31), 130, 5, estimated=True)

        self.assertEqual(get_displayed_reading_value(estimate), Decimal("135"))

    def test_inactive_and_other_contract_estimates_are_not_added(self):
        self._reading(date(2026, 3, 15), 100, 50, estimated=True, is_active=False)
        self._reading(
            date(2026, 3, 20), 100, 70, estimated=True, contract=self.other_contract
        )

        self.assertEqual(get_displayed_reading_value(self.second_estimate), Decimal("125"))

    def test_estimates_start_from_corrected_real_reading(self):
        """Si es corregeix la lectura real, les estimades que en depenen la
        prenen com a punt de partida encara que desin el valor antic."""
        Reading.objects.filter(pk=self.real.pk).update(reading_value=Decimal("120"))

        self.assertEqual(get_displayed_reading_value(self.first_estimate), Decimal("130"))
        self.assertEqual(get_displayed_reading_value(self.second_estimate), Decimal("145"))

    def test_shared_cache_reads_sequence_once(self):
        cache = {}
        with self.assertNumQueries(1):
            first = get_displayed_reading_value(self.first_estimate, cache)
            second = get_displayed_reading_value(self.second_estimate, cache)

        self.assertEqual((first, second), (Decimal("110"), Decimal("125")))

    def test_real_reading_needs_no_query(self):
        with self.assertNumQueries(0):
            self.assertEqual(get_displayed_reading_value(self.real), Decimal("100"))

    def test_none_reading(self):
        self.assertIsNone(get_displayed_reading_value(None))
