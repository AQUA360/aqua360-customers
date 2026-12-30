"""Factures que s'anul·len o s'abonen quan són dins una gestió d'impagats oberta.

Una factura anul·lada ja no s'ha de cobrar, però el seu pagament es quedava dins la
gestió com a pendent i el contracte continuava sortint amb la gestió oberta. Abans
d'anul·lar-la s'avisa de les gestions on és, i si l'usuari ho accepta se'n treu.
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils.translation import gettext as _

from coredata.models import ConfigProject


def _config_value(token):
    return ConfigProject.objects.filter(token=token).values_list('value', flat=True).first()


def _open_claim_status_tokens():
    """Estats d'una gestió d'impagats encara viva: pendent i acceptada."""
    tokens = [
        _config_value('claim_request_status_pending_token'),
        _config_value('claim_request_status_accepted_token'),
    ]
    return [token for token in tokens if token]


def open_claim_payments_for_invoice(invoice):
    """Pagaments de la factura que encara compten dins una gestió d'impagats oberta."""
    from claimrequest.models import ClaimRequestPayment

    status_tokens = _open_claim_status_tokens()
    if not invoice or not status_tokens:
        return ClaimRequestPayment.objects.none()
    return ClaimRequestPayment.objects.filter(
        payment__invoice=invoice,
        is_excluded=False,
        claim_request__status__token__in=status_tokens,
    )


def invoice_open_claims(invoice):
    """
    Gestions d'impagats obertes on hi ha la factura, per avisar abans d'anul·lar-la.

    De cada gestió diu també si el contracte hi continuarà després de treure'n la
    factura: per altres factures pendents o per factures de despeses de la gestió,
    que no es treuen soles.
    """
    from claimrequest.models import ClaimRequestPayment

    claims = {}
    for claim_payment in open_claim_payments_for_invoice(invoice).select_related('claim_request'):
        claim = claim_payment.claim_request
        entry = claims.setdefault(claim.id, {
            'id': claim.id,
            'token': claim.token,
            'name': claim.name,
            'contract_ids': set(),
        })
        if claim_payment.contract_id:
            entry['contract_ids'].add(claim_payment.contract_id)

    paid_payment_token = _config_value('payment_status_paid_token')
    result = []
    for entry in claims.values():
        contract_ids = entry.pop('contract_ids')
        # Només el que encara s'ha de cobrar manté oberta la gestió (com a check_paid_claim_request)
        still_pending = ClaimRequestPayment.objects.filter(
            claim_request_id=entry['id'],
            contract_id__in=contract_ids,
            is_excluded=False,
        ).exclude(payment__invoice=invoice)
        if paid_payment_token:
            still_pending = still_pending.exclude(payment__status__token=paid_payment_token)
        # Els pagaments de les factures de despeses de la gestió porten el pas que les ha generat
        entry['has_expenses'] = still_pending.filter(claim_step__isnull=False).exists()
        entry['has_other_payments'] = still_pending.exists()
        result.append(entry)
    return result


def _remove_invoice_from_joined_payments(invoice, claim_ids, user, observation=None):
    """
    Treu els pagaments de la factura dels pagaments agrupats oberts de les gestions:
    si l'agrupat queda buit es cancel·la, i si no, se'n recalcula l'import.
    """
    from billing.models import JoinedPayment, JoinedPaymentStatus
    from billing.utils.joined_payment_service import register_joined_payment_log

    open_tokens = [
        token for token in (
            _config_value('joined_payment_status_pending_token'),
            _config_value('joined_payment_status_expired_token'),
        ) if token
    ]
    if not open_tokens:
        return
    cancelled_token = _config_value('joined_payment_status_cancelled_token')
    cancelled_status = JoinedPaymentStatus.objects.filter(token=cancelled_token).first() if cancelled_token else None

    invoice_payment_ids = list(invoice.payments.values_list('id', flat=True))
    # Bloquejats i en ordre: dues anul·lacions alhora del mateix agrupat no s'han de trepitjar
    # l'import. Postgres no admet FOR UPDATE amb DISTINCT, d'aquí la subconsulta d'ids.
    joined_payments = JoinedPayment.objects.select_for_update(of=('self',)).filter(
        id__in=JoinedPayment.objects.filter(
            claim_request_id__in=claim_ids,
            payments__id__in=invoice_payment_ids,
            status__token__in=open_tokens,
        ).values('id'),
    ).order_by('id')
    observation = observation or _("Invoice %(invoice)s cancelled") % {'invoice': invoice.serie_final or invoice.token}

    for joined_payment in joined_payments:
        joined_payment.payments.remove(*invoice_payment_ids)
        remaining_total = joined_payment.payments.aggregate(total=Sum('amount'))['total']
        if remaining_total is None and cancelled_status:
            register_joined_payment_log(joined_payment, joined_payment.status, cancelled_status, observation, user)
            joined_payment.status = cancelled_status
            joined_payment.total_final = Decimal('0')
            joined_payment.save(update_fields=['status', 'total_final', 'updated_at'])
        else:
            joined_payment.total_final = remaining_total or Decimal('0')
            joined_payment.save(update_fields=['total_final', 'updated_at'])


def exclude_invoice_from_open_claims(invoice, user=None, observation=None):
    """
    Treu la factura de les gestions d'impagats obertes on és: n'exclou els pagaments,
    ho deixa al registre de cada gestió, la treu dels pagaments agrupats oberts i torna
    a comprovar si la gestió ja ha acabat. Retorna quants pagaments s'han exclòs.
    """
    from claimrequest.models import ClaimRequest, ClaimRequestPayment
    from billing.utils.payment_service import check_paid_claim_request
    from logger.models import LogClaimRequestContractChange

    with transaction.atomic():
        claim_payments = list(open_claim_payments_for_invoice(invoice).select_related('contract'))
        if not claim_payments:
            return 0

        excluded = ClaimRequestPayment.objects.filter(
            id__in=[claim_payment.id for claim_payment in claim_payments],
            is_excluded=False,
        ).update(is_excluded=True)

        logged = set()
        for claim_payment in claim_payments:
            key = (claim_payment.claim_request_id, claim_payment.contract_id)
            if key in logged:
                continue
            logged.add(key)
            LogClaimRequestContractChange.objects.create(
                object_id=claim_payment.claim_request_id,
                deleted_contract=claim_payment.contract,
                user=user,
            )

        claim_ids = {claim_payment.claim_request_id for claim_payment in claim_payments}
        _remove_invoice_from_joined_payments(invoice, claim_ids, user, observation)

        paid_payment_token = _config_value('payment_status_paid_token')
        for claim_request in ClaimRequest.objects.filter(id__in=claim_ids):
            check_paid_claim_request(claim_request, paid_payment_token)

    return excluded
