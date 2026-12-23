"""Control d'accés per dispositiu i adreça IP (model coredata.LoginAccess).

- Persones: el dispositiu s'identifica amb un secret aleatori que genera el servidor, que el
  frontend desa i envia a cada login (`device_id`). Només se'n guarda el resum. El primer login
  d'un usuari passa sempre i en registra el dispositiu; després, un dispositiu desconegut queda
  pendent i el login es rebutja fins que un superusuari l'aprova. Un dispositiu de confiança que
  entra des d'una adreça nova crea una parella nova, ja de confiança.
- Usuaris d'integració (servidors): s'identifiquen per l'adreça. La primera queda de confiança;
  una de nova queda pendent i es rebutja fins que s'aprova.
- Usuaris amb files `network` (p. ex. el compte tècnic): només des d'aquests rangs, sense
  aprovació. Les files `network` no es poden crear ni canviar des de l'API.
- Comptes de desenvolupament (nom que comença per `customers`): sense cap fila `network` no
  poden entrar enlloc; els rangs s'afegeixen amb `manage.py login_access add-network`.

Es comprova en fer login i a cada petició autenticada. Es desactiva amb LOGIN_ACCESS_CONTROL, i
no s'aplica mai a l'entorn de desenvolupament local (ENV=local).

Mode d'aprenentatge (LOGIN_ACCESS_APPROVAL=False, per defecte): els dispositius i les adreces
noves es registren directament com a de confiança, sense aprovació ni avisos; els bloquejos fets
a mà i els rangs dels comptes `customers*` sí que s'apliquen. En activar l'aprovació, els
dispositius de sempre ja hi són com a de confiança.
"""
import hashlib
import ipaddress
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.throttling import BaseThrottle

from coredata.models import AuthSessionToken, LoginAccess

logger = logging.getLogger(__name__)

# Com a molt, una escriptura de `last_seen` per fila cada 5 minuts
LAST_SEEN_REFRESH = timedelta(minutes=5)
# Longitud mínima d'un secret de dispositiu enviat pel client per reaprofitar-lo
MIN_DEVICE_SECRET_LENGTH = 32
MAX_DEVICE_SECRET_LENGTH = 128

CODE_PENDING = "login_pending_approval"
CODE_BLOCKED = "login_blocked"
CODE_NETWORK = "login_network_denied"


class LoginAccessDenied(Exception):
    """Accés rebutjat pel control de dispositius i adreces.

    `device_secret`: el secret del dispositiu, perquè el frontend el desi i el torni a enviar
    quan el dispositiu pendent s'hagi aprovat."""

    def __init__(self, code, device_secret=None):
        super().__init__(code)
        self.code = code
        self.device_secret = device_secret


LOCAL_ENV = "local"


def is_local_env():
    """Màquina de desenvolupament (`ENV=local` al .env): no s'hi comprova res."""
    return (getattr(settings, "ENV", "") or "").strip().lower() == LOCAL_ENV


def is_enabled():
    return bool(getattr(settings, "LOGIN_ACCESS_CONTROL", False)) and not is_local_env()


def approval_enabled():
    """Els dispositius i adreces noves queden pendents d'aprovació (si no, mode d'aprenentatge)."""
    return bool(getattr(settings, "LOGIN_ACCESS_APPROVAL", False))


def _learn(rows):
    """Mode d'aprenentatge: les files pendents (d'abans, amb l'aprovació activa) passen a de confiança."""
    rows.filter(status=LoginAccess.STATUS_PENDING).update(status=LoginAccess.STATUS_TRUSTED)


def client_ip(request):
    """Adreça del client amb el mateix criteri que el límit d'intents (NUM_PROXIES de DRF)."""
    return (BaseThrottle().get_ident(request) or "").strip()


def hash_device_secret(secret):
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _user_agent(request):
    if request is None:
        return ""
    return (request.META.get("HTTP_USER_AGENT") or "")[:512]


def _valid_device_secret(secret):
    return (
        isinstance(secret, str)
        and MIN_DEVICE_SECRET_LENGTH <= len(secret) <= MAX_DEVICE_SECRET_LENGTH
    )


def parse_network(value):
    """Rang CIDR normalitzat (una adreça sola també val). ValueError si no és vàlid."""
    return str(ipaddress.ip_network(value.strip(), strict=False))


