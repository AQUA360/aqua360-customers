"""Control d'accés per dispositiu i adreça IP (coredata.LoginAccess)."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from coredata.models import AuthSessionToken, LoginAccess, LoginEvent
from coredata.utils import login_access_service, login_event_service

PROTECTED_URL = "/auth/permission/my-permissions/"
ADDRESS_1 = "192.0.2.10"
ADDRESS_2 = "198.51.100.20"


@override_settings(
    LOGIN_ACCESS_CONTROL=True,
    LOGIN_ACCESS_APPROVAL=True,
    ENV="",
    AUTH_TOKEN_NON_EXPIRING_USERS=[],
    EXTRA_SUPERUSER_USERNAMES=(),
)
@mock.patch("coredata.tasks.send_login_access_pending_email.delay")
class LoginAccessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("persona", "persona@example.com", "pwd")
        self.superuser = User.objects.create_superuser("customers", "su@example.com", "pwd-su")

    def login(self, username="persona", password="pwd", device_id=None, ip=ADDRESS_1):
        data = {"username": username, "password": password}
        if device_id:
            data["device_id"] = device_id
        return self.client.post(reverse("login"), data, REMOTE_ADDR=ip)

    def get(self, key, ip=ADDRESS_1):
        return self.client.get(PROTECTED_URL, HTTP_AUTHORIZATION=f"Token {key}", REMOTE_ADDR=ip)

    def superuser_token(self):
        call_command("login_access", "add-network", "customers", ADDRESS_1, stdout=mock.MagicMock())
        return self.login("customers", "pwd-su").json()["token"]

    def test_primer_login_passa_i_registra_el_dispositiu(self, _email):
        response = self.login()
        self.assertEqual(response.status_code, 200)
        device_id = response.json()["device_id"]
        row = LoginAccess.objects.get(user=self.user)
        self.assertEqual(row.kind, LoginAccess.KIND_DEVICE)
        self.assertEqual(row.status, LoginAccess.STATUS_TRUSTED)
        self.assertEqual(row.device_hash, login_access_service.hash_device_secret(device_id))
        self.assertEqual(AuthSessionToken.objects.get(key=response.json()["token"]).login_access, row)

    def test_dispositiu_conegut_torna_a_entrar(self, _email):
        device_id = self.login().json()["device_id"]
        response = self.login(device_id=device_id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["device_id"], device_id)

    def test_dispositiu_conegut_des_d_una_adreca_nova_es_de_confianca(self, _email):
        device_id = self.login().json()["device_id"]
        response = self.login(device_id=device_id, ip=ADDRESS_2)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            LoginAccess.objects.filter(user=self.user, status=LoginAccess.STATUS_TRUSTED).count(), 2
        )

    def test_dispositiu_nou_queda_pendent_i_avisa(self, email):
        self.login()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.login()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], login_access_service.CODE_PENDING)
        self.assertTrue(response.json()["device_id"])
        pending = LoginAccess.objects.get(user=self.user, status=LoginAccess.STATUS_PENDING)
        self.assertIsNotNone(pending.notified_at)
        from notification.models import Notification
        self.assertTrue(Notification.objects.filter(user=self.superuser, object_id=str(pending.pk)).exists())
        email.assert_called_once_with(pending.pk)

    def test_dispositiu_pendent_avisa_una_sola_vegada(self, email):
        self.login()
        with self.captureOnCommitCallbacks(execute=True):
            device_id = self.login().json()["device_id"]
        with self.captureOnCommitCallbacks(execute=True):
            response = self.login(device_id=device_id)
        self.assertEqual(response.status_code, 403)
        email.assert_called_once()

    def test_dispositiu_aprovat_pot_entrar(self, _email):
        self.login()
        device_id = self.login().json()["device_id"]
        pending = LoginAccess.objects.get(user=self.user, status=LoginAccess.STATUS_PENDING)
        login_access_service.decide(pending, LoginAccess.STATUS_TRUSTED, decided_by=self.superuser)
        self.assertEqual(self.login(device_id=device_id).status_code, 200)

    def test_bloquejar_un_dispositiu_tanca_les_sessions(self, _email):
        response = self.login().json()
        row = LoginAccess.objects.get(user=self.user)
        self.assertEqual(self.get(response["token"]).status_code, 200)
        login_access_service.decide(row, LoginAccess.STATUS_BLOCKED, decided_by=self.superuser)
        self.assertEqual(self.get(response["token"]).status_code, 401)
        blocked = self.login(device_id=response["device_id"])
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(blocked.json()["code"], login_access_service.CODE_BLOCKED)

    def test_canvi_d_adreca_a_mitja_sessio_crea_parella(self, _email):
        token = self.login().json()["token"]
        self.assertEqual(self.get(token, ip=ADDRESS_2).status_code, 200)
        session = AuthSessionToken.objects.get(key=token)
        self.assertEqual(session.login_access.ip, ADDRESS_2)
        self.assertEqual(session.login_access.status, LoginAccess.STATUS_TRUSTED)

    def test_usuari_restringit_nomes_des_dels_seus_rangs(self, _email):
        call_command("login_access", "add-network", "persona", "192.0.2.0/24", stdout=mock.MagicMock())
        response = self.login(ip=ADDRESS_2)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], login_access_service.CODE_NETWORK)
        token = self.login(ip=ADDRESS_1).json()["token"]
        self.assertEqual(self.get(token, ip=ADDRESS_1).status_code, 200)
        self.assertEqual(self.get(token, ip=ADDRESS_2).status_code, 401)

    def test_afegir_el_primer_rang_tanca_les_sessions(self, _email):
        token = self.login().json()["token"]
        call_command("login_access", "add-network", "persona", ADDRESS_1, stdout=mock.MagicMock())
        self.assertFalse(AuthSessionToken.objects.filter(key=token).exists())

    def test_compte_de_desenvolupament_sense_rangs_no_entra(self, _email):
        developer = User.objects.create_superuser("customers_dev", "dev@example.com", "pwd-dev")
        for username, password in (("customers", "pwd-su"), ("customers_dev", "pwd-dev")):
            response = self.login(username, password)
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json()["code"], login_access_service.CODE_NETWORK)
        self.assertFalse(LoginAccess.objects.filter(user=developer).exists())

    def test_compte_de_desenvolupament_sessio_sense_rang_es_tanca(self, _email):
        # Sessió oberta abans del control (sense fila): fora fins que tingui rangs
        session = AuthSessionToken.create_for(self.superuser)
        self.assertEqual(self.get(session.key).status_code, 401)
        self.assertEqual(self.get(self.superuser_token()).status_code, 200)

    @override_settings(AUTH_TOKEN_NON_EXPIRING_USERS=["integracio"])
    def test_integracio_adreca_nova_queda_pendent(self, _email):
        # Integració per nom d'usuari: els grups (gmao...) només poden anar a les seves rutes
        integration = User.objects.create_user("integracio", "i@example.com", "pwd-int")
        response = self.login("integracio", "pwd-int")
        self.assertEqual(response.status_code, 200)
        token = response.json()["token"]
        self.assertEqual(self.get(token).status_code, 200)
        self.assertEqual(self.get(token, ip=ADDRESS_2).status_code, 401)
        pending = LoginAccess.objects.get(user=integration, ip=ADDRESS_2)
        self.assertEqual(pending.status, LoginAccess.STATUS_PENDING)
        login_access_service.decide(pending, LoginAccess.STATUS_TRUSTED, decided_by=self.superuser)
        self.assertEqual(self.get(token, ip=ADDRESS_2).status_code, 200)

    def test_api_nomes_per_a_superusuaris(self, _email):
        self.login()
        self.login()
        pending = LoginAccess.objects.get(user=self.user, status=LoginAccess.STATUS_PENDING)
        url = f"/coredata/login-access/{pending.pk}/approve/"
        trusted_token = AuthSessionToken.objects.filter(user=self.user).first().key
        response = self.client.post(url, HTTP_AUTHORIZATION=f"Token {trusted_token}", REMOTE_ADDR=ADDRESS_1)
        self.assertEqual(response.status_code, 403)

        su_token = self.superuser_token()
        response = self.client.post(url, HTTP_AUTHORIZATION=f"Token {su_token}", REMOTE_ADDR=ADDRESS_1)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], LoginAccess.STATUS_TRUSTED)

    def test_api_no_pot_canviar_rangs(self, _email):
        call_command("login_access", "add-network", "persona", ADDRESS_1, stdout=mock.MagicMock())
        network = LoginAccess.objects.get(user=self.user, kind=LoginAccess.KIND_NETWORK)
        su_token = self.superuser_token()
        response = self.client.post(
            f"/coredata/login-access/{network.pk}/block/",
            HTTP_AUTHORIZATION=f"Token {su_token}", REMOTE_ADDR=ADDRESS_1,
        )
        self.assertEqual(response.status_code, 403)
        network.refresh_from_db()
        self.assertEqual(network.status, LoginAccess.STATUS_TRUSTED)

    def test_neteja_conserva_bloquejades_i_la_darrera(self, _email):
        old = timezone.now() - timedelta(days=200)
        latest = LoginAccess.objects.create(
            user=self.user, kind=LoginAccess.KIND_DEVICE, device_hash="a", ip=ADDRESS_1,
            status=LoginAccess.STATUS_TRUSTED, last_seen=old + timedelta(days=1),
        )
        stale = LoginAccess.objects.create(
            user=self.user, kind=LoginAccess.KIND_DEVICE, device_hash="b", ip=ADDRESS_1,
            status=LoginAccess.STATUS_TRUSTED, last_seen=old,
        )
        blocked = LoginAccess.objects.create(
            user=self.user, kind=LoginAccess.KIND_DEVICE, device_hash="c", ip=ADDRESS_1,
            status=LoginAccess.STATUS_BLOCKED, last_seen=old,
        )
        login_access_service.purge_stale()
        self.assertTrue(LoginAccess.objects.filter(pk=latest.pk).exists())
        self.assertFalse(LoginAccess.objects.filter(pk=stale.pk).exists())
        self.assertTrue(LoginAccess.objects.filter(pk=blocked.pk).exists())

    @override_settings(LOGIN_ACCESS_CONTROL=False)
    def test_desactivat_no_registra_res(self, _email):
        self.assertEqual(self.login().status_code, 200)
        self.assertEqual(self.login().status_code, 200)
        self.assertFalse(LoginAccess.objects.exists())

    @override_settings(ENV=" Local ")
    def test_entorn_local_no_comprova_res(self, _email):
        # Ni el compte de desenvolupament sense rangs queda aturat
        self.assertEqual(self.login("customers", "pwd-su", ip=ADDRESS_2).status_code, 200)
        self.assertEqual(self.login().status_code, 200)
        self.assertEqual(self.login().status_code, 200)
        self.assertFalse(LoginAccess.objects.exists())


@override_settings(
    LOGIN_ACCESS_CONTROL=True,
    LOGIN_ACCESS_APPROVAL=True,
    ENV="",
    AUTH_TOKEN_NON_EXPIRING_USERS=[],
    EXTRA_SUPERUSER_USERNAMES=(),
)
@mock.patch("coredata.tasks.send_login_access_pending_email.delay")
class LoginEventTests(TestCase):
    """Registre de logins, intents, logouts i finals de sessió (coredata.LoginEvent)."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("persona", "persona@example.com", "pwd")
        self.superuser = User.objects.create_superuser("customers", "su@example.com", "pwd-su")

    def login(self, username="persona", password="pwd", device_id=None, ip=ADDRESS_1):
        data = {"username": username, "password": password}
        if device_id:
            data["device_id"] = device_id
        return self.client.post(reverse("login"), data, REMOTE_ADDR=ip, HTTP_USER_AGENT="Navegador de prova")

    def get(self, key, ip=ADDRESS_1):
        return self.client.get(PROTECTED_URL, HTTP_AUTHORIZATION=f"Token {key}", REMOTE_ADDR=ip)

    def outcomes(self, **filters):
        return list(LoginEvent.objects.filter(**filters).order_by("id").values_list("event", "outcome"))

    def test_login_correcte(self, _email):
        response = self.login()
        event = LoginEvent.objects.get()
        self.assertEqual((event.event, event.outcome), (LoginEvent.EVENT_LOGIN, LoginEvent.OUTCOME_SUCCESS))
        self.assertEqual(event.user, self.user)
        self.assertEqual(event.ip, ADDRESS_1)
        self.assertEqual(event.user_agent, "Navegador de prova")
        self.assertEqual(event.channel, LoginEvent.CHANNEL_WEB)
        self.assertEqual(event.login_access, LoginAccess.objects.get(user=self.user))
        self.assertEqual(event.device_hash, login_access_service.hash_device_secret(response.json()["device_id"]))

    def test_contrasenya_incorrecta_es_lliga_a_l_usuari_i_no_desa_la_contrasenya(self, _email):
        self.assertEqual(self.login(password="secret-equivocat").status_code, 400)
        event = LoginEvent.objects.get()
        self.assertEqual(event.outcome, LoginEvent.OUTCOME_BAD_CREDENTIALS)
        self.assertEqual(event.user, self.user)
        self.assertEqual(event.username, "persona")
        for value in LoginEvent.objects.values_list(flat=False).first():
            self.assertNotIn("secret-equivocat", str(value))

    def test_usuari_inexistent(self, _email):
        self.login(username="ningu")
        event = LoginEvent.objects.get()
        self.assertEqual((event.outcome, event.username, event.user), (LoginEvent.OUTCOME_BAD_CREDENTIALS, "ningu", None))

    def test_dispositiu_pendent(self, _email):
        self.login()
        self.login()
        self.assertEqual(self.outcomes(user=self.user), [
            (LoginEvent.EVENT_LOGIN, LoginEvent.OUTCOME_SUCCESS),
            (LoginEvent.EVENT_LOGIN, LoginEvent.OUTCOME_PENDING),
        ])

    def test_logout(self, _email):
        token = self.login().json()["token"]
        response = self.client.post(reverse("logout"), HTTP_AUTHORIZATION=f"Token {token}", REMOTE_ADDR=ADDRESS_1)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.outcomes()[-1], (LoginEvent.EVENT_LOGOUT, LoginEvent.OUTCOME_SUCCESS))

    def test_sessio_caducada(self, _email):
        token = self.login().json()["token"]
        old = timezone.now() - timedelta(days=30)
        AuthSessionToken.objects.filter(key=token).update(created=old, last_used=old)
        self.assertEqual(self.get(token).status_code, 401)
        self.assertEqual(self.outcomes()[-1], (LoginEvent.EVENT_SESSION_END, LoginEvent.OUTCOME_EXPIRED))

    def test_bloquejar_registra_les_sessions_tancades(self, _email):
        self.login()
        row = LoginAccess.objects.get(user=self.user)
        login_access_service.decide(row, LoginAccess.STATUS_BLOCKED, decided_by=self.superuser)
        self.assertEqual(self.outcomes()[-1], (LoginEvent.EVENT_SESSION_END, LoginEvent.OUTCOME_REVOKED))

    @override_settings(AUTH_TOKEN_NON_EXPIRING_USERS=["integracio"])
    def test_peticio_rebutjada_un_cop_per_minut(self, _email):
        # Integració per nom d'usuari: els grups (gmao...) només poden anar a les seves rutes
        integration = User.objects.create_user("integracio", "i@example.com", "pwd-int")
        token = self.login("integracio", "pwd-int").json()["token"]
        for _ in range(3):
            self.assertEqual(self.get(token, ip=ADDRESS_2).status_code, 401)
        denied = LoginEvent.objects.filter(event=LoginEvent.EVENT_REQUEST)
        self.assertEqual(denied.count(), 1)
        self.assertEqual(denied.get().outcome, LoginEvent.OUTCOME_PENDING)
        self.assertEqual(denied.get().channel, LoginEvent.CHANNEL_INTEGRATION)

    def test_registre_actiu_tambe_a_l_entorn_local(self, _email):
        with override_settings(ENV="local"):
            self.login()
        self.assertEqual(self.outcomes(), [(LoginEvent.EVENT_LOGIN, LoginEvent.OUTCOME_SUCCESS)])

    def test_neteja_conserva_un_any(self, _email):
        old = LoginEvent.objects.create(event=LoginEvent.EVENT_LOGIN, outcome=LoginEvent.OUTCOME_SUCCESS)
        LoginEvent.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=400))
        recent = LoginEvent.objects.create(event=LoginEvent.EVENT_LOGIN, outcome=LoginEvent.OUTCOME_SUCCESS)
        LoginEvent.objects.filter(pk=recent.pk).update(created_at=timezone.now() - timedelta(days=300))
        self.assertEqual(login_event_service.purge_old(), 1)
        self.assertTrue(LoginEvent.objects.filter(pk=recent.pk).exists())

    def test_api_nomes_per_a_superusuaris(self, _email):
        token = self.login().json()["token"]
        self.assertEqual(
            self.client.get("/coredata/login-event/", HTTP_AUTHORIZATION=f"Token {token}", REMOTE_ADDR=ADDRESS_1).status_code,
            403,
        )
        call_command("login_access", "add-network", "customers", ADDRESS_1, stdout=mock.MagicMock())
        su_token = self.login("customers", "pwd-su").json()["token"]
        response = self.client.get(
            "/coredata/login-event/?outcome=success", HTTP_AUTHORIZATION=f"Token {su_token}", REMOTE_ADDR=ADDRESS_1,
        )
        self.assertEqual(response.status_code, 200)
        self.assertGreaterEqual(response.json()["count"], 2)


