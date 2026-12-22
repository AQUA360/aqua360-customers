from django.test import TestCase

from lecturapp.serializers import _consumption_margin
from billing.utils.reading_service import get_reading_consumption_factors
from coredata.models import ConfigProject

MIN_TOKEN = 'reading_consumption_min_factor'
MAX_TOKEN = 'reading_consumption_max_factor'


class TestReadingConsumptionFactors(TestCase):
    def _set(self, token, value):
        ConfigProject.objects.update_or_create(token=token, defaults={'name': token, 'value': value})

    def setUp(self):
        ConfigProject.objects.filter(token__in=[MIN_TOKEN, MAX_TOKEN]).delete()

    def test_defaults_without_config(self):
        self.assertEqual(get_reading_consumption_factors(), (0.3, 1.7))

    def test_configured_values(self):
        self._set(MIN_TOKEN, '0.1')
        self._set(MAX_TOKEN, '3')
        self.assertEqual(get_reading_consumption_factors(), (0.1, 3.0))

    def test_decimal_comma_is_accepted(self):
        self._set(MAX_TOKEN, '2,5')
        self.assertEqual(get_reading_consumption_factors(), (0.3, 2.5))

    def test_invalid_value_falls_back_to_default(self):
        self._set(MIN_TOKEN, 'abc')
        self._set(MAX_TOKEN, '-1')
        self.assertEqual(get_reading_consumption_factors(), (0.3, 1.7))

    def test_min_greater_than_max_falls_back_to_defaults(self):
        self._set(MIN_TOKEN, '5')
        self._set(MAX_TOKEN, '2')
        self.assertEqual(get_reading_consumption_factors(), (0.3, 1.7))

    def test_non_finite_values_fall_back_to_default(self):
        self._set(MIN_TOKEN, 'nan')
        self._set(MAX_TOKEN, 'inf')
        self.assertEqual(get_reading_consumption_factors(), (0.3, 1.7))
        self._set(MAX_TOKEN, '1e309')
        self.assertEqual(get_reading_consumption_factors(), (0.3, 1.7))

    def test_duplicated_token_uses_first_valid_row(self):
        ConfigProject.objects.create(token=MAX_TOKEN, name=MAX_TOKEN, value='2.5')
        ConfigProject.objects.create(token=MAX_TOKEN, name=MAX_TOKEN, value='9')
        self.assertEqual(get_reading_consumption_factors(), (0.3, 2.5))

    def test_margin_overflow_uses_default_factors(self):
        self.assertEqual(_consumption_margin(20, 0.3, 1e308), (20 * 0.3, 20 * 1.7))
        self.assertEqual(_consumption_margin(20, 0.5, 2), (10, 40))