def ip_in_networks(ip, networks):
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for network in networks:
        try:
            if address in ipaddress.ip_network(network, strict=False):
                return True
        except ValueError:
            continue
    return False


def _trusted_networks(user):
    return list(
        LoginAccess.objects.filter(
            user=user, kind=LoginAccess.KIND_NETWORK, status=LoginAccess.STATUS_TRUSTED
        ).values_list("ip", flat=True)
    )


def _trusted_networks_exist(user):
    return LoginAccess.objects.filter(
        user=user, kind=LoginAccess.KIND_NETWORK, status=LoginAccess.STATUS_TRUSTED
    ).exists()


def range_controlled(user):
    """Usuari controlat només pels rangs (té files `network` o és `customers*`): les seves parelles de
    dispositiu o adreça no es poden aprovar ni bloquejar, perquè els rangs ja passen per davant."""
    return requires_network(user) or _trusted_networks_exist(user)


def requires_network(user):
    """Comptes de desenvolupament (`customers*`): només entren des dels seus rangs."""
    from auth.roles import CANONICAL_SUPERUSER_USERNAME
    return (getattr(user, "username", None) or "").startswith(CANONICAL_SUPERUSER_USERNAME)


def _deny_without_networks(user):
    logger.warning("Accés rebutjat: el compte de desenvolupament %s no té rangs permesos", user.pk)
    raise LoginAccessDenied(CODE_NETWORK)


def _touch(row, request=None):
    """Actualitza `last_seen` (i l'agent d'usuari) com a molt cada LAST_SEEN_REFRESH."""
    now = timezone.now()
    if now - row.last_seen <= LAST_SEEN_REFRESH:
        return
    fields = {"last_seen": now}
    user_agent = _user_agent(request)
    if user_agent and user_agent != row.user_agent:
        fields["user_agent"] = user_agent
    LoginAccess.objects.filter(pk=row.pk).update(**fields)
    for name, value in fields.items():
        setattr(row, name, value)


def _get_or_create(user, kind, device_hash, ip, status, request):
    """Fila única (usuari, tipus, dispositiu, adreça); si dues peticions la creen alhora, es llegeix."""
    lookup = {"user": user, "kind": kind, "device_hash": device_hash, "ip": ip}
    row = LoginAccess.objects.filter(**lookup).first()
    if row is not None:
        return row, False
    try:
        with transaction.atomic():
            return LoginAccess.objects.create(status=status, user_agent=_user_agent(request), **lookup), True
    except IntegrityError:
        return LoginAccess.objects.get(**lookup), False


def _get_or_create_new(user, kind, device_hash, ip, request):
    """Fila d'un dispositiu o una adreça que pot ser nova: de confiança si és el primer accés de
    l'usuari d'aquest tipus (o en mode d'aprenentatge), si no pendent.

    Amb l'aprovació activa, el «primer accés» es decideix amb l'usuari bloquejat, perquè dues
    admissions alhora no puguin entrar totes dues com a primer accés."""
    if not approval_enabled():
        return _get_or_create(user, kind, device_hash, ip, LoginAccess.STATUS_TRUSTED, request)[0]
    row = LoginAccess.objects.filter(user=user, kind=kind, device_hash=device_hash, ip=ip).first()
    if row is not None:
        return row
    with transaction.atomic():
        User.objects.select_for_update().get(pk=user.pk)
        first = not LoginAccess.objects.filter(user=user, kind=kind).exists()
        status = LoginAccess.STATUS_TRUSTED if first else LoginAccess.STATUS_PENDING
        return _get_or_create(user, kind, device_hash, ip, status, request)[0]


def _device_blocked(user, device_hash):
    return LoginAccess.objects.filter(
        user=user, kind=LoginAccess.KIND_DEVICE, device_hash=device_hash, status=LoginAccess.STATUS_BLOCKED,
    ).exists()


