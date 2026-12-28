"""Autenticació per token amb caducitat.

- Persones: un token de sessió (`AuthSessionToken`) per login, que caduca per
  inactivitat o per antiguitat i es pot revocar amb el logout.
- Integracions (GMAO, Giswater, Smartmetering...): fan servir el token de
  DRF, que caduca als AUTH_INTEGRATION_TOKEN_MAX_AGE_DAYS dies; en tornar a fer
  login se'n genera un de nou. Un token de DRF d'un usuari que no és
  d'integració ja no serveix.
- Integració OV (grup `ov`): `IntegrationAccessToken`, una clau nova a cada
  login; l'anterior continua valent AUTH_INTEGRATION_TOKEN_GRACE_MINUTES minuts.

La capçalera continua sent `Authorization: Token <clau>`.
"""
from datetime import timedelta

from django.contrib.auth.models import User
from django.db import transaction

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework import exceptions
from rest_framework.authentication import TokenAuthentication
from rest_framework.authtoken.models import Token

from coredata.models import AuthSessionToken, IntegrationAccessToken, LoginEvent
from coredata.utils import login_access_service, login_event_service

# Com a molt, una escriptura de la darrera activitat per token cada 5 minuts.
LAST_USED_REFRESH = timedelta(minutes=5)


def is_integration_user(user):
    """Usuari d'integració amb token permanent (per nom d'usuari o per grup)."""
    if user.username in settings.AUTH_TOKEN_NON_EXPIRING_USERS:
        return True
    return user.groups.filter(name__in=settings.AUTH_TOKEN_NON_EXPIRING_GROUPS).exists()


# Grup els usuaris del qual roten la clau a cada login (taula IntegrationAccessToken).
ROTATING_TOKEN_GROUP = "ov"


def is_rotating_token_user(user):
    """Usuari d'integració que rota la clau a cada login: pertany al grup `ov`.

    Si també és d'un altre grup d'integració, `ov` mana (rota igualment). Un usuari d'integració
    només per nom (AUTH_TOKEN_NON_EXPIRING_USERS) o d'un altre grup conserva el token de DRF."""
    return user.groups.filter(name=ROTATING_TOKEN_GROUP).exists()


def integration_token_expires_at(token):
    """Moment en què caduca el token de DRF d'una integració: creació + AUTH_INTEGRATION_TOKEN_MAX_AGE_DAYS dies."""
    return token.created + timedelta(days=settings.AUTH_INTEGRATION_TOKEN_MAX_AGE_DAYS)


def integration_token_is_expired(token, now=None):
    """El token de DRF d'una integració caduca AUTH_INTEGRATION_TOKEN_MAX_AGE_DAYS dies després de crear-lo."""
    now = now or timezone.now()
    return token.created < now - timedelta(days=settings.AUTH_INTEGRATION_TOKEN_MAX_AGE_DAYS)


def _rotate_access_token(user):
    """Crea una clau nova per a l'usuari `ov` i deixa les anteriors en temps de gràcia (sense tallar-les)."""
    with transaction.atomic():
        # Bloqueja l'usuari perquè dos logins simultanis no deixin dues claus sense substituir
        User.objects.select_for_update().get(pk=user.pk)
        now = timezone.now()
        _purge_dead_access_tokens(user, now)
        IntegrationAccessToken.objects.filter(user=user, superseded_at__isnull=True).update(superseded_at=now)
        # Token de DRF antic: passa a la taula nova com a clau substituïda, perquè l'actual no quedi tallada
        legacy = Token.objects.filter(user=user).first()
        if legacy is not None:
            if not integration_token_is_expired(legacy, now):
                IntegrationAccessToken.objects.create(
                    user=user, key=legacy.key, created=legacy.created, superseded_at=now
                )
            legacy.delete()
        return IntegrationAccessToken.objects.create(user=user, key=Token.generate_key(), created=now)


def _purge_dead_access_tokens(user, now):
    """Esborra les claus de l'usuari que ja no valen (caducades o amb la gràcia acabada)."""
    for access_token in IntegrationAccessToken.objects.filter(user=user):
        if not access_token.is_valid(now):
            access_token.delete()


def issue_token(user, login_access=None):
    """Token per a un login: (clau, caducitat). Integracions: token de DRF (renovat si ha caducat) i data fixa
    de caducitat. Persones: token de sessió i caducitat si no s'usa (inactivitat o antiguitat, la més propera).
    La caducitat només seria None per a un token que no caduqui mai, cosa que avui no passa: els usuaris
    «sense caducitat» (per nom o grup) són d'integració i tenen la caducitat fixa.

    `login_access`: parella dispositiu-adreça del login (control d'accés), que queda lligada a la sessió."""
    if is_rotating_token_user(user):
        token = _rotate_access_token(user)
        return token.key, integration_token_expires_at(token)
    if is_integration_user(user):
        token = Token.objects.filter(user=user).first()
        if token is not None and integration_token_is_expired(token):
            token.delete()
        token, _created = Token.objects.get_or_create(user=user)
        return token.key, integration_token_expires_at(token)
    # Les sessions caducades de l'usuari s'esborren, i queden al registre com a finals de sessió
    expired = AuthSessionToken.expired(user).select_related("user", "login_access")
    login_event_service.record_sessions_closed(expired, LoginEvent.OUTCOME_EXPIRED)
    expired.delete()
    session = AuthSessionToken.create_for(user, login_access=login_access)
    return session.key, session.expires_at()


