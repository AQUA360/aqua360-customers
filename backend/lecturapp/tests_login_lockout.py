"""Login de la LecturApp: límit per IP, bloqueig per usuari i sessions en canviar la contrasenya."""
import json
from datetime import timedelta
from unittest import mock

from axes.models import AccessAttempt
from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.throttling import ScopedRateThrottle

from lecturapp.models import ReadingOperator, Token
from lecturapp.utils.login_lockout_service import axes_username

PASSWORD = 'Rq7-vlm2Xp'
NEW_PASSWORD = 'Zt8-kqw4Lm'


def _token(operator, key):
    # Un token sense data de caducitat compta com a caducat
    return Token.objects.create(operator=operator, token=key, expiration_date=timezone.now() + timedelta(days=1))


class LecturappLoginLockoutTests(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.operator = ReadingOperator.objects.create(name='Operari', surname='Prova', username='operari_lock')
        self.operator.set_password(PASSWORD)

    def _login(self, username, password, ip='10.0.0.1'):
        return self.client.post(
            '/lecturapp/auth/login/', json.dumps({'username': username, 'password': password}),
            content_type='application/json', REMOTE_ADDR=ip,
        )

    def _fail_until_locked(self):
        for _ in range(settings.AXES_FAILURE_LIMIT):
            self.assertEqual(self._login('operari_lock', 'incorrecta').status_code, 401)

    def test_bloqueja_l_operari_despres_de_massa_intents_fallits(self):
        self._fail_until_locked()
        # Des d'una altra IP i amb la contrasenya bona, també queda bloquejat
        response = self._login('operari_lock', PASSWORD, ip='10.0.0.2')
        self.assertEqual(response.status_code, 429)
        self.assertFalse(response.json()['success'])

    def test_el_bloqueig_no_tanca_la_sessio_oberta(self):
        token = self._login('operari_lock', PASSWORD).json()['token']
        self._fail_until_locked()
        response = self.client.get('/lecturapp/auth/profile/', HTTP_X_APP_TOKEN=token)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Token.objects.filter(token=token).exists())

    def test_els_intents_es_desen_amb_prefix_i_no_bloquegen_un_usuari_del_backoffice(self):
        User.objects.create_user(username='operari_lock', password='correcta')
        self._fail_until_locked()
        self.assertTrue(AccessAttempt.objects.filter(username=axes_username('operari_lock')).exists())
        self.assertFalse(AccessAttempt.objects.filter(username='operari_lock').exists())
        response = self.client.post(reverse('login'), {'username': 'operari_lock', 'password': 'correcta'})
        self.assertEqual(response.status_code, 200)

    def test_compta_els_intents_d_usuaris_inexistents(self):
        self._login('no_existeix', 'x')
        self.assertTrue(AccessAttempt.objects.filter(username=axes_username('no_existeix')).exists())

    def test_login_correcte_esborra_els_intents_fallits(self):
        self._login('operari_lock', 'incorrecta')
        self.assertEqual(self._login('operari_lock', PASSWORD).status_code, 200)
        self.assertFalse(AccessAttempt.objects.filter(username=axes_username('operari_lock')).exists())

    def test_limit_per_ip_amb_usuaris_diferents(self):
        with mock.patch.object(ScopedRateThrottle, 'THROTTLE_RATES', {'lecturapp_login': '3/min'}):
            codes = [self._login(f'usuari{i}', 'x').status_code for i in range(4)]
        self.assertEqual(codes, [401, 401, 401, 429])

    def test_canvi_de_contrasenya_manté_aquesta_sessio_i_tanca_les_altres(self):
        other = _token(self.operator, 'altra-sessio')
        current = _token(self.operator, 'aquesta-sessio')
        response = self.client.post('/lecturapp/auth/password-change/', {
            'old_password': PASSWORD, 'new_password': NEW_PASSWORD, 'new_password_confirm': NEW_PASSWORD,
        }, HTTP_X_APP_TOKEN=current.token)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Token.objects.filter(pk=current.pk).exists())
        self.assertFalse(Token.objects.filter(pk=other.pk).exists())

    def test_contrasenya_nova_des_del_backoffice_tanca_totes_les_sessions_i_desbloqueja(self):
        _token(self.operator, 'sessio-1')
        self._fail_until_locked()
        self.operator.set_password(NEW_PASSWORD)
        self.assertFalse(Token.objects.filter(operator=self.operator).exists())
        self.assertEqual(self._login('operari_lock', NEW_PASSWORD).status_code, 200)

    def test_set_password_d_un_operari_sense_desar_nomes_la_xifra(self):
        operator = ReadingOperator(name='Nou', surname='Operari', username='operari_nou')
        operator.set_password(PASSWORD)
        self.assertIsNone(operator.pk)
        self.assertTrue(operator.check_password(PASSWORD))


class LecturappTokenOnlyInHeaderTests(TestCase):
    """El token d'operari no s'accepta a la URL: quedaria als registres d'accés."""

    def setUp(self):
        operator = ReadingOperator.objects.create(name='Operari', surname='Prova', username='operari_url')
        self.token = operator.generate_token().token

    def test_validate_token_ignora_el_token_a_la_url(self):
        response = self.client.get(f'/lecturapp/auth/validate-token/?token={self.token}')
        self.assertEqual(response.status_code, 400)

    def test_validate_token_accepta_la_capcalera(self):
        response = self.client.get('/lecturapp/auth/validate-token/', HTTP_X_APP_TOKEN=self.token)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])


class LecturappTokenExpiryTests(TestCase):
    """Els tokens d'operari caduquen LECTURAPP_TOKEN_MAX_AGE_DAYS després del login, encara que es facin servir."""

    def setUp(self):
        self.operator = ReadingOperator.objects.create(name='Operari', surname='Prova', username='operari_cad')

    def _profile(self, token):
        return self.client.get('/lecturapp/auth/profile/', HTTP_X_APP_TOKEN=token)

    def test_el_token_caduca_als_dies_configurats_i_no_s_allarga_amb_l_us(self):
        token = self.operator.generate_token()
        expected = token.created_at + timedelta(days=settings.LECTURAPP_TOKEN_MAX_AGE_DAYS)
        self.assertAlmostEqual(token.expiration_date, expected, delta=timedelta(seconds=5))

        self.assertEqual(self._profile(token.token).status_code, 200)
        token.refresh_from_db()
        self.assertAlmostEqual(token.expiration_date, expected, delta=timedelta(seconds=5))

    def test_token_antic_allargat_caduca_pel_maxim_des_de_la_creacio(self):
        # Token d'abans del canvi: creat fa més del màxim, però amb la caducitat allargada per l'ús
        token = self.operator.generate_token()
        Token.objects.filter(pk=token.pk).update(
            created_at=timezone.now() - timedelta(days=settings.LECTURAPP_TOKEN_MAX_AGE_DAYS + 1),
            expiration_date=timezone.now() + timedelta(days=50),
        )
        self.assertEqual(self._profile(token.token).status_code, 401)

    @override_settings(LECTURAPP_TOKEN_MAX_AGE_DAYS=7)
    def test_la_durada_es_configurable(self):
        token = self.operator.generate_token()
        self.assertAlmostEqual(
            token.expiration_date, token.created_at + timedelta(days=7), delta=timedelta(seconds=5),
        )
