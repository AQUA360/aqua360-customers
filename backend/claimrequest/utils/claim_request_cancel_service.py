from django.db import transaction
from django.utils.translation import gettext as _

from claimrequest.models import ClaimRequest, ClaimRequestStatus
from coredata.models import ConfigProject


class ClaimRequestCancelError(Exception):
    """La reclamació no es pot cancel·lar (missatge pensat per mostrar-lo a l'usuari)."""


def _config_value(token):
    config = ConfigProject.objects.filter(token=token).first()
    return config.value if config else None


def cancel_claim_request(claim_request, user):
    """
    Cancel·la una reclamació en lloc d'esborrar-la: queda amb l'estat «cancel·lada» i els
    pagaments agrupats oberts també es cancel·len. Res s'elimina, així les referències de
    les cartes ja enviades continuen apuntant al seu agrupat (que es veu cancel·lat) i
    els cobraments que arribin es poden identificar. Els agrupats ja pagats no es toquen.
    """
    from billing.models import JoinedPayment, JoinedPaymentStatus
    from billing.utils.joined_payment_service import register_joined_payment_log
    from logger.models import LogClaimRequestContractChange

    cancelled_token = _config_value('claim_request_status_cancelled_token')
    finalized_token = _config_value('claim_request_status_finalized_token')
    cancelled_status = ClaimRequestStatus.objects.filter(token=cancelled_token).first() if cancelled_token else None
    if not cancelled_status:
        raise ClaimRequestCancelError(_("No s'ha trobat l'estat «cancel·lada» de les reclamacions"))

    jp_cancelled_token = _config_value('joined_payment_status_cancelled_token')
    jp_cancelled = JoinedPaymentStatus.objects.filter(token=jp_cancelled_token).first() if jp_cancelled_token else None
    open_tokens = [
        token for token in (
            _config_value('joined_payment_status_pending_token'),
            _config_value('joined_payment_status_expired_token'),
        ) if token
    ]

    with transaction.atomic():
        claim_request = ClaimRequest.objects.select_for_update(of=('self',)).select_related('status').get(pk=claim_request.pk)
        status_token = claim_request.status.token if claim_request.status else None
        if status_token == cancelled_token:
            raise ClaimRequestCancelError(_("La reclamació ja està cancel·lada"))
        if status_token == finalized_token:
            raise ClaimRequestCancelError(_("Una reclamació finalitzada no es pot cancel·lar"))

        previous_status = claim_request.status
        claim_request.status = cancelled_status
        claim_request.save(update_fields=['status', 'updated_at'])
        LogClaimRequestContractChange.objects.create(
            object=claim_request,
            previous_status=previous_status,
            current_status=cancelled_status,
            user=user,
        )

        cancelled_joined_payments = 0
        if jp_cancelled and open_tokens:
            observation = _("Reclamació cancel·lada")
            for joined_payment in JoinedPayment.objects.select_for_update(of=('self',)).filter(
                claim_request=claim_request, status__token__in=open_tokens
            ).select_related('status').order_by('id'):
                register_joined_payment_log(joined_payment, joined_payment.status, jp_cancelled, observation, user)
                joined_payment.status = jp_cancelled
                joined_payment.save(update_fields=['status', 'updated_at'])
                cancelled_joined_payments += 1

    return {'cancelled_joined_payments': cancelled_joined_payments}
