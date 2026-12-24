"""Validació de la signatura de les peticions de l'Oficina Virtual.

L'OV envia dues capçaleres:

- ``X-OV-Client``: identificador de l'abonat (1..64 caràcters ``[A-Za-z0-9._:@-]``;
  pot ser una IP IPv4/IPv6).
- ``X-OV-Signature``: ``<ts>.<hexHMAC>``, amb ``ts`` en segons Unix (enter) i
  ``hexHMAC`` = HMAC-SHA256 en hexadecimal minúscules de
  ``"{METHOD}\\n{path}\\n{client}\\n{ts}"``, amb clau ``OV_SHARED_SECRET``.

Si la petició porta la capçalera ``X-OV-Document`` (vegeu
``ov.document_check``), la signatura la pot cobrir afegint-ne el valor:
``"{METHOD}\\n{path}\\n{client}\\n{ts}\\n{document}"``. El format sense
document se segueix acceptant excepte quan ``OV_DOCUMENT_CHECK_MODE`` és
``true``.

``path`` és la ruta sense query string i sense el prefix ``/api`` (queda ``/ov/...``).

Modes (``settings.OV_SECURITY_MODE``):

- ``false``: no es mira res i no s'escriu cap log.
- ``debug``: es valida i es registra de forma explícita, però mai es bloqueja.
- ``true``: estricte; només es registra «ok» o «rejected», sense detalls.

Mai es registra el secret, el token ni la signatura esperada sencera.
"""

import hashlib
import hmac
import logging
import re
import time
from dataclasses import dataclass
from typing import Optional

from django.conf import settings

logger = logging.getLogger("ov.signature")

CLIENT_HEADER = "X-OV-Client"
SIGNATURE_HEADER = "X-OV-Signature"
_CLIENT_RE = re.compile(r"^[A-Za-z0-9._:@-]{1,64}$")
_SIGNATURE_RE = re.compile(r"^(?P<ts>[^.]*)\.(?P<mac>[0-9a-f]{64})$")
_TS_RE = re.compile(r"^[0-9]{1,15}$")


@dataclass
class SignatureResult:
    ok: bool
    reason: str = ""
    client: Optional[str] = None


def get_mode():
    return getattr(settings, "OV_SECURITY_MODE", "false")


def compute_signature(secret, method, path, client, ts, document=None):
    """HMAC-SHA256 hexadecimal (minúscules) de ``METHOD\\npath\\nclient\\nts``,
    seguit de ``\\ndocument`` si s'indica (valor d'``X-OV-Document``)."""
    message = f"{str(method).upper()}\n{path}\n{client}\n{ts}"
    if document is not None:
        message = f"{message}\n{document}"
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def normalize_path(path):
    """Treu el prefix ``/api`` (no hi ha reescriptura al proxy).

    Rep ``request.path``, que ja no porta query string: un ``?`` hi és part de la ruta
    (``%3F`` descodificat) i no s'ha de retallar.
    """
    if path == "/api" or path.startswith("/api/"):
        path = path[len("/api"):] or "/"
    return path


def _secrets():
    return [
        s
        for s in (
            getattr(settings, "OV_SHARED_SECRET", ""),
            getattr(settings, "OV_SHARED_SECRET_PREVIOUS", ""),
        )
        if s
    ]


def _signed_documents(document):
    """Variants del missatge que s'accepten segons la capçalera ``X-OV-Document``
    (``None`` = format sense document)."""
    if document is None:
        return (None,)
    if getattr(settings, "OV_DOCUMENT_CHECK_MODE", "false") == "true":
        return (document,)
    return (document, None)