def issue_token_key(user):
    """Clau de token per a un login: de DRF (renovat si ha caducat) per a integracions, de sessió per a persones."""
    return issue_token(user)[0]


def revoke_user_tokens(user, except_key=None):
    """Esborra tots els tokens de l'usuari (sessions i token de DRF), excepte el de clau `except_key`."""
    sessions = AuthSessionToken.objects.filter(user=user)
    tokens = Token.objects.filter(user=user)
    access_tokens = IntegrationAccessToken.objects.filter(user=user)
    if except_key:
        sessions = sessions.exclude(key=except_key)
        tokens = tokens.exclude(key=except_key)
        access_tokens = access_tokens.exclude(key=except_key)
    login_event_service.record_sessions_closed(
        sessions.select_related("user", "login_access"), LoginEvent.OUTCOME_REVOKED
    )
    sessions.delete()
    tokens.delete()
    access_tokens.delete()


def _login_access_failed(denied):
    """Resposta 401 d'una petició rebutjada pel control de dispositius i adreces."""
    messages = {
        login_access_service.CODE_PENDING: _("This device or IP address is pending approval by an administrator."),
        login_access_service.CODE_BLOCKED: _("This device or IP address has been blocked."),
        login_access_service.CODE_NETWORK: _("Access is not allowed from this network."),
    }
    return exceptions.AuthenticationFailed(messages.get(denied.code, _("Invalid token.")), code=denied.code)


def _record_request_denied(denied, request, user, login_access=None):
    """Petició rebutjada pel control d'accés: al registre, com a molt un cop per minut."""
    login_event_service.record(
        LoginEvent.EVENT_REQUEST, login_event_service.outcome_for_denied(denied.code),
        request=request, user=user, login_access=login_access, collapse=True,
    )


class ExpiringTokenAuthentication(TokenAuthentication):
    # Petició en curs, per al control d'accés per adreça. La instància no s'ha de compartir entre
    # peticions (DRF en crea una per petició; el middleware i les vistes fora de DRF també).
    _request = None

    def __init__(self, request=None):
        super().__init__()
        self._request = request

    def authenticate(self, request):
        self._request = request
        return super().authenticate(request)

    def authenticate_credentials(self, key):
        session = AuthSessionToken.objects.select_related("user", "login_access").filter(key=key).first()
        if session is not None:
            return self._authenticate_session(session)

        access_token = IntegrationAccessToken.objects.select_related("user").filter(key=key).first()
        if access_token is not None:
            return self._authenticate_access_token(access_token)

        token = Token.objects.select_related("user").filter(key=key).first()
        if token is None:
            # Carrera: un primer login d'un usuari `ov` pot haver mogut el Token de DRF a la taula nova
            # entre les dues lectures; es torna a consultar una vegada abans de fallar.
            access_token = IntegrationAccessToken.objects.select_related("user").filter(key=key).first()
            if access_token is not None:
                return self._authenticate_access_token(access_token)
        if token is None or not is_integration_user(token.user):
            raise exceptions.AuthenticationFailed(_("Invalid token."))
        if integration_token_is_expired(token):
            raise exceptions.AuthenticationFailed(_("Invalid token."))
        if not token.user.is_active:
            raise exceptions.AuthenticationFailed(_("User inactive or deleted."))
        self._check_integration_access(token.user)
        return (token.user, token)

    def _check_integration_access(self, user):
        try:
            login_access_service.check_integration_request(user, self._request)
        except login_access_service.LoginAccessDenied as denied:
            _record_request_denied(denied, self._request, user)
            raise _login_access_failed(denied)

    def _authenticate_access_token(self, access_token):
        # Només serveix mentre l'usuari continua sent d'integració del grup `ov`
        if not access_token.is_valid() or not is_rotating_token_user(access_token.user):
            raise exceptions.AuthenticationFailed(_("Invalid token."))
        if not access_token.user.is_active:
            raise exceptions.AuthenticationFailed(_("User inactive or deleted."))
        self._check_integration_access(access_token.user)
        return (access_token.user, access_token)

    def _authenticate_session(self, session):
        now = timezone.now()
        if session.is_expired(now):
            login_event_service.record(
                LoginEvent.EVENT_SESSION_END, LoginEvent.OUTCOME_EXPIRED, request=self._request,
                user=session.user, login_access=session.login_access,
            )
            session.delete()
            raise exceptions.AuthenticationFailed(_("Invalid token."))
        if not session.user.is_active:
            raise exceptions.AuthenticationFailed(_("User inactive or deleted."))
        try:
            login_access_service.check_session_request(session, self._request)
        except login_access_service.LoginAccessDenied as denied:
            _record_request_denied(denied, self._request, session.user, session.login_access)
            raise _login_access_failed(denied)
        if now - session.last_used > LAST_USED_REFRESH:
            AuthSessionToken.objects.filter(pk=session.pk).update(last_used=now)
            session.last_used = now
        return (session.user, session)


def get_user_from_token_key(key, request=None):
    """Usuari d'una clau de token vàlida, o None (per a vistes fora de DRF).

    Amb `request`, també s'hi aplica el control d'accés per adreça."""
    if not key:
        return None
    try:
        user, _token = ExpiringTokenAuthentication(request).authenticate_credentials(key)
    except exceptions.AuthenticationFailed:
        return None
    return user
