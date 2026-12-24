"""Segona validació de les consultes de contracte de l'Oficina Virtual.

A més del token del contracte, l'OV envia la capçalera ``X-OV-Document``: el
HMAC-SHA256 en hexadecimal del DNI de la persona identificada, normalitzat amb
``normalize_person_dni``, amb clau ``OV_SHARED_SECRET`` (o
``OV_SHARED_SECRET_PREVIOUS``). És una segona validació de les consultes de
contracte.

DNI que validen: el del titular del contracte i el del pagador actual (compte
de domiciliació i la seva persona). A les rutes de factura o pagament, també
els congelats a aquella factura o pagament (``customer_token_final`` i
``payer_token_final``). Els buits i els DNI bloquejats a l'OV no validen mai.

Modes (``settings.OV_DOCUMENT_CHECK_MODE``, independent d'``OV_SECURITY_MODE``):

- ``false``: no es mira res (cap consulta ni log).
- ``debug``: es valida i es registra el motiu, però mai es bloqueja.
- ``true``: estricte; sense coincidència (o sense secret) la vista respon igual
  que si el token no existís.

Mai es registra el DNI, el secret ni cap hash, tampoc parcial.
"""

import hashlib
import hmac
import logging
import re

from django.conf import settings
from rest_framework.exceptions import APIException

from coredata.utils.person_dni_utils import normalize_person_dni
from ov.blocked_dni import OV_BLOCKED_DNIS
from ov.signature import _secrets

logger = logging.getLogger("ov.document")

DOCUMENT_HEADER = "X-OV-Document"
_HASH_RE = re.compile(r"[0-9a-fA-F]{64}")


def get_mode():
    return getattr(settings, "OV_DOCUMENT_CHECK_MODE", "false")


def compute_document_hash(secret, dni):
    """HMAC-SHA256 hexadecimal (minúscules) del DNI normalitzat."""
    return hmac.new(
        secret.encode(), normalize_person_dni(dni).encode(), hashlib.sha256
    ).hexdigest()


def _contract_dnis(contract):
    """DNI del titular i del pagador actual del contracte."""
    if contract is None:
        return
    if contract.holder:
        yield contract.holder.token
    payment = contract.payment
    if payment and payment.IBAN:
        yield payment.IBAN.dni
        if payment.IBAN.person:
            yield payment.IBAN.person.token


def _frozen_dnis(records):
    """DNI congelats en una factura o un pagament."""
    for record in records:
        yield record.customer_token_final
        yield record.payer_token_final


def _matches(received, dnis, secrets):
    candidates = {normalize_person_dni(dni) for dni in dnis} - OV_BLOCKED_DNIS - {""}
    return any(
        hmac.compare_digest(compute_document_hash(secret, dni), received)
        for dni in candidates
        for secret in secrets
    )


def _check(request, contract, documents, dni, dni_invoices):
    """Retorna ``(ok, motiu)``."""
    secrets = _secrets()
    if not secrets:
        return False, "secret no configurat (OV_SHARED_SECRET buit)"
    received = request.META.get("HTTP_X_OV_DOCUMENT")
    if received is None:
        return False, f"capçalera {DOCUMENT_HEADER} absent"
    if not _HASH_RE.fullmatch(received):
        return False, f"capçalera {DOCUMENT_HEADER} mal formada (calen 64 caràcters hexadecimals)"
    received = received.lower()
    if callable(contract):
        contract = contract()
    if _matches(received, _contract_dnis(contract), secrets):
        return True, "ok"
    # Filtre per persona: només val el document d'aquell mateix DNI, i només si
    # consta en alguna factura del contracte
    if dni and _matches(received, [dni], secrets) and dni_invoices().exists():
        return True, "ok"
    if callable(documents):
        documents = documents()
    if documents and all(
        _matches(received, _frozen_dnis(records), secrets) for records in documents
    ):
        return True, "ok"
    return False, "el document no coincideix amb cap dels admesos"


def document_allowed(request, contract=None, documents=(), dni=None, dni_invoices=None):
    """Indica si la petició pot veure (o modificar) les dades demanades.

    ``contract``: el contracte consultat (pot ser ``None``: factura sense
    contracte), o una funció que el retorni per no llegir-lo si no cal. ``documents``: a les rutes de factura o pagament, una llista (o
    una funció que la retorni, per no consultar res si no cal) amb una tupla per
    factura demanada, amb els registres que en porten els DNI congelats. Si el
    DNI no és del contracte, ha de ser a **totes** les factures demanades.
    ``dni`` i ``dni_invoices``: a les rutes que filtren per persona, el DNI del
    filtre i una funció que retorni les factures del contracte on consta; el
    document d'aquest DNI (i de cap altre) també val si n'hi ha alguna. La vista
    ha de limitar el resultat a aquestes factures.

    Amb mode ``false`` retorna sempre ``True`` sense consultar res i amb
    ``debug`` també, després de registrar el resultat. Cada vista ha de
    respondre, si retorna ``False``, el mateix que quan el token no existeix.
    """
    mode = get_mode()
    if mode == "false":
        return True
    try:
        ok, reason = _check(request, contract, documents, dni, dni_invoices)
    except Exception as error:  # en mode «true» qualsevol error tanca
        if mode == "debug" and isinstance(error, APIException):
            # Cos mal format: la vista ha de respondre el mateix error que en «false»
            raise
        # Sense traça: podria portar dades de la petició
        logger.error("ov.document: error intern (%s)", type(error).__name__)
        ok, reason = False, "error intern"

    if mode == "debug":
        # La ruta declarada, no la URL: pot portar el token o el NIC
        route = getattr(request.resolver_match, "route", None)
        if ok:
            logger.info("ov.document[debug]: OK mètode=%s ruta=%s", request.method, route)
        else:
            logger.warning(
                "ov.document[debug]: FALLA motiu=%s mètode=%s ruta=%s",
                reason, request.method, route,
            )
        return True

    if ok:
        logger.info("ov.document: ok")
    elif reason.startswith("secret no configurat"):
        logger.error("ov.document: rejected (configuració)")
    else:
        logger.warning("ov.document: rejected")
    return ok
