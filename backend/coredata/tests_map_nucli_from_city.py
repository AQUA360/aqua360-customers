from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from coredata.models import Address, City, Country, Province, Street
from service.models import Company, Exploitation


class MapNucliFromCityTests(TestCase):
    def setUp(self):
        self.country = Country.objects.create(name='Pais', iso_code='ES', is_default=True)
        self.province = Province.objects.create(name='Provincia', token='P1', country=self.country)
        self.target = City.objects.create(token='T', name='Municipi X', province=self.province)
        self.vall = City.objects.create(token='V', name='VALL ALTA (MUNICIPI X)', province=self.province)
        self.plain = City.objects.create(token='S', name='SENSE PARENTESI', province=self.province)
        self.other = City.objects.create(token='O', name='POBLE (ALTRE MUNICIPI)', province=self.province)
        self.empty = City.objects.create(token='E', name='  (MUNICIPI X)', province=self.province)
        self.street = Street.objects.create(name='Major', city=self.target)

    def _address(self, city, nucli=None, **kw):
        a = Address(street=self.street, city=city, country=self.country, nucli=nucli, **kw)
        a.save()
        return a

    def _run(self, *args, **kw):
        out = StringIO()
        municipality = kw.pop('municipality', 'municipi x')
        call_command('map_nucli_from_city', '--municipality', municipality, *args, stdout=out)
        return out.getvalue()

    def test_dry_run_no_escriu(self):
        a = self._address(self.vall)
        out = self._run('--legacy-nucli', 'FIX', '--dry-run')
        a.refresh_from_db()
        self.assertEqual(a.city_id, self.vall.pk)
        self.assertIsNone(a.nucli)
        self.assertIn('SIMULACRE', out)
        self.assertIn('canvien: 1', out)

    def test_apply_canvia_ciutat_nucli_i_search_sense_tocar_updated_at(self):
        a = self._address(self.vall)
        updated = a.updated_at
        self._run()
        a.refresh_from_db()
        self.assertEqual(a.city_id, self.target.pk)
        self.assertEqual(a.nucli, 'VALL ALTA')
        self.assertIn('VALL ALTA', a.address_search)
        self.assertIn('Municipi X', a.address_search)
        self.assertNotIn('(', a.address_search)
        self.assertEqual(a.updated_at, updated)

    def test_idempotent(self):
        self._address(self.vall)
        self._address(self.plain, nucli='FIX')
        self._run('--legacy-nucli', 'FIX')
        out = self._run('--legacy-nucli', 'FIX')
        self.assertIn('canvien: 0', out)
        self.assertIn('ja correctes: 2', out)

    def test_legacy_nucli_buidat_nomes_sense_parentesi(self):
        a = self._address(self.plain, nucli='FIX')
        b = self._address(self.plain, nucli='ALTRE')
        self._run('--legacy-nucli', 'FIX')
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertIsNone(a.nucli)
        self.assertEqual(a.city_id, self.plain.pk)
        self.assertEqual(b.nucli, 'ALTRE')
        self.assertNotIn('FIX', a.address_search)

    def test_altre_municipi_no_es_toca(self):
        a = self._address(self.other, nucli='FIX')
        out = self._run('--legacy-nucli', 'FIX')
        a.refresh_from_db()
        self.assertEqual(a.city_id, self.other.pk)
        self.assertEqual(a.nucli, 'FIX')
        self.assertIn('POBLE (ALTRE MUNICIPI): 1', out)

    def test_nom_buit_per_revisar(self):
        a = self._address(self.empty, nucli='ABANS')
        out = self._run()
        a.refresh_from_db()
        self.assertEqual(a.nucli, 'ABANS')
        self.assertEqual(a.city_id, self.target.pk)
        self.assertIn('per revisar (nom buit): 1', out)

    def test_desti_inexistent(self):
        with self.assertRaises(CommandError):
            self._run(municipality='NO EXISTEIX')

    def test_desti_duplicat(self):
        City.objects.create(token='T2', name='MUNICIPI X', province=self.province)
        a = self._address(self.vall)
        with self.assertRaises(CommandError):
            self._run()
        a.refresh_from_db()
        self.assertEqual(a.city_id, self.vall.pk)

    def test_provincies_diferents(self):
        p2 = Province.objects.create(name='Altra', token='P2', country=self.country)
        City.objects.create(token='V2', name='ALTRA VALL (MUNICIPI X)', province=p2)
        with self.assertRaises(CommandError):
            self._run()

    def test_clear_exploitation_default(self):
        company = Company.objects.create(name='Empresa', alias='EMP')
        e1 = Exploitation.objects.create(token='E1', name='A', company=company, nucli_default='FIX')
        e2 = Exploitation.objects.create(token='E2', name='B', company=company, nucli_default='ALTRE')
        self._run('--legacy-nucli', 'FIX', '--clear-exploitation-default')
        e1.refresh_from_db()
        e2.refresh_from_db()
        self.assertEqual(e1.nucli_default, '')
        self.assertEqual(e2.nucli_default, 'ALTRE')

    def test_clear_exploitation_default_sense_legacy(self):
        with self.assertRaises(CommandError):
            self._run('--clear-exploitation-default')

    def test_grups_nous(self):
        self._address(self.vall, postal_code='1')
        self._address(self.vall, postal_code='1', nucli='VALL ALTA')
        out = self._run('--dry-run')
        self.assertIn('Grups amb duplicats: 0 -> 1 (nous: 1)', out)