def _check(request, debug_info):
    """Retorna un SignatureResult. ``debug_info`` rep detalls per al log de debug."""
    meta = request.META
    client = meta.get("HTTP_X_OV_CLIENT")
    signature = meta.get("HTTP_X_OV_SIGNATURE")
    method = request.method.upper()
    raw_path = request.path
    path = normalize_path(raw_path)
    debug_info.update(
        method=method, raw_path=raw_path, path=path, client=client
    )

    secrets = _secrets()
    if not secrets:
        return SignatureResult(False, "secret no configurat (OV_SHARED_SECRET buit)")
    if not client:
        return SignatureResult(False, f"capçalera {CLIENT_HEADER} absent")
    if not signature:
        return SignatureResult(False, f"capçalera {SIGNATURE_HEADER} absent")
    if not _CLIENT_RE.match(client):
        return SignatureResult(False, f"{CLIENT_HEADER} mal format (1..64 de [A-Za-z0-9._:@-])")
    m = _SIGNATURE_RE.match(signature)
    if not m:
        # Si hi ha punt però el timestamp no és numèric, ho distingim
        head = signature.split(".", 1)[0]
        if "." in signature and not _TS_RE.match(head):
            return SignatureResult(False, "timestamp no numèric")
        return SignatureResult(False, f"format de {SIGNATURE_HEADER} invàlid (cal <ts>.<hex64>)")
    ts_raw, received = m.group("ts"), m.group("mac")
    if not _TS_RE.match(ts_raw):
        return SignatureResult(False, "timestamp no numèric")
    ts = int(ts_raw)
    debug_info.update(ts=ts, received=received[:6])
    skew = int(time.time()) - ts
    window = getattr(settings, "OV_SIGNATURE_WINDOW_SECONDS", 60)
    if abs(skew) > window:
        debug_info["skew"] = skew
        return SignatureResult(
            False, f"timestamp fora de finestra (decalatge {skew} s, màxim ±{window} s)"
        )
    first_expected = None
    documents = _signed_documents(meta.get("HTTP_X_OV_DOCUMENT"))
    for secret in secrets:
        for document in documents:
            expected = compute_signature(secret, method, path, client, ts_raw, document)
            if first_expected is None:
                first_expected = expected
            if hmac.compare_digest(expected, received):
                if (
                    document is None
                    and "HTTP_X_OV_DOCUMENT" in meta
                    and getattr(settings, "OV_DOCUMENT_CHECK_MODE", "false") == "debug"
                ):
                    logger.warning(
                        "ov.signature: la signatura no cobreix %s (format antic); "
                        "amb OV_DOCUMENT_CHECK_MODE=true es rebutjaria",
                        "X-OV-Document",
                    )
                return SignatureResult(True, "ok", client)
    debug_info["expected"] = first_expected[:6]
    return SignatureResult(False, "signatura no coincideix", None)


def validate_request(request):
    """Valida la petició i escriu els logs segons el mode. No bloqueja mai per si sola.

    Retorna un SignatureResult; el decideix el cridador (``IsOVUser``). Amb mode
    ``false`` retorna ok sense mirar res.
    """
    mode = get_mode()
    if mode == "false":
        return SignatureResult(True, "desactivat")
    # La request de DRF embolcalla la de Django
    base = getattr(request, "_request", request)
    info = {}
    try:
        result = _check(base, info)
    except Exception:  # pragma: no cover - defensiu: mai tombar la petició pel log
        logger.exception("ov.signature: error intern")
        result = SignatureResult(False, "error intern")
    if mode == "debug":
        if result.ok:
            logger.info(
                "ov.signature[debug]: OK mètode=%s ruta_rebuda=%s ruta_signada=%s client=%s ts=%s "
                "signatura_rebuda=%s…",
                info.get("method"), info.get("raw_path"), info.get("path"),
                info.get("client"), info.get("ts"), info.get("received"),
            )
        else:
            logger.warning(
                "ov.signature[debug]: FALLA motiu=%s mètode=%s ruta_rebuda=%s ruta_signada=%s "
                "client=%s ts=%s signatura_rebuda=%s… signatura_esperada=%s…",
                result.reason, info.get("method"), info.get("raw_path"), info.get("path"),
                info.get("client"), info.get("ts"), info.get("received"), info.get("expected"),
            )
    elif mode == "true":
        if result.ok:
            logger.info("ov.signature: ok")
        elif result.reason.startswith("secret no configurat"):
            logger.error("ov.signature: rejected (configuració)")
        else:
            logger.warning("ov.signature: rejected")
    return result


def apply_to_request(request):
    """Valida i, només en mode ``true`` i amb signatura vàlida, desa el client a la petició.

    En ``debug`` no es desa mai (el throttle es comporta com en ``false``: per compte).
    Retorna True si la petició pot continuar (sempre en ``false`` i ``debug``).
    """
    mode = get_mode()
    if mode == "false":
        return True
    result = validate_request(request)
    if result.ok and mode == "true":
        client = result.client
        request._ov_client = client
        # La DRF Request no propaga els atributs a la de Django i viceversa
        base = getattr(request, "_request", None)
        if base is not None:
            base._ov_client = client
    return result.ok or mode == "debug"
