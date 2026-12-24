from decimal import Decimal

from billing.models import Payment, PaymentStatus
from billing.utils.payment_service import generate_payment_movement, log_payment_status
from coredata.models import ConfigProject

CENT = Decimal('0.01')


def is_late_payment_amount(payment, paid_amount):
    """L'import cobrat és el del segon codi de barres (import amb recàrrec) de la factura del rebut."""
    invoice = payment.invoice
    if not invoice or paid_amount is None or not invoice.late_payment_amount:
        return False
    try:
        paid = Decimal(str(paid_amount)).quantize(CENT)
    except Exception:
        return False
    return paid == Decimal(str(invoice.late_payment_amount)).quantize(CENT)


def has_other_pending_payments(payment):
    """
    La factura té altres rebuts actius encara per cobrar (a més d'aquest). El rebut del recàrrec
    d'aquest mateix rebut no compta: si va ser retornat, es torna a cobrar.
    """
    paid_token = ConfigProject.objects.filter(token='payment_status_paid_token').values_list('value', flat=True).first()
    others = Payment.objects.filter(invoice=payment.invoice, is_active=True).exclude(id=payment.id)
    if payment.token:
        others = others.exclude(token=f"{payment.token}R")
    return others.exclude(status__token=paid_token).exists()


def split_late_payment_surcharge(payment, paid_amount, payment_date, payment_type_name=None,
                                 payment_type_token=None, user=None):
    """
    Cobrament amb el segon codi de barres (import amb recàrrec): el rebut original (import sense
    recàrrec) ja s'ha marcat com a pagat i el recàrrec queda en un segon rebut, també pagat, amb el
    seu registre d'estat i el seu moviment de cobrament (que és el que agafa la comptabilitat).
    Només actua si l'import cobrat és exactament el late_payment_amount de la factura i el rebut
    és l'únic de la factura per cobrar. Retorna el rebut del recàrrec, o None si no escau.
    Idempotent: si el rebut del recàrrec ja existeix i és pagat, no en crea un altre; si existeix
    però no és pagat (retornat), el torna a cobrar.
    """
    if not is_late_payment_amount(payment, paid_amount) or payment.amount is None:
        return None
    if has_other_pending_payments(payment):
        return None
    invoice = payment.invoice
    paid = Decimal(str(paid_amount)).quantize(CENT)
    surcharge = paid - Decimal(str(payment.amount)).quantize(CENT)
    if surcharge <= 0:
        return None
    paid_token = ConfigProject.objects.filter(token='payment_status_paid_token').values_list('value', flat=True).first()
    paid_status = PaymentStatus.objects.filter(token=paid_token).first() if paid_token else None
    if paid_status is None:
        return None
    token = f"{payment.token}R" if payment.token else None
    new_payment = Payment.objects.filter(token=token).first() if token else None
    if new_payment is not None and new_payment.status_id == paid_status.id:
        return None
    type_name = payment_type_name or payment.payment_type
    type_token = payment_type_token or payment.payment_type_token
    values = dict(
        amount=surcharge, status=paid_status, payment_type=type_name, payment_type_token=type_token,
        payment_date=payment_date, paid_at=payment_date,
    )
    if new_payment is None:
        new_payment = Payment.objects.create(
            token=token,
            name=f"Recàrrec {payment.name}" if payment.name else "Recàrrec",
            invoice=invoice,
            contract=payment.contract,
            person=payment.person,
            customer_final=payment.customer_final,
            customer_token_final=payment.customer_token_final,
            payer_final=payment.payer_final,
            payer_token_final=payment.payer_token_final,
            address_final=payment.address_final,
            location_final=payment.location_final,
            due_date=payment.due_date,
            payment_bank=payment.payment_bank,
            payment_swift=payment.payment_swift,
            **values,
        )
    else:
        # update(): sense senyals, que tornarien a tractar la factura i el compromís
        Payment.objects.filter(pk=new_payment.pk).update(**{
            ('status_id' if field == 'status' else field): (value.id if field == 'status' else value)
            for field, value in values.items()
        })
        new_payment.refresh_from_db()
    # Registre d'estat i moviment de cobrament (com fa el cobrament manual): el moviment mira l'estat
    # anterior del rebut, per això es mira amb l'estat previ (pendent) i es deixa després pagat.
    pending_token = ConfigProject.objects.filter(token='payment_status_pending_token').values_list('value', flat=True).first()
    pending_status = PaymentStatus.objects.filter(token=pending_token).first() if pending_token else None
    if pending_status is not None:
        new_payment.status = pending_status
        log_payment_status(new_payment, paid_status, user, payment_date, type_token)
        generate_payment_movement(new_payment, paid_status, payment_date, type_token, new_payment.payment_bank, user)
    new_payment.status = paid_status
    return new_payment
