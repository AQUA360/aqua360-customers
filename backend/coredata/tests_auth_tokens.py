"""Tokens d'accés: caducitat, logout, revocació en canviar la contrasenya i integracions."""
import os
import shutil
import tempfile
from datetime import timedelta, timezone as dt_timezone

from unittest import mock

from django.core.cache import cache
from django.contrib.auth.models import AnonymousUser, Group, User
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token

from auth.serializers import UserSerializer
from customers.views import protected_media_view
from coredata.authentication import ExpiringTokenAuthentication, get_user_from_token_key
from coredata.models import AuthSessionToken, IntegrationAccessToken

PROTECTED_URL = "/auth/permission/my-permissions/"


@override_settings(AUTH_TOKEN_IDLE_HOURS=24, AUTH_TOKEN_MAX_AGE_DAYS=7, AUTH_TOKEN_NON_EXPIRING_USERS=[])
class AuthTokenTests(TestCase):
    def setUp(self):
        # El login té un límit d'intents per IP a la memòria cau: cada test comença de zero.
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("persona", "persona@example.com", "pwd-antiga")

    def login(self, username="persona", password="pwd-antiga"):
        response = self.client.post(reverse("login"), {"username": username, "password": password})
        self.assertEqual(response.status_code, 200)
        return response.json()["token"]

    def get(self, key, url=PROTECTED_URL):
        return self.client.get(url, HTTP_AUTHORIZATION=f"Token {key}")

    def _iso(self, moment):
        return moment.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_login_de_persona_torna_expires_at_inactivitat(self):
        response = self.client.post(reverse("login"), {"username": "persona", "password": "pwd-antiga"}).json()
        session = AuthSessionToken.objects.get(key=response["token"])
        # Acabat de crear: caduca abans per inactivitat (24 h) que per antiguitat (7 dies)
        self.assertEqual(response["expires_at"], self._iso(session.last_used + timedelta(hours=24)))
        self.assertEqual(response["expires_at"], self._iso(session.expires_at()))

    def test_expires_at_de_la_sessio_es_el_minim_entre_inactivitat_i_antiguitat(self):
        session = AuthSessionToken.create_for(self.user)
        now = timezone.now()
        AuthSessionToken.objects.filter(pk=session.pk).update(created=now - timedelta(days=6, hours=20), last_used=now)
        session.refresh_from_db()
        self.assertEqual(session.expires_at(), session.created + timedelta(days=7))
        self.assertFalse(session.is_expired(session.expires_at()))
        self.assertTrue(session.is_expired(session.expires_at() + timedelta(seconds=1)))

    def test_login_de_superusuari_torna_expires_at(self):
        User.objects.create_superuser("admin", "a@example.com", "pwd-admin")
        response = self.client.post(reverse("login"), {"username": "admin", "password": "pwd-admin"}).json()
        self.assertRegex(response["expires_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_login_crea_un_token_de_sessio_per_login(self):
        key1 = self.login()
        key2 = self.login()
        self.assertNotEqual(key1, key2)
        self.assertEqual(AuthSessionToken.objects.filter(user=self.user).count(), 2)
        self.assertFalse(Token.objects.filter(user=self.user).exists())
        self.assertEqual(self.get(key1).status_code, 200)
        self.assertEqual(self.get(key2).status_code, 200)

    def test_caduca_per_inactivitat(self):
        key = self.login()
        AuthSessionToken.objects.filter(key=key).update(last_used=timezone.now() - timedelta(hours=25))
        self.assertEqual(self.get(key).status_code, 401)
        self.assertFalse(AuthSessionToken.objects.filter(key=key).exists())

    def test_activitat_recent_allarga_la_sessio(self):
        key = self.login()
        AuthSessionToken.objects.filter(key=key).update(last_used=timezone.now() - timedelta(hours=23))
        self.assertEqual(self.get(key).status_code, 200)
        last_used = AuthSessionToken.objects.get(key=key).last_used
        self.assertGreater(last_used, timezone.now() - timedelta(minutes=1))

    def test_caduca_per_antiguitat_encara_que_hi_hagi_activitat(self):
        key = self.login()
        AuthSessionToken.objects.filter(key=key).update(
            created=timezone.now() - timedelta(days=8), last_used=timezone.now()
        )
        self.assertEqual(self.get(key).status_code, 401)

    def test_logout_nomes_tanca_la_sessio_actual(self):
        key1 = self.login()
        key2 = self.login()
        response = self.client.post(reverse("logout"), HTTP_AUTHORIZATION=f"Token {key1}")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.get(key1).status_code, 401)
        self.assertEqual(self.get(key2).status_code, 200)

    def test_logout_sense_token_retorna_401(self):
        self.assertEqual(self.client.post(reverse("logout")).status_code, 401)

    def test_canvi_de_contrasenya_revoca_totes_les_sessions(self):
        key1 = self.login()
        key2 = self.login()
        self.user.set_password("pwd-nova")
        self.user.save()
        self.assertEqual(self.get(key1).status_code, 401)
        self.assertEqual(self.get(key2).status_code, 401)

    def test_desar_sense_canviar_la_contrasenya_no_revoca(self):
        key = self.login()
        self.user.first_name = "Nom"
        self.user.save()
        self.assertEqual(self.get(key).status_code, 200)

    def test_canvi_de_contrasenya_des_del_serializer_d_usuaris(self):
        admin = User.objects.create_superuser("customers", "customers@example.com", "pwd-admin")
        admin_key = self.login("customers", "pwd-admin")
        key = self.login()
        request = RequestFactory().patch("/")
        request.user = admin
        serializer = UserSerializer(
            self.user, data={"new_pwd": "Pwd-nova-1234"}, partial=True, context={"request": request}
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()
        self.assertEqual(self.get(key).status_code, 401)
        self.assertEqual(self.get(admin_key).status_code, 200)

    def test_usuari_inactiu_es_rebutjat(self):
        key = self.login()
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertEqual(self.get(key).status_code, 401)

    def test_token_permanent_de_persona_ja_no_serveix(self):
        token = Token.objects.create(user=self.user)
        self.assertEqual(self.get(token.key).status_code, 401)

    def test_login_esborra_les_sessions_caducades(self):
        old_key = self.login()
        AuthSessionToken.objects.filter(key=old_key).update(last_used=timezone.now() - timedelta(days=2))
        self.login()
        self.assertFalse(AuthSessionToken.objects.filter(key=old_key).exists())


@override_settings(AUTH_TOKEN_NON_EXPIRING_USERS=["integracio"])
class IntegrationTokenTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_usuari_per_nom_conserva_el_token_permanent(self):
        user = User.objects.create_user("integracio", "i@example.com", "pwd")
        response = self.client.post(reverse("login"), {"username": "integracio", "password": "pwd"})
        key = response.json()["token"]
        self.assertEqual(key, Token.objects.get(user=user).key)
        self.assertFalse(AuthSessionToken.objects.filter(user=user).exists())
        self.assertEqual(
            self.client.get(PROTECTED_URL, HTTP_AUTHORIZATION=f"Token {key}").status_code, 200
        )

    def _login_json(self, username="integracio", password="pwd"):
        response = self.client.post(reverse("login"), {"username": username, "password": password})
        self.assertEqual(response.status_code, 200)
        return response.json()

    @staticmethod
    def _iso_utc(moment):
        return moment.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    @override_settings(AUTH_INTEGRATION_TOKEN_MAX_AGE_DAYS=15)
    def test_login_integracio_torna_expires_at_creacio_mes_15_dies(self):
        user = User.objects.create_user("integracio", "i@example.com", "pwd")
        data = self._login_json()
        token = Token.objects.get(user=user)
        self.assertEqual(data["expires_at"], self._iso_utc(token.created + timedelta(days=15)))
        self.assertRegex(data["expires_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_segon_login_torna_mateixa_clau_i_mateixa_expires_at(self):
        User.objects.create_user("integracio", "i@example.com", "pwd")
        first = self._login_json()
        second = self._login_json()
        self.assertEqual(first["token"], second["token"])
        self.assertEqual(first["expires_at"], second["expires_at"])

    @override_settings(AUTH_INTEGRATION_TOKEN_MAX_AGE_DAYS=15)
    def test_token_caducat_es_renova_i_expires_at_es_nova(self):
        user = User.objects.create_user("integracio", "i@example.com", "pwd")
        old = self._login_json()
        Token.objects.filter(user=user).update(created=timezone.now() - timedelta(days=16))
        new = self._login_json()
        self.assertNotEqual(old["token"], new["token"])
        token = Token.objects.get(user=user)
        self.assertEqual(new["token"], token.key)
        self.assertEqual(new["expires_at"], self._iso_utc(token.created + timedelta(days=15)))
        self.assertGreaterEqual(new["expires_at"], old["expires_at"])

    def test_usuari_per_grup_conserva_el_token_permanent(self):
        user = User.objects.create_user("ovuser", "ov@example.com", "pwd")
        user.groups.add(Group.objects.create(name="ov"))
        token = Token.objects.create(user=user)
        self.assertEqual(get_user_from_token_key(token.key), user)

    def test_canvi_de_contrasenya_tambe_revoca_el_token_d_integracio(self):
        user = User.objects.create_user("integracio", "i@example.com", "pwd")
        token = Token.objects.create(user=user)
        user.set_password("pwd-nova")
        user.save()
        self.assertFalse(Token.objects.filter(pk=token.pk).exists())


@override_settings(
    AUTH_TOKEN_NON_EXPIRING_USERS=[],
    AUTH_INTEGRATION_TOKEN_MAX_AGE_DAYS=15,
    AUTH_INTEGRATION_TOKEN_GRACE_MINUTES=30,
)
class OvRotatingTokenTests(TestCase):
    """Usuaris del grup `ov`: clau nova a cada login i l'anterior en temps de gràcia."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("ovuser", "ov@example.com", "pwd")
        self.user.groups.add(Group.objects.get_or_create(name="ov")[0])

    def login(self, username="ovuser", password="pwd"):
        response = self.client.post(reverse("login"), {"username": username, "password": password})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def status(self, key):
        # Endpoint de l'OV (els usuaris `ov` només hi tenen accés); el resultat només importa si és 401 o no
        status = self.client.get("/ov/invoices/", HTTP_AUTHORIZATION=f"Token {key}").status_code
        return 401 if status == 401 else 200

    def test_cada_login_dona_una_clau_nova_i_la_vella_val_dins_la_gracia(self):
        first = self.login()
        second = self.login()
        self.assertNotEqual(first["token"], second["token"])
        self.assertEqual(self.status(first["token"]), 200)
        self.assertEqual(self.status(second["token"]), 200)
        self.assertFalse(Token.objects.filter(user=self.user).exists())

    def test_clau_vella_dona_401_passada_la_gracia(self):
        first = self.login()["token"]
        second = self.login()["token"]
        IntegrationAccessToken.objects.filter(key=first).update(
            superseded_at=timezone.now() - timedelta(minutes=31)
        )
        self.assertEqual(self.status(first), 401)
        self.assertEqual(self.status(second), 200)

    def test_expires_at_es_el_de_la_clau_nova(self):
        data = self.login()
        access = IntegrationAccessToken.objects.get(key=data["token"])
        expected = (access.created + timedelta(days=15)).astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(data["expires_at"], expected)

    def test_clau_caducada_als_15_dies_dona_401(self):
        key = self.login()["token"]
        IntegrationAccessToken.objects.filter(key=key).update(created=timezone.now() - timedelta(days=16))
        self.assertEqual(self.status(key), 401)

    def test_login_esborra_les_claus_mortes(self):
        first = self.login()["token"]
        self.login()
        IntegrationAccessToken.objects.filter(key=first).update(
            superseded_at=timezone.now() - timedelta(hours=2)
        )
        self.login()
        self.assertFalse(IntegrationAccessToken.objects.filter(key=first).exists())

    def test_canvi_de_contrasenya_revoca_totes_les_claus(self):
        first = self.login()["token"]
        second = self.login()["token"]
        self.user.set_password("pwd-nova")
        self.user.save()
        self.assertFalse(IntegrationAccessToken.objects.filter(user=self.user).exists())
        self.assertEqual(self.status(first), 401)
        self.assertEqual(self.status(second), 401)

    def test_token_de_drf_antic_passa_a_la_gracia_en_el_primer_login(self):
        legacy = Token.objects.create(user=self.user)
        data = self.login()
        self.assertNotEqual(data["token"], legacy.key)
        self.assertFalse(Token.objects.filter(user=self.user).exists())
        migrated = IntegrationAccessToken.objects.get(key=legacy.key)
        self.assertIsNotNone(migrated.superseded_at)
        self.assertEqual(migrated.created, legacy.created)
        self.assertEqual(self.status(legacy.key), 200)

    def test_token_de_drf_antic_encara_serveix_abans_del_primer_login(self):
        legacy = Token.objects.create(user=self.user)
        self.assertEqual(self.status(legacy.key), 200)

    def test_carrera_primer_login_entre_les_dues_lectures_no_dona_401(self):
        # Simula que el primer login mou la clau del Token de DRF a la taula nova entre les dues lectures
        legacy = Token.objects.create(user=self.user)
        key = legacy.key
        manager = IntegrationAccessToken.objects
        real_select_related = manager.select_related
        calls = {"n": 0}

        def first_read_misses(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                # El Token ja s'ha mogut (login en curs) però aquesta primera lectura encara no el veu
                IntegrationAccessToken.objects.create(
                    user=self.user, key=key, created=legacy.created, superseded_at=timezone.now()
                )
                legacy.delete()
                return IntegrationAccessToken.objects.none()
            return real_select_related(*args, **kwargs)

        with mock.patch.object(manager, "select_related", side_effect=first_read_misses):
            user, auth = ExpiringTokenAuthentication().authenticate_credentials(key)
        self.assertEqual(user, self.user)
        self.assertEqual(auth.key, key)

    def test_ov_mana_si_l_usuari_es_tambe_d_un_altre_grup(self):
        self.user.groups.add(Group.objects.get_or_create(name="gmao")[0])
        self.assertNotEqual(self.login()["token"], self.login()["token"])

    def test_usuaris_gmao_i_giswater_conserven_la_mateixa_clau(self):
        for name in ("gmao", "giswater"):
            user = User.objects.create_user(f"{name}_user", f"{name}@example.com", "pwd")
            user.groups.add(Group.objects.get_or_create(name=name)[0])
            first = self.login(f"{name}_user")
            second = self.login(f"{name}_user")
            self.assertEqual(first["token"], second["token"])
            self.assertEqual(first["expires_at"], second["expires_at"])
            self.assertFalse(IntegrationAccessToken.objects.filter(user=user).exists())

    def test_persona_porta_expires_at(self):
        User.objects.create_user("persona", "p@example.com", "pwd")
        data = self.login("persona")
        self.assertEqual(set(data), {"username", "token", "expires_at"})
        self.assertRegex(data["expires_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_fitxer_protegit_amb_clau_d_ov(self):
        media_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_root)
        with open(os.path.join(media_root, "doc.pdf"), "wb") as fh:
            fh.write(b"%PDF-1.4")
        key = self.login()["token"]
        request = RequestFactory().get("/media/doc.pdf", HTTP_AUTHORIZATION=f"Token {key}")
        request.user = AnonymousUser()
        with override_settings(MEDIA_ROOT=media_root):
            response = protected_media_view(request, "doc.pdf")
        if hasattr(response, "file_to_stream"):
            response.file_to_stream.close()
        self.assertEqual(response.status_code, 200)


class ProtectedMediaTokenTests(TestCase):
    def setUp(self):
        self.media_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media_root)
        with open(os.path.join(self.media_root, "doc.pdf"), "wb") as fh:
            fh.write(b"%PDF-1.4")
        self.user = User.objects.create_user("persona", "persona@example.com", "pwd")

    def get_media(self, key):
        # Es crida la vista directament: el FileResponse del client de proves
        # tanca la connexió a la BD en acabar.
        request = RequestFactory().get("/media/doc.pdf", HTTP_AUTHORIZATION=f"Token {key}")
        request.user = AnonymousUser()
        with override_settings(MEDIA_ROOT=self.media_root):
            response = protected_media_view(request, "doc.pdf")
        if hasattr(response, "file_to_stream"):
            response.file_to_stream.close()
        return response.status_code

    def test_fitxer_protegit_amb_token_valid_i_caducat(self):
        session = AuthSessionToken.create_for(self.user)
        self.assertEqual(self.get_media(session.key), 200)
        AuthSessionToken.objects.filter(pk=session.pk).update(last_used=timezone.now() - timedelta(days=2))
        self.assertEqual(self.get_media(session.key), 403)

    def test_fitxer_protegit_amb_token_permanent_de_persona(self):
        token = Token.objects.create(user=self.user)
        self.assertEqual(self.get_media(token.key), 403)
