"""
Creació de lots (SendBatch) d'Odoo per als documents diaris d'integració: factures,
cobraments i compromisos.

Cada execució d'una plantilla de document diari amb integració Odoo
(`statistics/utils/daily_document_service.py`) crida `create_daily_batches`, que crea
els lots dels documents del període que encara no són a cap lot. Se'n genera un
DailyDocument per cada lot perquè algú el revisi.

L'enviament a Odoo depèn del ConfigProject `odoo_daily_batches_send_on_create`
(per defecte `false`): amb `false` els lots es creen en estat «Pendent» sense cap POST
a Odoo i s'envien manualment (retry-send) un cop revisats; amb `true` s'envien en crear-se.
"""

import logging
from dataclasses import dataclass, field

from django.db.models import Q

from billing.models import CommitmentDeposit, Invoice, PaymentMovement
from coredata.models import ConfigProject

from .exceptions import OdooApiError, OdooMappingError
from .mappers import (
    map_commitment_deposit_create_to_odoo,
    map_invoice_to_odoo,
    map_payment_movement_to_odoo,
)
from .services import (
    push_commitment_deposit_batch,
    push_invoice_batch,
    push_payment_movement_batch,
)

logger = logging.getLogger(__name__)

SEND_ON_CREATE_CONFIG_TOKEN = "odoo_daily_batches_send_on_create"

KIND_INVOICES = "invoices"
KIND_PAYMENTS = "payments"
KIND_COMMITMENTS = "commitments"
KINDS = (KIND_INVOICES, KIND_PAYMENTS, KIND_COMMITMENTS)


@dataclass
class KindResult:
    kind: str
    candidates: int = 0
    batches: list = field(default_factory=list)  # SendBatch creats
    errors: list = field(default_factory=list)  # {"id", "ref", "detail"}
    fatal_error: str | None = None  # error que ha impedit crear els lots del tipus


def is_odoo_enabled() -> bool:
    try:
        value = ConfigProject.objects.get(token="ODOO_ENABLED").value
    except ConfigProject.DoesNotExist:
        return False
    return str(value).strip().lower() in ("true", "1", "yes", "si", "sí")


def send_batches_on_create() -> bool:
    """ConfigProject `odoo_daily_batches_send_on_create`; sense configurar = no enviar."""
    try:
        value = ConfigProject.objects.get(token=SEND_ON_CREATE_CONFIG_TOKEN).value
    except ConfigProject.DoesNotExist:
        return False
    return str(value).strip().lower() in ("true", "1", "yes", "si", "sí")


# --- Selecció de candidats (només els que encara no són a cap lot) --------------


def invoices_to_batch(start, end):
    # Mateix criteri que push_invoice_batch_to_odoo: factures (no esborranys).
    return (
        Invoice.objects.filter(
            is_active=True,
            type_final="F",
            issue_date__range=(start, end),
            send_batches__isnull=True,
        )
        .exclude(status_id=1)
        .order_by("id")
    )


def payment_movements_to_batch(start, end):
    return PaymentMovement.objects.filter(
        is_active=True,
        is_positive__isnull=False,
        movement_date__range=(start, end),
        send_batches__isnull=True,
    ).order_by("id")


def commitment_deposits_to_batch(start, end):
    try:
        cancelled = ConfigProject.objects.get(
            token="commitment_deposit_status_cancelled_token"
        ).value
    except ConfigProject.DoesNotExist:
        cancelled = "-1"
    # El mapper usa start_date i, si no n'hi ha, la data de creació.
    in_period = Q(start_date__range=(start, end)) | Q(
        start_date__isnull=True, created_at__date__range=(start, end)
    )
    return (
        CommitmentDeposit.objects.filter(in_period, send_batches__isnull=True)
        .exclude(status__token=cancelled)
        .order_by("id")
    )


# --- Validació prèvia: un ítem amb error de mapatge no ha de tombar tot el lot --


def _split_valid(items, mapper, ref):
    valid_ids, errors = [], []
    for obj in items:
        try:
            mapper(obj)
        except OdooMappingError as exc:
            errors.append({"id": obj.pk, "ref": ref(obj) or f"id {obj.pk}", "detail": str(exc)})
        else:
            valid_ids.append(obj.pk)
    return valid_ids, errors


def _run_kind(kind, queryset, mapper, ref, push):
    result = KindResult(kind=kind)
    try:
        items = list(queryset)  # una sola avaluació del queryset
        result.candidates = len(items)
        if not items:
            return result
        valid_ids, result.errors = _split_valid(items, mapper, ref)
        if valid_ids:
            result.batches = push(valid_ids)
    except OdooApiError as exc:
        # Configuració/catàleg d'Odoo incomplet: s'informa i no s'atura la resta de tipus.
        logger.warning("Odoo daily batches (%s): %s", kind, exc)
        result.fatal_error = str(exc)
    except Exception as exc:  # noqa: BLE001 - un tipus no pot tombar els altres
        logger.exception("Odoo daily batches (%s) failed", kind)
        result.fatal_error = str(exc)
    return result


def create_daily_odoo_batches(start, end, kinds=KINDS) -> dict:
    """
    Crea (sense enviar) els lots d'Odoo dels documents del període [start, end]
    que encara no pertanyen a cap lot. Retorna {kind: KindResult}.

    Idempotent: un ítem ja relacionat amb un SendBatch no es torna a seleccionar.
    """
    send = send_batches_on_create()
    runners = {
        KIND_INVOICES: lambda: _run_kind(
            KIND_INVOICES,
            invoices_to_batch(start, end),
            map_invoice_to_odoo,
            lambda o: o.serie_final or o.token,
            lambda ids: push_invoice_batch(ids, send=send),
        ),
        KIND_PAYMENTS: lambda: _run_kind(
            KIND_PAYMENTS,
            payment_movements_to_batch(start, end),
            map_payment_movement_to_odoo,
            lambda o: o.token,
            lambda ids: push_payment_movement_batch(ids, send=send),
        ),
        KIND_COMMITMENTS: lambda: _run_kind(
            KIND_COMMITMENTS,
            commitment_deposits_to_batch(start, end),
            map_commitment_deposit_create_to_odoo,
            lambda o: o.token,
            lambda ids: push_commitment_deposit_batch(
                ids, action="create", send=send
            ),
        ),
    }
    return {kind: runners[kind]() for kind in kinds}


def create_daily_batches(start, end):
    """
    Contracte `create_daily_batches` del provider (vegeu send_batch_providers):
    retorna (lots creats, problemes) per a la plantilla de document diari.
    """
    if not is_odoo_enabled():
        return [], []
    results = create_daily_odoo_batches(start, end)
    batches, problems = [], []
    for kind, result in results.items():
        batches.extend(result.batches)
        if result.fatal_error:
            problems.append(f"{kind}: {result.fatal_error}")
        for err in result.errors:
            problems.append(f"{kind} {err['ref']}: {err['detail']}")
    return batches, problems
