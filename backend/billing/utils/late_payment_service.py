from decimal import Decimal

from billing.models import Payment, PaymentStatus
from coredata.models import ConfigProject

CENT = Decimal('0.01')


def split_late_payment_surcharge(payment, paid_amount, payment_date, payment_type_name=None, payment_type_token=None):
    """
    Cobrament amb el segon codi de barres (import amb recàrrec): el rebut original (import sense
    recàrrec) ja s'ha marcat com a pagat i el recàrrec queda en un segon rebut, també pagat.
    Només actua si l'import cobrat és exactament el late_payment_amount de la factura i el rebut
    és l'únic de la factura per cobrar. Retorna el rebut del recàrrec creat, o None si no escau.
    Idempotent: si el rebut del recàrrec ja existeix, no en crea un altre.
    """
    invoice = payment.invoice
    if not invoice or paid_amount is None or not invoice.late_payment_amount or payment.amount is None:
        return None
    paid = Decimal(str(paid_amount)).quantize(CENT)
    if paid != Decimal(str(invoice.late_payment_amount)).quantize(CENT):
        return None
    surcharge = paid - Decimal(str(payment.amount)).quantize(CENT)
    if surcharge <= 0:
        return None
    token = f"{payment.token}R" if payment.token else None
    if token and Payment.objects.filter(token=token).exists():
        return None
    paid_token = ConfigProject.objects.filter(token='payment_status_paid_token').values_list('value', flat=True).first()
    paid_status = PaymentStatus.objects.filter(token=paid_token).first() if paid_token else None
    if paid_status is None:
        return None
    return Payment.objects.create(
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
        amount=surcharge,
        due_date=payment.due_date,
        status=paid_status,
        payment_type=payment_type_name or payment.payment_type,
        payment_type_token=payment_type_token or payment.payment_type_token,
        payment_bank=payment.payment_bank,
        payment_swift=payment.payment_swift,
        payment_date=payment_date,
        paid_at=payment_date,
    )