@override_settings(
    LOGIN_ACCESS_CONTROL=True,
    LOGIN_ACCESS_APPROVAL=False,
    ENV="",
    AUTH_TOKEN_NON_EXPIRING_USERS=[],
    EXTRA_SUPERUSER_USERNAMES=(),
)
@mock.patch("coredata.tasks.send_login_access_pending_email.delay")
class LoginAccessLearningModeTests(TestCase):
    """Aprovació desactivada: es registra tot com a de confiança, però els rangs i els bloquejos s'apliquen."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("persona", "persona@example.com", "pwd")
        self.superuser = User.objects.create_superuser("customers", "su@example.com", "pwd-su")

    def login(self, username="persona", password="pwd", device_id=None, ip=ADDRESS_1):
        data = {"username": username, "password": password}
        if device_id:
            data["device_id"] = device_id
        return self.client.post(reverse("login"), data, REMOTE_ADDR=ip)

    def get(self, key, ip=ADDRESS_1):
        return self.client.get(PROTECTED_URL, HTTP_AUTHORIZATION=f"Token {key}", REMOTE_ADDR=ip)

    def test_dispositiu_nou_entra_i_queda_de_confianca_sense_avis(self, email):
        self.assertEqual(self.login().status_code, 200)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.login().status_code, 200)
        self.assertEqual(LoginAccess.objects.filter(user=self.user, status=LoginAccess.STATUS_TRUSTED).count(), 2)
        email.assert_not_called()
        from notification.models import Notification
        self.assertFalse(Notification.objects.filter(entity="login-access").exists())

    def test_dispositiu_pendent_d_abans_passa_a_confianca(self, _email):
        self.login()
        with override_settings(LOGIN_ACCESS_APPROVAL=True):
            device_id = self.login().json()["device_id"]
        self.assertEqual(self.login(device_id=device_id).status_code, 200)
        self.assertFalse(LoginAccess.objects.filter(status=LoginAccess.STATUS_PENDING).exists())

    def test_bloqueig_manual_s_aplica(self, _email):
        response = self.login().json()
        row = LoginAccess.objects.get(user=self.user)
        login_access_service.decide(row, LoginAccess.STATUS_BLOCKED, decided_by=self.superuser)
        blocked = self.login(device_id=response["device_id"])
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(blocked.json()["code"], login_access_service.CODE_BLOCKED)

    @override_settings(AUTH_TOKEN_NON_EXPIRING_USERS=["integracio"])
    def test_integracio_adreca_nova_entra(self, _email):
        # Integració per nom d'usuari: els grups (gmao...) només poden anar a les seves rutes
        integration = User.objects.create_user("integracio", "i@example.com", "pwd-int")
        token = self.login("integracio", "pwd-int").json()["token"]
        self.assertEqual(self.get(token, ip=ADDRESS_2).status_code, 200)
        self.assertEqual(LoginAccess.objects.filter(user=integration, status=LoginAccess.STATUS_TRUSTED).count(), 2)

    def test_comptes_customers_continuen_limitats_als_rangs(self, _email):
        response = self.login("customers", "pwd-su")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], login_access_service.CODE_NETWORK)
        call_command("login_access", "add-network", "customers", ADDRESS_1, stdout=mock.MagicMock())
        self.assertEqual(self.login("customers", "pwd-su", ip=ADDRESS_2).status_code, 403)
        self.assertEqual(self.login("customers", "pwd-su", ip=ADDRESS_1).status_code, 200)

    def test_la_pantalla_sap_el_mode(self, _email):
        call_command("login_access", "add-network", "customers", ADDRESS_1, stdout=mock.MagicMock())
        token = self.login("customers", "pwd-su").json()["token"]
        response = self.client.get(
            "/coredata/login-access/mode/", HTTP_AUTHORIZATION=f"Token {token}", REMOTE_ADDR=ADDRESS_1,
        )
        self.assertEqual(response.json(), {"control_enabled": True, "approval_enabled": False})
