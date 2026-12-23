"""Registre de logins, intents, logouts i finals de sessió (model coredata.LoginEvent).

- `login`: cada intent de login, amb el resultat (bon login, credencials incorrectes, usuari
  bloquejat per intents, límit per IP, dispositiu pendent o bloquejat, fora dels rangs...).
- `request`: petició amb una sessió o un token vàlids rebutjada pel control d'accés.
- `logout`: logout explícit.
- `session_end`: sessió caducada o tancada (bloqueig del dispositiu, canvi de contrasenya...).

Els rebutjos que es poden repetir molt (límit per IP, peticions rebutjades) es registren com a
molt un cop per minut per adreça i usuari, perquè un atac o una integració mal configurada no
omplin la taula. Registrar mai no ha de fer fallar la petició: els errors només van al log.
Mai es desa cap contrasenya.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from coredata.models import LoginEvent

logger = logging.getLogger(__name__)

# Un sol registre per (tipus, resultat, adreça, usuari) i finestra
REPEAT_WINDOW_SECONDS = 60
USERNAME_MAX_LENGTH = 150


def _user_agent(request):
    if request is None:
        return ""
    meta = getattr(request, "META", None) or {}
    return (meta.get("HTTP_USER_AGENT") or "")[:512]


def _ip(request):
    if request is None:
        return ""
    from coredata.utils.login_access_service import client_ip
    try:
        return client_ip(request)[:64]
    except Exception:
        return ""


def _first_time_in_window(event, outcome, ip, username):
    key = f"login-event:{event}:{outcome}:{ip}:{username}"
    try:
        return cache.add(key, 1, REPEAT_WINDOW_SECONDS)
    except Exception:
        return True


def record(event, outcome, request=None, user=None, username=None, channel=None,
           login_access=None, device_hash="", collapse=False):
    """Afegeix una fila al registre. `collapse`: només una per minut si es repeteix."""
    try:
        if username is None:
            username = getattr(user, "username", "") or ""
        username = str(username or "").strip()[:USERNAME_MAX_LENGTH]
        ip = _ip(request)
        if collapse and not _first_time_in_window(event, outcome, ip, username):
            return None
        if user is None and username and event == LoginEvent.EVENT_LOGIN:
            # Intent fallit d'un usuari que existeix: se'n guarda la relació per poder filtrar
            from django.contrib.auth.models import User
            user = User.objects.filter(username=username).first()
        if channel is None:
            channel = channel_for(user)
        if not device_hash and login_access is not None:
            device_hash = login_access.device_hash or ""
        # Savepoint propi: si l'escriptura falla, la transacció de la petició no queda trencada
        with transaction.atomic():
            return LoginEvent.objects.create(
                event=event,
                outcome=outcome,
                channel=channel,
                user=user if getattr(user, "pk", None) else None,
                username=username,
                ip=ip,
                user_agent=_user_agent(request),
                device_hash=device_hash or "",
                login_access=login_access,
            )
    except Exception:
        logger.exception("No s'ha pogut registrar l'esdeveniment de login %s/%s", event, outcome)
        return None


def channel_for(user, default=LoginEvent.CHANNEL_WEB):
    if user is None:
        return default
    from coredata.authentication import is_integration_user
    try:
        return LoginEvent.CHANNEL_INTEGRATION if is_integration_user(user) else LoginEvent.CHANNEL_WEB
    except Exception:
        return default


def outcome_for_denied(code):
    """Resultat del registre per a un codi de LoginAccessDenied."""
    from coredata.utils import login_access_service as access
    return {
        access.CODE_PENDING: LoginEvent.OUTCOME_PENDING,
        access.CODE_BLOCKED: LoginEvent.OUTCOME_BLOCKED,
        access.CODE_NETWORK: LoginEvent.OUTCOME_NETWORK_DENIED,
    }.get(code, LoginEvent.OUTCOME_BLOCKED)


def record_sessions_closed(sessions, outcome, request=None):
    """Una fila `session_end` per sessió tancada (abans d'esborrar-les)."""
    for session in sessions:
        record(
            LoginEvent.EVENT_SESSION_END, outcome, request=request, user=session.user,
            login_access=session.login_access,
        )


# --- Admin de Django ---------------------------------------------------------------------------

def _is_admin_request(request):
    match = getattr(request, "resolver_match", None)
    return getattr(match, "namespace", "") == "admin"


def on_admin_login(sender, request, user, **kwargs):
    if _is_admin_request(request):
        record(LoginEvent.EVENT_LOGIN, LoginEvent.OUTCOME_SUCCESS, request=request, user=user,
               channel=LoginEvent.CHANNEL_ADMIN)


def on_admin_login_failed(sender, credentials, request=None, **kwargs):
    # El senyal també salta amb el login de l'API: aquell ja es registra a la vista
    if request is not None and _is_admin_request(request):
        record(LoginEvent.EVENT_LOGIN, LoginEvent.OUTCOME_BAD_CREDENTIALS, request=request,
               username=(credentials or {}).get("username") or "", channel=LoginEvent.CHANNEL_ADMIN)


def on_admin_logout(sender, request, user, **kwargs):
    if user is not None and _is_admin_request(request):
        record(LoginEvent.EVENT_LOGOUT, LoginEvent.OUTCOME_SUCCESS, request=request, user=user,
               channel=LoginEvent.CHANNEL_ADMIN)


def purge_old(now=None):
    """Esborra les files de més de LOGIN_EVENT_RETENTION_DAYS dies."""
    now = now or timezone.now()
    limit = now - timedelta(days=settings.LOGIN_EVENT_RETENTION_DAYS)
    deleted, _detail = LoginEvent.objects.filter(created_at__lt=limit).delete()
    return deleted