def _trust_pair(user, device_hash, ip, request):
    """Parella de confiança per a un dispositiu de confiança des d'una adreça.

    Si mentrestant s'ha bloquejat el dispositiu (decisió concurrent), la parella nova també queda
    bloquejada i es rebutja: el bloqueig del dispositiu sempre mana."""
    pair, created = _get_or_create(user, LoginAccess.KIND_DEVICE, device_hash, ip, LoginAccess.STATUS_TRUSTED, request)
    if pair.status == LoginAccess.STATUS_BLOCKED:
        raise LoginAccessDenied(CODE_BLOCKED)
    if pair.status == LoginAccess.STATUS_PENDING:
        LoginAccess.objects.filter(pk=pair.pk, status=LoginAccess.STATUS_PENDING).update(status=LoginAccess.STATUS_TRUSTED)
        pair.status = LoginAccess.STATUS_TRUSTED
    if _device_blocked(user, device_hash):
        LoginAccess.objects.filter(pk=pair.pk).update(status=LoginAccess.STATUS_BLOCKED)
        raise LoginAccessDenied(CODE_BLOCKED)
    return pair


# --- Login -------------------------------------------------------------------------------------

def check_login(user, request, device_secret=None):
    """Comprova un login amb credencials correctes.

    Torna (fila de LoginAccess per lligar a la sessió o None, secret del dispositiu o None).
    Llança LoginAccessDenied si no pot entrar."""
    if not is_enabled():
        return None, None
    from coredata.authentication import is_integration_user

    ip = client_ip(request)
    networks = LoginAccess.objects.filter(
        user=user, kind=LoginAccess.KIND_NETWORK, status=LoginAccess.STATUS_TRUSTED
    )
    if networks.exists():
        for row in networks:
            if ip_in_networks(ip, [row.ip]):
                _touch(row, request)
                return row, None
        logger.warning("Login fora dels rangs permesos per a l'usuari %s", user.pk)
        raise LoginAccessDenied(CODE_NETWORK)
    if requires_network(user):
        _deny_without_networks(user)

    if is_integration_user(user):
        check_address(user, ip, request)
        return None, None
    return _check_device(user, ip, request, device_secret)


def _check_device(user, ip, request, device_secret):
    device_hash = hash_device_secret(device_secret) if _valid_device_secret(device_secret) else ""
    device_rows = (
        LoginAccess.objects.filter(user=user, kind=LoginAccess.KIND_DEVICE, device_hash=device_hash)
        if device_hash else LoginAccess.objects.none()
    )
    statuses = set(device_rows.values_list("status", flat=True))

    if LoginAccess.STATUS_BLOCKED in statuses:
        raise LoginAccessDenied(CODE_BLOCKED)

    if statuses and not approval_enabled() and LoginAccess.STATUS_TRUSTED not in statuses:
        _learn(device_rows)
        statuses = {LoginAccess.STATUS_TRUSTED}

    if LoginAccess.STATUS_TRUSTED in statuses:
        # Dispositiu de confiança: l'adreça nova és una parella nova, també de confiança
        pair = _trust_pair(user, device_hash, ip, request)
        _touch(pair, request)
        return pair, device_secret

    if statuses:
        # Dispositiu pendent: es manté pendent (i se'n registra l'adreça)
        pair, _created = _get_or_create(
            user, LoginAccess.KIND_DEVICE, device_hash, ip, LoginAccess.STATUS_PENDING, request
        )
        _touch(pair, request)
        raise LoginAccessDenied(CODE_PENDING, device_secret)

    # Dispositiu desconegut: es reaprofita el secret del client si és vàlid (p. ex. si se n'havien
    # esborrat les files per antiguitat), si no, se'n genera un
    if not device_hash:
        device_secret = secrets.token_urlsafe(32)
        device_hash = hash_device_secret(device_secret)

    pair = _get_or_create_new(user, LoginAccess.KIND_DEVICE, device_hash, ip, request)
    if pair.status == LoginAccess.STATUS_PENDING and not approval_enabled():
        _learn(LoginAccess.objects.filter(pk=pair.pk))
        pair.status = LoginAccess.STATUS_TRUSTED
    if pair.status == LoginAccess.STATUS_TRUSTED:
        return pair, device_secret
    if pair.status == LoginAccess.STATUS_BLOCKED:
        raise LoginAccessDenied(CODE_BLOCKED)
    notify_pending(pair)
    raise LoginAccessDenied(CODE_PENDING, device_secret)


