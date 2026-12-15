from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from coredata.models import City, Street, StreetNumber, StreetNumberType
from service.models import Connection, ConnectionRequest, ConnectionRequestStatus, ConnectionStatus, Exploitation


class DuplicateAddressTests(TestCase):
    """Avís no bloquejant d'escomeses i sol·licituds a la mateixa adreça exacta."""

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_superuser('admin', 'a@a.test', 'x'))
        self.city = City.objects.create(token='CITY1', name='Ciutat')
        self.street = Street.objects.create(name='Carrer de prova', city=self.city)
        self.t_n = StreetNumberType.objects.create(type='N', description='Número')
        self.t_sn = StreetNumberType.objects.create(type='SN', description='S/N')
        self.number = StreetNumber.objects.create(street=self.street, number_type=self.t_n, number=10)
        self.other_number = StreetNumber.objects.create(street=self.street, number_type=self.t_n, number=12)
        self.exploitation = Exploitation.objects.create(name='Explotació de prova')
        self.active = ConnectionStatus.objects.create(token='1', name='En execució')
        self.covered = ConnectionStatus.objects.create(token='3', name='Tapada')
        self.req_draft = ConnectionRequestStatus.objects.create(token='draft', name='Esborrany')
        self.req_installed = ConnectionRequestStatus.objects.create(token='1', name='Instal·lada')
        self.req_rejected = ConnectionRequestStatus.objects.create(token='-1', name='Rebutjada')

    def _connection(self, token='C1', number=None, extra=None, **kwargs):
        return Connection.objects.create(
            token=token, address_street=self.street, address_street_number=number or self.number,
            address_city=self.city, address_extra=extra, exploitation=self.exploitation,
            status=kwargs.pop('status', self.active), **kwargs)

    def _request(self, token='R1', number=None, **kwargs):
        return ConnectionRequest.objects.create(
            token=token, address_street=self.street, address_street_number=number or self.number,
            address_city=self.city, exploitation=self.exploitation,
            status=kwargs.pop('status', self.req_draft), **kwargs)

    def _check(self, kind='connection', number=None, **extra):
        params = {'street': self.street.id, 'street_number': (number or self.number).id, 'city': self.city.id}
        params.update(extra)
        url = f'/service/{"connection" if kind == "connection" else "connection-request"}/check-duplicate-address/'
        response = self.client.get(url, params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_coincidencia(self):
        conn = self._connection()
        data = self._check()
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['duplicates'][0]['id'], conn.id)
        self.assertEqual(data['duplicates'][0]['kind'], 'connection')
        self.assertEqual(data['duplicates'][0]['exploitation_name'], 'Explotació de prova')

    def test_numero_diferent(self):
        self._connection(number=self.other_number)
        self.assertEqual(self._check()['count'], 0)

    def test_numero_amb_mateixos_valors_i_id_diferent(self):
        copy = StreetNumber.objects.create(street=self.street, number_type=self.t_n, number=10)
        self._connection(number=copy)
        self.assertEqual(self._check()['count'], 1)

    def test_extra_igual_i_diferent(self):
        self._connection(extra=' Bar ')
        self.assertEqual(self._check(address_extra='Bar')['count'], 1)
        self.assertEqual(self._check(address_extra='Local')['count'], 0)
        self.assertEqual(self._check()['count'], 0)

    def test_extra_buit_equival_a_null(self):
        self._connection(extra='')
        self.assertEqual(self._check()['count'], 1)

    def test_exclou_la_propia(self):
        conn = self._connection()
        self.assertEqual(self._check(exclude_connection_id=conn.id)['count'], 0)

    def test_exclou_escomesa_de_la_sollicitud(self):
        conn = self._connection()
        req = self._request(status=self.req_installed, connection=conn)
        self.assertEqual(self._check('request', exclude_request_id=req.id)['count'], 0)

    def test_inactiva_i_tapada_ignorades(self):
        self._connection(token='C1', is_active=False)
        self._connection(token='C2', status=self.covered)
        self.assertEqual(self._check()['count'], 0)

    def test_sollicitud_rebutjada_instal_lada_o_amb_escomesa_ignorades(self):
        conn = self._connection(token='C9', number=self.other_number)
        self._request('R1', status=self.req_rejected)
        self._request('R2', status=self.req_installed)
        self._request('R3', connection=conn)
        self.assertEqual(self._check()['count'], 0)

    def test_sollicitud_activa_compta(self):
        req = self._request()
        data = self._check()
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['duplicates'][0]['kind'], 'request')
        self.assertEqual(self._check(exclude_request_id=req.id)['count'], 0)

    def test_sn_no_avisa(self):
        sn = StreetNumber.objects.create(street=self.street, number_type=self.t_sn)
        self._connection(number=sn)
        self.assertEqual(self._check(number=sn)['count'], 0)

    def test_sense_adreca(self):
        self._connection()
        response = self.client.get('/service/connection/check-duplicate-address/')
        self.assertEqual(response.json(), {'count': 0, 'duplicates': []})
        response = self.client.get('/service/connection/check-duplicate-address/', {'street': self.street.id})
        self.assertEqual(response.json(), {'count': 0, 'duplicates': []})

    def test_sollicitud_amb_edifici_o_escala_diferent(self):
        self._request(address_building='A', address_stair='1')
        self.assertEqual(self._check('request', building='A', stair='1')['count'], 1)
        self.assertEqual(self._check('request', building='A', stair='2')['count'], 0)
        self.assertEqual(self._check('request', building='B', stair='1')['count'], 0)

    def test_maxim_cinc_i_recompte_total(self):
        for i in range(7):
            self._connection(token=f'C{i}')
        data = self._check()
        self.assertEqual(data['count'], 7)
        self.assertEqual(len(data['duplicates']), 5)

    def test_sufixos_amb_espais_coincideixen(self):
        spaced = StreetNumber.objects.create(street=self.street, number_type=self.t_n, number=14, number_suffix=' A ')
        plain = StreetNumber.objects.create(street=self.street, number_type=self.t_n, number=14, number_suffix='A')
        self._connection(number=spaced)
        self.assertEqual(self._check(number=plain)['count'], 1)
        self.assertEqual(self._check(number=spaced)['count'], 1)

    def _check_values(self, kind='connection', **values):
        params = {'street': self.street.id, 'city': self.city.id}
        params.update(values)
        url = f'/service/{"connection" if kind == "connection" else "connection-request"}/check-duplicate-address/'
        response = self.client.get(url, params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_cerca_per_valors_sense_id(self):
        conn = self._connection()
        data = self._check_values(number_type='N', number=10)
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['duplicates'][0]['id'], conn.id)
        self.assertEqual(self._check_values(kind='request', number_type='N', number=10)['count'], 1)
        self.assertEqual(self._check_values(number_type='N', number=11)['count'], 0)

    def test_cerca_per_valors_amb_sufixos_i_final(self):
        suffixed = StreetNumber.objects.create(street=self.street, number_type=self.t_n, number=20, number_suffix='A')
        self._connection(number=suffixed)
        self.assertEqual(self._check_values(number_type='N', number=20, number_suffix=' A ')['count'], 1)
        self.assertEqual(self._check_values(number_type='N', number=20)['count'], 0)
        self.assertEqual(self._check_values(number_type='N', number=20, number_suffix='B')['count'], 0)
        t_r = StreetNumberType.objects.create(type='R', description='Rang')
        ranged = StreetNumber.objects.create(street=self.street, number_type=t_r, number=30, number_end=34)
        self._connection(token='C2', number=ranged)
        self.assertEqual(self._check_values(number_type='R', number=30, number_end=34)['count'], 1)
        self.assertEqual(self._check_values(number_type='R', number=30, number_end=36)['count'], 0)
        self.assertEqual(self._check_values(number_type='N', number=30)['count'], 0)

    def test_cerca_per_valors_sn_o_incompleta_no_avisa(self):
        self._connection()
        self.assertEqual(self._check_values(number_type='SN')['count'], 0)
        self.assertEqual(self._check_values(number_type='N')['count'], 0)
        self.assertEqual(self._check_values(number='10')['count'], 0)

    def test_cerca_per_valors_exclou_propia_i_respecta_cp_i_permisos(self):
        conn = self._connection()
        self.assertEqual(self._check_values(number_type='N', number=10, exclude_connection_id=conn.id)['count'], 0)
        other_city = City.objects.create(token='CITY2', name='Altra')
        self.assertEqual(self._check_values(number_type='N', number=10, city=other_city.id)['count'], 0)
        client = self._restricted_client('view_connectionrequest')
        response = client.get('/service/connection-request/check-duplicate-address/',
                              {'street': self.street.id, 'number_type': 'N', 'number': 10})
        self.assertEqual(response.json()['count'], 0)

    def _restricted_client(self, *codenames):
        from django.contrib.auth.models import Permission
        user = User.objects.create_user('limited', 'l@a.test', 'x')
        user.user_permissions.set(Permission.objects.filter(content_type__app_label='service', codename__in=codenames))
        client = APIClient()
        client.force_authenticate(user)
        return client

    def test_permisos_de_lectura_per_model(self):
        self._connection()
        self._request()
        params = {'street': self.street.id, 'street_number': self.number.id, 'city': self.city.id}
        cases = (
            (('view_connection', 'view_connectionrequest'), 2, {'connection', 'request'}),
            (('view_connection',), 1, {'connection'}),
            (('view_connectionrequest',), 1, {'request'}),
        )
        for perms, count, kinds in cases:
            User.objects.filter(username='limited').delete()
            client = self._restricted_client(*perms)
            for view_url, needed in (('connection', 'view_connection'), ('connection-request', 'view_connectionrequest')):
                response = client.get(f'/service/{view_url}/check-duplicate-address/', params)
                if needed in perms:
                    self.assertEqual(response.status_code, 200, response.content)
                    data = response.json()
                    self.assertEqual(data['count'], count)
                    self.assertEqual({d['kind'] for d in data['duplicates']}, kinds)
                else:
                    self.assertEqual(response.status_code, 403)
