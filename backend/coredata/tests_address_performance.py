from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from coredata.models import City, Country, PostalCode, Province
from coredata.serializers import (
    CitySerializer, CityWithProvinceLightSerializer, CityLightSerializer, ProvinceSerializer,
)
from service.models import Company, Exploitation
from service.serializers.exploitation_serializer import ExploitationLightListSerializer, ExploitationSerializer


def _items(data):
    return data['results'] if isinstance(data, dict) and 'results' in data else data


class AddressEndpointsQueryTests(TestCase):
    """Les rutes de la finestra «Modificar adreça» no fan consultes per municipi/explotació."""

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_superuser('admin', 'a@a.test', 'x'))
        self.country = Country.objects.create(name='Pais', iso_code='ES', is_default=True)
        self.province = Province.objects.create(name='Provincia', token='P1', country=self.country, is_default=True)
        self.company = Company.objects.create(name='Empresa', alias='EMP')
        self.counter = 0

    def _add_cities(self, n):
        cities = []
        for _ in range(n):
            self.counter += 1
            city = City.objects.create(token=f'C{self.counter}', name=f'Municipi {self.counter}', province=self.province)
            # Codis creats en ordre invers per comprovar l'ordenació per code
            for suffix in ('9', '1'):
                pc = PostalCode.objects.create(
                    code=f'{self.counter:04d}{suffix}', province=self.province, country=self.country)
                pc.cities.add(city)
            cities.append(city)
        return cities

    def _add_exploitations(self, n, cities):
        for _ in range(n):
            self.counter += 1
            e = Exploitation.objects.create(token=f'E{self.counter}', name=f'Explotacio {self.counter}', company=self.company)
            e.cities.set(cities)

    def _count(self, url):
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.content)
        return len(ctx), response.json()

    def test_municipis_per_provincia_consultes_constants_i_forma(self):
        self._add_cities(3)
        url = f'/coredata/province/{self.province.id}/cities/'
        few, data = self._count(url)
        self._add_cities(7)
        many, data = self._count(url)
        self.assertEqual(few, many)
        items = _items(data)
        self.assertEqual(len(items), 10)
        city = items[0]
        for key in ('id', 'name', 'is_default', 'postal_codes', 'token', 'province'):
            self.assertIn(key, city)
        codes = [pc['code'] for pc in city['postal_codes']]
        self.assertEqual(codes, sorted(codes))
        self.assertTrue(all('id' in pc and 'code' in pc and 'cities' not in pc for pc in city['postal_codes']))
        self.assertEqual(city['province']['id'], self.province.id)
        self.assertEqual(city['province']['country']['iso_code'], 'ES')

    def test_provincies_consultes_constants_i_forma(self):
        url = '/coredata/province/'
        few, _ = self._count(url)
        for i in range(8):
            Province.objects.create(name=f'Prov {i}', token=f'PX{i}', country=self.country)
        many, data = self._count(url)
        self.assertEqual(few, many)
        for key in ('id', 'name', 'is_default'):
            self.assertIn(key, _items(data)[0])
        self.assertEqual(_items(data)[0]['country']['iso_code'], 'ES')

    def test_llista_explotacions_consultes_constants_i_forma(self):
        cities = self._add_cities(3)
        self._add_exploitations(3, cities)
        url = '/service/exploitation/'
        few, _ = self._count(url)
        more_cities = self._add_cities(4)
        self._add_exploitations(7, cities + more_cities)
        many, data = self._count(url)
        self.assertEqual(few, many)
        items = _items(data)
        self.assertEqual(len(items), 10)
        e = items[0]
        for key in ('id', 'name', 'token', 'company', 'cities', 'code', 'nucli_enabled', 'logo'):
            self.assertIn(key, e)
        self.assertEqual(set(e['company']), {'id', 'name', 'alias', 'is_active'})
        city = e['cities'][0]
        self.assertEqual(city['province']['country']['iso_code'], 'ES')
        self.assertIn('is_default', city['province'])
        codes = [pc['code'] for pc in city['postal_codes']]
        self.assertEqual(codes, sorted(codes))
        self.assertTrue(all({'id', 'code'} <= set(pc) for pc in city['postal_codes']))

    def test_detall_explotacio_conserva_serialitzador_complet(self):
        cities = self._add_cities(2)
        self._add_exploitations(1, cities)
        exploitation = Exploitation.objects.get(token=f'E{self.counter}')
        response = self.client.get(f'/service/exploitation/{exploitation.id}/')
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertIn('country', data['cities'][0]['province'])
        self.assertIn('config', data['company'])
        self.assertIn('company_banks', data['company'])
        self.assertIn('companies', data)


class LightSerializerEquivalenceTests(TestCase):
    """Els camps que conserven els serialitzadors lleugers són idèntics als dels complets."""

    def setUp(self):
        self.country = Country.objects.create(name='Pais', iso_code='ES')
        self.province = Province.objects.create(name='Provincia', token='P1', country=self.country)
        self.company = Company.objects.create(name='Empresa', alias='EMP')
        self.city = City.objects.create(token='C1', name='Municipi', province=self.province)
        for code in ('00002', '00001'):
            PostalCode.objects.create(code=code, province=self.province, country=self.country).cities.add(self.city)
        self.exploitation = Exploitation.objects.create(token='E1', name='Expl', company=self.company)
        self.exploitation.cities.add(self.city)

    def _common(self, old, new, skip=()):
        for key, value in new.items():
            if key in skip:
                continue
            self.assertIn(key, old)
            self.assertEqual(old[key], value, key)

    def test_municipi_lleuger_amb_provincia_niuada(self):
        old = CitySerializer(self.city).data
        new = CityWithProvinceLightSerializer(self.city).data
        self._common(old, new, skip=('postal_codes',))
        old_pcs = {pc['id']: pc for pc in old['postal_codes']}
        for pc in new['postal_codes']:
            self._common(old_pcs[pc['id']], pc)
            self.assertNotIn('cities', pc)

    def test_municipi_lleuger_provincia_pk(self):
        new = CityLightSerializer(self.city).data
        self.assertEqual(new['province'], self.province.id)

    def test_llista_explotacio_lleugera(self):
        old = ExploitationSerializer(self.exploitation).data
        new = ExploitationLightListSerializer(self.exploitation).data
        self._common(old, new, skip=('company', 'cities'))
        self.assertNotIn('companies', new)
        for key in ('id', 'name', 'alias'):
            self.assertEqual(old['company'][key], new['company'][key])
        old_city = old['cities'][0]
        new_city = new['cities'][0]
        self._common(old_city, new_city, skip=('postal_codes',))
        self.assertEqual(old_city['province'], new_city['province'])