def check_address(user, ip, request=None):
    """Usuari d'integració: l'adreça ha de ser de confiança (la primera ho és sola)."""
    row = _get_or_create_new(user, LoginAccess.KIND_ADDRESS, "", ip, request)
    if row.status == LoginAccess.STATUS_PENDING and not approval_enabled():
        _learn(LoginAccess.objects.filter(pk=row.pk))
        row.status = LoginAccess.STATUS_TRUSTED
    if row.status == LoginAccess.STATUS_TRUSTED:
        _touch(row, request)
        return row
    if row.status == LoginAccess.STATUS_BLOCKED:
        raise LoginAccessDenied(CODE_BLOCKED)
    _touch(row, request)
    notify_pending(row)
    raise LoginAccessDenied(CODE_PENDING)


# --- Cada petició ------------------------------------------------------------------------------

def check_session_request(session, request):
    """Sessió d'una persona (AuthSessionToken). Llança LoginAccessDenied si ja no pot continuar."""
    if not is_enabled():
        return
    row = session.login_access
    if requires_network(session.user) and (row is None or row.kind != LoginAccess.KIND_NETWORK):
        # Compte de desenvolupament amb una sessió que no és d'un rang (d'abans del control
        # o d'abans de tenir rangs): fora
        raise LoginAccessDenied(CODE_NETWORK)
    if (row is None or row.kind != LoginAccess.KIND_NETWORK) and _trusted_networks_exist(session.user):
        # L'usuari té rangs, però la sessió no hi està lligada (oberta abans d'afegir-los, o en
        # paral·lel): fora
        raise LoginAccessDenied(CODE_NETWORK)
    if row is None:
        # Sessió d'abans del control (o oberta amb el control desactivat): caduca sola
        return
    if row.kind == LoginAccess.KIND_NETWORK:
        if request is None:
            return
        ip = client_ip(request)
        if row.status == LoginAccess.STATUS_TRUSTED and ip_in_networks(ip, [row.ip]):
            _touch(row, request)
            return
        if ip_in_networks(ip, _trusted_networks(session.user)):
            return
        raise LoginAccessDenied(CODE_NETWORK)

    if row.status == LoginAccess.STATUS_PENDING and not approval_enabled():
        _learn(LoginAccess.objects.filter(pk=row.pk))
        row.status = LoginAccess.STATUS_TRUSTED
    if row.status != LoginAccess.STATUS_TRUSTED:
        raise LoginAccessDenied(CODE_BLOCKED if row.status == LoginAccess.STATUS_BLOCKED else CODE_PENDING)
    if request is None:
        return
    ip = client_ip(request)
    if not ip or ip == row.ip:
        _touch(row, request)
        return
    # Mateix dispositiu des d'una adreça nova: parella nova de confiança, si el dispositiu no
    # s'ha bloquejat entretant
    if _device_blocked(session.user, row.device_hash):
        raise LoginAccessDenied(CODE_BLOCKED)
    pair = _trust_pair(session.user, row.device_hash, ip, request)
    _touch(pair, request)
    AuthSessionToken.objects.filter(pk=session.pk).update(login_access=pair)
    session.login_access = pair


def check_django_session(user, request):
    """Sessió de Django (admin, fitxers privats amb la cookie): els usuaris controlats pels rangs
    només hi poden entrar des dels seus rangs. Llança LoginAccessDenied si no."""
    if not is_enabled() or request is None or not range_controlled(user):
        return
    if not ip_in_networks(client_ip(request), _trusted_networks(user)):
        raise LoginAccessDenied(CODE_NETWORK)


def check_integration_request(user, request):
    """Token d'un usuari d'integració: adreça de confiança o dins dels seus rangs."""
    if not is_enabled() or request is None:
        return
    ip = client_ip(request)
    networks = _trusted_networks(user)
    if networks:
        if ip_in_networks(ip, networks):
            return
        raise LoginAccessDenied(CODE_NETWORK)
    if requires_network(user):
        _deny_without_networks(user)
    check_address(user, ip, request)


# --- Decisions dels superusuaris --------------------------------------------------------------

def related_rows(row):
    """Files que es decideixen juntes: totes les parelles del dispositiu, o la fila sola."""
    if row.kind == LoginAccess.KIND_DEVICE:
        return LoginAccess.objects.filter(user=row.user, kind=row.kind, device_hash=row.device_hash)
    return LoginAccess.objects.filter(pk=row.pk)


