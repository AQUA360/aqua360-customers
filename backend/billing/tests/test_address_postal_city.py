from types import SimpleNamespace

from django.test import SimpleTestCase

from coredata.utils.address_utils import get_address_postal_city


class AddressPostalCityTests(SimpleTestCase):
    def test_linked_city(self):
        address = SimpleNamespace(postal_code='25001', city=SimpleNamespace(name='Lleida'), city_name=None)
        self.assertEqual(get_address_postal_city(address), '25001 Lleida')

    def test_manual_city_outside_spain(self):
        address = SimpleNamespace(postal_code='AD700', city=None, city_name='Escaldes-Engordany')
        self.assertEqual(get_address_postal_city(address), 'AD700 Escaldes-Engordany')

    def test_missing_city_and_postal_code(self):
        address = SimpleNamespace(postal_code=None, city=None, city_name=None)
        self.assertIsNone(get_address_postal_city(address))
        self.assertIsNone(get_address_postal_city(None))
