"""
Generic external submission for DailyDocuments.

AvailableReport.submission_channel selects the handler. Channel-specific
logic (e.g. AEAT SII) lives in dedicated modules and is registered here.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from django.utils import timezone

from documentmanager.utils.main_utils import download_document

logger = logging.getLogger(__name__)

SUBMISSION_CHANNEL_SII_EMITIDAS = "sii_emitidas"
SUBMISSION_CHANNEL_SEND_BATCH = "send_batch"


@dataclass
class SubmissionResult:
    """Channel-agnostic outcome of an external submission."""

    ok: bool
    channel: str
    submission_status: str
    reference: Optional[str] = None
    response_body: Optional[str] = None
    error_message: Optional[str] = None
    http_status: int = 0
    details: Dict[str, Any] = field(default_factory=dict)

    def to_api_dict(self) -> dict:
        return {
            "ok": self.ok,
            "channel": self.channel,
            "submission_status": self.submission_status,
            "reference": self.reference,
            "http_status": self.http_status,
            "error_message": self.error_message,
            "details": self.details,
        }


class SubmissionError(Exception):
    """Business-rule failure before or while submitting externally."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


SubmissionHandler = Callable[[Any], SubmissionResult]


def get_submission_channel(daily_document) -> Optional[str]:
    template = getattr(daily_document, "template", None)
    if not template:
        return None
    report = getattr(template, "available_report", None)
    if not report:
        return None
    return report.submission_channel or None


def read_document_text(document) -> str:
    response = download_document(document)
    content = getattr(response, "content", None)
    if content is None:
        raise SubmissionError("Could not read document content", status_code=500)
    if isinstance(content, bytes):
        return content.decode("utf-8")
    return str(content)


def _mark_daily_document_completed(daily_document, user=None) -> list:
    """Set completed status/fields like the manual 'send' action. Returns update_fields."""
    from coredata.models import ConfigProject
    from statistics.models import DailyDocumentStatus

    update_fields = []
    try:
        completed_status_token = ConfigProject.objects.get(
            token="daily_document_status_completed_token"
        ).value
        completed_status = DailyDocumentStatus.objects.get(token=completed_status_token)
    except Exception:
        logger.exception("Could not resolve completed DailyDocumentStatus")
        completed_status = None

    now = timezone.now()
    if not daily_document.is_completed:
        daily_document.is_completed = True
        update_fields.append("is_completed")
    if not daily_document.completed_at:
        daily_document.completed_at = now
        update_fields.append("completed_at")
    if completed_status is not None and daily_document.status_id != completed_status.id:
        daily_document.status = completed_status
        update_fields.append("status")
    if user is not None and not daily_document.completed_by_id:
        daily_document.completed_by = user
        update_fields.append("completed_by")
    return update_fields


def _resolve_submission_status(token: Optional[str]):
    """Map handler token (e.g. 'correct') to a DailyDocumentSubmissionStatus row."""
    from statistics.models import DailyDocumentSubmissionStatus

    if not token:
        return None
    status = DailyDocumentSubmissionStatus.objects.filter(token=token, is_active=True).first()
    if status is not None:
        return status
    # Fallback so a missing seed row never blocks persistence of the submission.
    status = DailyDocumentSubmissionStatus.objects.filter(token="error", is_active=True).first()
    if status is None:
        logger.error("DailyDocumentSubmissionStatus token=%r (and fallback 'error') not found", token)
    elif token != "error":
        logger.error(
            "DailyDocumentSubmissionStatus token=%r not found; falling back to 'error'",
            token,
        )
    return status


def _persist_result(daily_document, result: SubmissionResult, user=None) -> None:
    daily_document.submitted_at = timezone.now()
    daily_document.submission_status = _resolve_submission_status(result.submission_status)
    daily_document.submission_csv = result.reference
    daily_document.submission_response = result.response_body
    daily_document.submission_error = result.error_message
    update_fields = [
        "submitted_at",
        "submission_status",
        "submission_csv",
        "submission_response",
        "submission_error",
        "updated_at",
    ]
    # Correct external submission finalizes the daily document (sent/completed).
    if result.ok and not (daily_document.cancelled_at or daily_document.cancelled_by_id):
        update_fields.extend(_mark_daily_document_completed(daily_document, user=user))
    daily_document.save(update_fields=update_fields)


def _get_handlers() -> Dict[str, SubmissionHandler]:
    # Lazy imports keep channel modules optional and avoid circular imports.
    from statistics.utils.sii_submission_service import handle_sii_emitidas

    return {
        SUBMISSION_CHANNEL_SII_EMITIDAS: handle_sii_emitidas,
    }


def supported_channels() -> List[str]:
    return list(_get_handlers().keys())


def submit_daily_document(daily_document, user=None) -> SubmissionResult:
    channel = get_submission_channel(daily_document)
    if not channel:
        raise SubmissionError(
            "This daily document has no submission channel",
            status_code=400,
        )

    handler = _get_handlers().get(channel)
    if not handler:
        raise SubmissionError(
            f"Unsupported submission channel: {channel}",
            status_code=400,
        )

    if daily_document.cancelled_at or daily_document.cancelled_by_id:
        raise SubmissionError("Cannot submit a cancelled daily document", status_code=400)

    if not daily_document.document_id:
        raise SubmissionError("Daily document has no file to submit", status_code=400)

    result = handler(daily_document)
    _persist_result(daily_document, result, user=user)
    return result


def _send_batch_outcome(batch):
    """(submission_status token, ok, error_message) a partir de la resposta final del lot."""
    summary = batch.summary if isinstance(batch.summary, dict) else {}
    ok_count = int(summary.get("ok") or 0)
    error_count = int(summary.get("error") or 0)
    provider_status = ""
    if isinstance(batch.final_response, dict):
        provider_status = str(batch.final_response.get("status") or "").strip().lower()

    if error_count and ok_count:
        return "partially_correct", False, f"{error_count} of {ok_count + error_count} items failed"
    if error_count or provider_status in ("error", "failed"):
        detail = f"{error_count} items failed" if error_count else f"Provider status: {provider_status}"
        return "incorrect", False, detail
    return "correct", True, None


def apply_send_batch_result(batch) -> int:
    """
    Quan un SendBatch arriba a «Finalitzat», actualitza els seus documents diaris:
    submission_status/submitted_at/submission_response/submission_error i, si tots els
    ítems han anat bé, els marca com a completats (is_completed, completed_at, estat).
    Si hi ha errors d'ítems queden pendents i amb l'estat d'error perquè es revisin.
    Retorna el nombre de documents actualitzats. Mai propaga errors.
    (Reutilitza _persist_result, igual que els canals d'enviament dels informes.)
    """
    try:
        import json

        status_token, ok, error = _send_batch_outcome(batch)
        result = SubmissionResult(
            ok=ok,
            channel=SUBMISSION_CHANNEL_SEND_BATCH,
            submission_status=status_token,
            reference=batch.token,
            response_body=(
                json.dumps(batch.final_response, ensure_ascii=False) if batch.final_response else None
            ),
            error_message=error,
        )
        count = 0
        for daily_document in batch.daily_documents.all():
            _persist_result(daily_document, result)
            count += 1
        return count
    except Exception:
        logger.exception("Could not update daily documents of send batch %s", getattr(batch, "token", None))
        return 0
