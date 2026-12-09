from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from billing.models import ReaderAlert, Reading, ReadingBatch
from billing.views.reading_batch_setup_view import ReadingBatchSetupViewSet
from billing.views.reading_view import ReadingViewSet
from contract.models import Contract, ContractStatus
from coredata.models import Address, ConfigProject, Person
from service.models import SupplyPoint
from service.serializers.supply_point_serializer import SupplyPointMinimalContractsSerializer


class ReadingBatchSetupOrderingTests(TestCase):
    """Ordenació dels llistats del pas 3 del lot de lectures (?ordering=[-]clau)."""

    def setUp(self):
        ConfigProject.objects.update_or_create(token='contract_active_token', defaults={'value': 'ACTIU'})
        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': 'BAIXA'})
        self.active = ContractStatus.objects.create(token='ACTIU', name='Actiu')
        self.batch = ReadingBatch.objects.create(name='Lot ordenació')
        self.alert = ReaderAlert.objects.create(token='ALERTA', name='Alerta')
        self.user = get_user_model().objects.create_superuser('admin-ordre', 'a@example.com', 'x')
        self.factory = APIRequestFactory()

        # (token punt, adreça, token contracte, titular, valor lectura, data lectura)
        self.sp_b = self._supply_point('SP-B', 'Carrer Beta 2', 'CTR-2', 'Zeta', 5, date(2026, 10, 2))
        self.sp_a = self._supply_point('SP-A', 'Carrer Alfa 1', 'CTR-3', 'Alfa', 9, date(2026, 10, 1))
        self.sp_c = self._supply_point('SP-C', 'Carrer Gamma 3', 'CTR-1', 'Mig', 7, date(2026, 10, 3))
        # Punt amb alerta però sense contracte ni lectura vàlida: els seus valors són nuls
        self.sp_d = self._supply_point('SP-D', 'Carrer Delta 4', None, None, 8, None)

    def _supply_point(self, token, address, contract_token, holder_name, value, reading_date):
        address_obj = Address.objects.create()
        Address.objects.filter(pk=address_obj.pk).update(address_search=address)
        supply_point = SupplyPoint.objects.create(token=token, address=address_obj)
        contract = None
        if contract_token:
            holder = Person.objects.create(name=holder_name)
            contract = Contract.objects.create(
                token=contract_token, holder=holder, status=self.active,
                is_active=True, supply_point_default=supply_point,
            )
            contract.supply_points.add(supply_point)
        Reading.objects.create(
            batch=self.batch, supply_point=supply_point, contract=contract, is_control=False,
            reader_alert=self.alert, reading_value=value, reading_date=reading_date,
        )
        return supply_point

    def _list(self, **params):
        query = '&'.join(f'{k}={v}' for k, v in {'readings': 'reader_alert', **params}.items())
        request = self.factory.get(f'/?{query}')
        force_authenticate(request, user=self.user)
        response = ReadingBatchSetupViewSet.as_view({'get': 'retrieve'})(request, id=self.batch.id)
        self.assertEqual(response.status_code, 200)
        return [row['token'] for row in response.data['results']]

    def test_sense_ordenacio_o_clau_desconeguda_ordena_per_id(self):
        expected = ['SP-B', 'SP-A', 'SP-C', 'SP-D']
        self.assertEqual(self._list(), expected)
        self.assertEqual(self._list(ordering='camp_inexistent'), expected)
        self.assertEqual(self._list(ordering='-camp_inexistent'), expected)

    def test_ordena_per_camps_del_punt(self):
        self.assertEqual(self._list(ordering='token'), ['SP-A', 'SP-B', 'SP-C', 'SP-D'])
        self.assertEqual(self._list(ordering='-token'), ['SP-D', 'SP-C', 'SP-B', 'SP-A'])
        self.assertEqual(self._list(ordering='address'), ['SP-A', 'SP-B', 'SP-D', 'SP-C'])

    def test_ordena_pel_contracte_i_el_titular_amb_nuls_al_final(self):
        self.assertEqual(self._list(ordering='contract'), ['SP-C', 'SP-B', 'SP-A', 'SP-D'])
        self.assertEqual(self._list(ordering='-contract'), ['SP-A', 'SP-B', 'SP-C', 'SP-D'])
        self.assertEqual(self._list(ordering='holder'), ['SP-A', 'SP-C', 'SP-B', 'SP-D'])
        self.assertEqual(self._list(ordering='-holder'), ['SP-B', 'SP-C', 'SP-A', 'SP-D'])

    def test_ordena_per_la_darrera_lectura_del_punt(self):
        # SP-D no té lectura amb contracte, així que no compta
        self.assertEqual(self._list(ordering='last_reading_value'), ['SP-B', 'SP-C', 'SP-A', 'SP-D'])
        self.assertEqual(self._list(ordering='-last_reading_value'), ['SP-A', 'SP-C', 'SP-B', 'SP-D'])
        self.assertEqual(self._list(ordering='last_reading_date'), ['SP-A', 'SP-B', 'SP-C', 'SP-D'])
        self.assertEqual(self._list(ordering='-last_reading_date'), ['SP-C', 'SP-B', 'SP-A', 'SP-D'])

    def test_la_darrera_lectura_es_la_mes_recent_i_ignora_tancades_i_de_control(self):
        contract = Contract.objects.get(token='CTR-2')
        for kwargs in (
            {'reading_value': 50, 'reading_date': date(2026, 10, 9), 'is_close': True},
            {'reading_value': 60, 'reading_date': date(2026, 10, 9), 'is_control': True},
            {'reading_value': 1, 'reading_date': date(2026, 9, 1)},
        ):
            Reading.objects.create(batch=self.batch, supply_point=self.sp_b, contract=contract, **kwargs)
        # La de valor 5 (data 02/10) continua sent la darrera vàlida de SP-B
        self.assertEqual(self._list(ordering='last_reading_value'), ['SP-B', 'SP-C', 'SP-A', 'SP-D'])

    def test_el_titular_s_ordena_per_nom_i_despres_per_cognom(self):
        Person.objects.filter(name='Alfa').update(surname='Zulu')
        Person.objects.filter(name='Zeta').update(name='Alfa', surname='Alba')
        # Alfa Alba (SP-B), Alfa Zulu (SP-A), Mig (SP-C), sense titular al final (SP-D)
        self.assertEqual(self._list(ordering='holder'), ['SP-B', 'SP-A', 'SP-C', 'SP-D'])
        self.assertEqual(self._list(ordering='-holder'), ['SP-C', 'SP-A', 'SP-B', 'SP-D'])

    def test_amb_lectures_de_diversos_contractes_es_mostra_i_s_ordena_la_mes_recent(self):
        # SP-B té un segon contracte actiu amb una lectura més recent que la del primer
        other = Contract.objects.create(
            token='CTR-9', holder=Person.objects.create(name='Beta'), status=self.active,
            is_active=True, supply_point_default=self.sp_b,
        )
        other.supply_points.add(self.sp_b)
        Reading.objects.create(
            batch=self.batch, supply_point=self.sp_b, contract=other, is_control=False,
            reader_alert=self.alert, reading_value=99, reading_date=date(2026, 10, 20),
        )
        request = self.factory.get('/?readings=reader_alert&ordering=-last_reading_value')
        force_authenticate(request, user=self.user)
        response = ReadingBatchSetupViewSet.as_view({'get': 'retrieve'})(request, id=self.batch.id)
        rows = {row['token']: row for row in response.data['results']}
        # El valor mostrat és el de la lectura més recent i és el mateix pel qual s'ordena
        self.assertEqual(float(rows['SP-B']['last_reading_value']), 99)
        self.assertEqual([row['token'] for row in response.data['results']], ['SP-B', 'SP-A', 'SP-C', 'SP-D'])

    def test_amb_la_mateixa_data_i_creacio_es_mostra_i_s_ordena_la_de_major_id(self):
        contract = Contract.objects.get(token='CTR-3')
        first = Reading.objects.create(
            batch=self.batch, supply_point=self.sp_a, contract=contract, is_control=False,
            reader_alert=self.alert, reading_value=1, reading_date=date(2026, 10, 1),
        )
        second = Reading.objects.create(
            batch=self.batch, supply_point=self.sp_a, contract=contract, is_control=False,
            reader_alert=self.alert, reading_value=2, reading_date=date(2026, 10, 1),
        )
        # La lectura inicial de SP-A (valor 9) també té la mateixa data: tot amb la mateixa creació
        same_creation = Reading.objects.get(supply_point=self.sp_a, reading_value=9).created_at
        Reading.objects.filter(supply_point=self.sp_a).update(created_at=same_creation)
        self.assertGreater(second.id, first.id)

        request = self.factory.get('/?readings=reader_alert&ordering=-last_reading_value')
        force_authenticate(request, user=self.user)
        response = ReadingBatchSetupViewSet.as_view({'get': 'retrieve'})(request, id=self.batch.id)
        rows = {row['token']: row for row in response.data['results']}
        # Es mostra la de major id (la darrera creada), la mateixa que fa servir l'ordenació
        self.assertEqual(float(rows['SP-A']['last_reading_value']), 2)
        self.assertEqual(self._list(ordering='last_reading_value'), ['SP-A', 'SP-B', 'SP-C', 'SP-D'])

    def test_empat_es_resol_per_id_en_els_dos_sentits(self):
        Address.objects.filter(pk__in=[self.sp_a.address_id, self.sp_b.address_id]).update(address_search='Aaa mateix carrer')
        self.assertEqual(self._list(ordering='address')[:2], ['SP-B', 'SP-A'])
        self.assertEqual(self._list(ordering='-address')[-2:], ['SP-B', 'SP-A'])

    def test_l_ordenacio_es_combina_amb_la_cerca(self):
        self.assertEqual(self._list(ordering='token', search='Zeta'), ['SP-B'])
        # Dos punts de la cerca, sense duplicats per l'ordenació d'una anotació
        Address.objects.filter(pk__in=[self.sp_a.address_id, self.sp_c.address_id]).update(address_search='Plaça Major 1')
        self.assertEqual(self._list(ordering='-last_reading_value', search='Major'), ['SP-A', 'SP-C'])
        self.assertEqual(self._list(ordering='last_reading_value', search='Major'), ['SP-C', 'SP-A'])

    def test_el_serialitzador_llista_primer_el_contracte_de_menor_id(self):
        # Dos contractes actius per defecte: el primer del serialitzador és el de menor id
        # (el mateix que usa l'ordenació del pas 3), encara que tingui un token posterior
        supply_point = self.sp_b
        low = Contract.objects.get(token='CTR-2')
        high = Contract.objects.create(
            token='CTR-0', holder=Person.objects.create(name='Aleph'), status=self.active,
            is_active=True, supply_point_default=supply_point,
        )
        self.assertLess(low.id, high.id)
        data = SupplyPointMinimalContractsSerializer(supply_point).data
        self.assertEqual([c['id'] for c in data['contracts']][:2], [low.id, high.id])