def decide(row, status, decided_by=None):
    """Aprova (trusted) o bloqueja (blocked) un dispositiu o una adreça. Les files `network` no."""
    if row.kind == LoginAccess.KIND_NETWORK:
        raise ValueError("Network rows can only be changed with the login_access command")
    if status not in (LoginAccess.STATUS_TRUSTED, LoginAccess.STATUS_BLOCKED):
        raise ValueError(f"Invalid status: {status}")
    if range_controlled(row.user):
        raise ValueError("This user is controlled by network ranges: change them with the login_access command")
    rows = related_rows(row)
    with transaction.atomic():
        rows.update(status=status, decided_by=decided_by, decided_at=timezone.now())
        if status == LoginAccess.STATUS_BLOCKED:
            # Les sessions obertes amb aquest dispositiu es tanquen de seguida
            from coredata.models import LoginEvent
            from coredata.utils import login_event_service
            sessions = AuthSessionToken.objects.filter(login_access__in=rows).select_related("user", "login_access")
            login_event_service.record_sessions_closed(sessions, LoginEvent.OUTCOME_REVOKED)
            sessions.delete()
    row.refresh_from_db()
    return row


# --- Avisos -----------------------------------------------------------------------------------

def superusers():
    from auth.roles import is_canonical_superuser
    return [
        user for user in User.objects.filter(is_superuser=True, is_active=True)
        if is_canonical_superuser(user)
    ]


def notify_pending(row):
    """Avisa els superusuaris (dins l'app i per correu) d'una fila pendent, una sola vegada."""
    now = timezone.now()
    claimed = LoginAccess.objects.filter(pk=row.pk, notified_at__isnull=True).update(notified_at=now)
    if not claimed:
        return
    row.notified_at = now
    try:
        _create_notifications(row)
    except Exception:
        logger.exception("No s'ha pogut crear l'avís de l'accés pendent %s", row.pk)
    try:
        from coredata.tasks import send_login_access_pending_email
        transaction.on_commit(lambda: send_login_access_pending_email.delay(row.pk))
    except Exception:
        logger.exception("No s'ha pogut encuar el correu de l'accés pendent %s", row.pk)


def pending_message(row):
    from django.utils.translation import gettext as _
    if row.kind == LoginAccess.KIND_DEVICE:
        return _("User %(username)s is trying to log in from a new device (IP %(ip)s).") % {
            "username": row.user.username, "ip": row.ip,
        }
    return _("Integration user %(username)s is connecting from a new IP address (%(ip)s).") % {
        "username": row.user.username, "ip": row.ip,
    }


def _create_notifications(row):
    import uuid
    from django.utils import translation
    from django.utils.translation import gettext as _
    from notification.models import Notification

    with translation.override(settings.LANGUAGE_CODE):
        name = _("Access pending approval")
        description = pending_message(row)
    for user in superusers():
        Notification.objects.create(
            token=uuid.uuid4().hex,
            name=name,
            description=description,
            module="settings",
            entity="login-access",
            object_id=str(row.pk),
            user=user,
            is_active=True,
        )


# --- Neteja -----------------------------------------------------------------------------------

def purge_stale(now=None):
    """Esborra les files no usades fa més de LOGIN_ACCESS_RETENTION_DAYS dies.

    Es conserven les bloquejades (el bloqueig és per sempre), les `network` i la més recent de
    cada usuari i tipus, perquè un usuari que fa temps que no entra no torni a tenir un «primer
    login» que passi sense aprovació."""
    now = now or timezone.now()
    limit = now - timedelta(days=settings.LOGIN_ACCESS_RETENTION_DAYS)
    stale = LoginAccess.objects.filter(
        last_seen__lt=limit,
        kind__in=[LoginAccess.KIND_DEVICE, LoginAccess.KIND_ADDRESS],
        status__in=[LoginAccess.STATUS_TRUSTED, LoginAccess.STATUS_PENDING],
    )
    keep = set()
    for user_id, kind in stale.values_list("user_id", "kind").distinct():
        latest = (
            LoginAccess.objects.filter(user_id=user_id, kind=kind)
            .order_by("-last_seen", "-pk").values_list("pk", flat=True).first()
        )
        if latest is not None:
            keep.add(latest)
    deleted, _detail = stale.exclude(pk__in=keep).delete()
    return deleted
