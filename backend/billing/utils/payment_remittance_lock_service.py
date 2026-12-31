from django.db.models import Exists, OuterRef, Q
from django.db.models.functions import Coalesce
from django.utils.translation import gettext as _

from billing.models import Payment, PaymentMovement, PaymentRemittance, PaymentRemittanceReturn
from coredata.models import ConfigProject


def get_sent_status_token():
    config = ConfigProject.objects.filter(token='payment_remittance_status_sent_token').first()
    return config.value if config else None


def is_remittance_sent(remittance, sent_status_token=None):
    """
    Una remesa enviada queda bloquejada: no es poden excloure pagaments,
    regenerar el fitxer, tornar-la a enviar, modificar-la ni esborrar-la.
    Es considera enviada si té data d'enviament o l'estat configurat com a enviat.
    """
    if remittance.sent_at:
        return True
    if sent_status_token is None:
        sent_status_token = get_sent_status_token()
    return bool(
        sent_status_token
        and remittance.status_id
        and remittance.status.token == sent_status_token
    )


def sent_remittance_error_message():
    return _("This remittance has already been sent and can no longer be modified.")


def quota_receipt_in_unsent_remittance(payment):
    """Rebut de quota que és al fitxer d'una remesa generada i no enviada: esborrar-lo no marca canvis pendents,
    i el fitxer es podria enviar amb un rebut que ja no existeix i cobrar uns diners que res no recolliria."""
    if not payment.commitment_deposit_id or payment.invoice_id:
        return False
    sent_status_token = get_sent_status_token()
    return any(not is_remittance_sent(remittance, sent_status_token)
               for remittance in payment.remittances.select_related('status'))


def unsent_remittance_receipt_message():
    return _("This receipt is in a remittance that has not been sent yet and cannot be cancelled or deleted: "
             "delete the remittance or remove the receipt from it first.")


def quota_receipt_in_open_joined_payment(payment):
    """Rebut de quota d'un cobrament agrupat sense cobrar ni anul·lar: el total de l'agrupat l'inclou, i si
    s'esborra es cobrarien uns diners que cap rebut recolliria."""
    if not payment.commitment_deposit_id or payment.invoice_id:
        return False
    closed_tokens = ConfigProject.objects.filter(
        token__in=['joined_payment_status_paid_token', 'joined_payment_status_cancelled_token']).values('value')
    return payment.joined_payments.filter(is_active=True).exclude(status__token__in=closed_tokens).exists()


def open_joined_payment_receipt_message():
    return _("This receipt is in a joined payment that has not been collected or cancelled and cannot be "
             "cancelled or deleted: cancel the joined payment first.")


def unresolved_in_sent_remittance(sent=Q(sent_at__isnull=False)):
    """Condició sobre `Payment`: rebuts que són al fitxer d'una remesa enviada i que des d'aleshores no tenen cap cobrament ni retorn:
    el banc encara els pot cobrar, o sigui que no es tornen a remesar i s'han de cobrar a mà."""
    outcome_tokens = ConfigProject.objects.filter(
        token__in=['payment_status_paid_token', 'payment_status_returned_token']).values('value')
    # Des que es genera el fitxer que s'envia: `sent_at` és una data posada a mà, sense hora
    since = Coalesce(OuterRef('file_generated_at'), OuterRef('created_at'), OuterRef('sent_at'))
    movement = PaymentMovement.objects.filter(
        payment=OuterRef(OuterRef('pk')), is_active=True, current_status__token__in=outcome_tokens,
        timestamp__gte=since)
    # El retorn del banc d'un rebut sense cobrar no deixa cap moviment, només el fitxer de retorns.
    # El token del retorn és el de la remesa retornada: tornar a carregar el d'una altra no diu res d'aquesta
    other_remittance = PaymentRemittance.objects.filter(
        token=OuterRef('token'), payments=OuterRef(OuterRef(OuterRef('pk')))).exclude(pk=OuterRef(OuterRef('pk')))
    bank_return = PaymentRemittanceReturn.objects.filter(
        ~Exists(other_remittance), payments=OuterRef(OuterRef('pk')), created_at__gte=since)
    # També les remeses de transferències de retorn: tornar-les a enviar pagaria dos cops
    unresolved = Exists(PaymentRemittance.objects.filter(
        sent, ~Exists(movement), ~Exists(bank_return), payments=OuterRef('pk')))
    return Q(unresolved)


def sent_without_outcome(payments):
    return payments.filter(unresolved_in_sent_remittance())


def already_sent_error_message():
    return _("The receipt is already in a file sent to the bank and cannot be remitted again: handle it by hand.")


def quota_receipt_collectable_reason(payment):
    """Motiu pel qual el rebut de quota encara es pot cobrar per remesa o per cobrament agrupat, o None."""
    if not payment.commitment_deposit_id or payment.invoice_id:
        return None
    if quota_receipt_in_unsent_remittance(payment):
        return unsent_remittance_receipt_message()
    # Mateix criteri que `is_remittance_sent`: també les que només tenen l'estat, sense data d'enviament
    sent = Q(sent_at__isnull=False) | Q(status__isnull=False, status__token=get_sent_status_token())
    if Payment.objects.filter(unresolved_in_sent_remittance(sent), pk=payment.pk).exists():
        return _("This receipt is in a file sent to the bank and its result is not known yet: "
                 "it cannot be cancelled or deleted.")
    if quota_receipt_in_open_joined_payment(payment):
        return open_joined_payment_receipt_message()
    return None


def quota_receipt_release_blocker(payment):
    """Motiu pel qual un rebut de quota no es pot anul·lar, esborrar ni substituir, o None."""
    if not payment.commitment_deposit_id or payment.invoice_id:
        return None
    settled_tokens = ConfigProject.objects.filter(token__in=[
        'payment_status_paid_token', 'payment_status_piggy_token', 'payment_status_payoff_token',
    ]).values_list('value', flat=True)
    if payment.status and payment.status.token in set(settled_tokens):
        return _("A collected or settled receipt cannot be cancelled or deleted.")
    return quota_receipt_collectable_reason(payment)


def cancelled_quota_receipts(payments):
    """D'una consulta de `Payment`, els rebuts de quota anul·lats."""
    cancelled_tokens = ConfigProject.objects.filter(token='payment_status_cancelled_token').values('value')
    return payments.filter(
        commitment_deposit__isnull=False, invoice__isnull=True, status__token__in=cancelled_tokens)


def holds_collected_money(payment):
    """Si el rebut té ara diners cobrats: ho diu l'últim moviment de cobrament o retorn i, si no n'hi ha
    cap, si s'ha repartit a alguna quota."""
    tokens = dict(ConfigProject.objects.filter(token__in=[
        'payment_status_paid_token', 'payment_status_returned_token',
    ]).values_list('token', 'value'))
    last = payment.movements.filter(
        is_active=True, current_status__token__in=tokens.values(),
    ).order_by('-timestamp', '-id').values_list('current_status__token', flat=True).first()
    if last:
        return last == tokens.get('payment_status_paid_token')
    return payment.commitment_allocations.exists()


def is_cancelled_without_money(payment):
    """Rebut de quota anul·lat que no té diners cobrats: no hi ha res a retornar."""
    return (cancelled_quota_receipts(Payment.objects.filter(pk=payment.pk)).exists()
            and not holds_collected_money(payment))