class ReadingByBatchMinimalOrderingTests(TestCase):
    """El llistat de lectures assignades accepta ordenar per les seves columnes."""

    def test_ordena_per_fuita_i_per_data_de_lectura(self):
        batch = ReadingBatch.objects.create(name='Lot lectures')
        user = get_user_model().objects.create_superuser('admin-ordre-2', 'b@example.com', 'x')
        old = Reading.objects.create(batch=batch, reading_date=date(2026, 9, 1), reading_value=1, leak_value=30)
        new = Reading.objects.create(batch=batch, reading_date=date(2026, 10, 1), reading_value=2, leak_value=10)

        def ids(ordering):
            request = APIRequestFactory().get(f'/?batch={batch.id}&ordering={ordering}')
            force_authenticate(request, user=user)
            response = ReadingViewSet.as_view({'get': 'list_by_batch_minimal'})(request)
            self.assertEqual(response.status_code, 200)
            return [row['id'] for row in response.data['results']]

        self.assertEqual(ids('leak_value'), [new.id, old.id])
        self.assertEqual(ids('-leak_value'), [old.id, new.id])
        self.assertEqual(ids('reading_date'), [old.id, new.id])
        self.assertEqual(ids('-reading_date'), [new.id, old.id])

    def test_filtra_per_alerta_del_lector_i_ordena_per_consum(self):
        batch = ReadingBatch.objects.create(name='Lot alertes')
        user = get_user_model().objects.create_superuser('admin-ordre-3', 'c@example.com', 'x')
        alert = ReaderAlert.objects.create(token='ALT-A', name='Alerta A')
        other = ReaderAlert.objects.create(token='ALT-B', name='Alerta B')
        low = Reading.objects.create(batch=batch, reading_date=date(2026, 9, 1), reading_value=1, calculated_value=5, reader_alert=alert)
        high = Reading.objects.create(batch=batch, reading_date=date(2026, 9, 2), reading_value=2, calculated_value=20, reader_alert=alert)
        # Lectures d'una altra alerta i sense alerta: no han d'aparèixer mai
        Reading.objects.create(batch=batch, reading_date=date(2026, 9, 3), reading_value=3, calculated_value=1, reader_alert=other)
        Reading.objects.create(batch=batch, reading_date=date(2026, 9, 4), reading_value=4, calculated_value=50)

        def ids(ordering):
            request = APIRequestFactory().get(f'/?batch={batch.id}&reader_alert=Alerta A&ordering={ordering}')
            force_authenticate(request, user=user)
            response = ReadingViewSet.as_view({'get': 'list_by_batch_minimal'})(request)
            self.assertEqual(response.status_code, 200)
            return [row['id'] for row in response.data['results']]

        self.assertEqual(ids('calculated_value'), [low.id, high.id])
        self.assertEqual(ids('-calculated_value'), [high.id, low.id])
