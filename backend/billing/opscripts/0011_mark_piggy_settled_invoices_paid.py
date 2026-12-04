"""Mark confirmed/expired invoices as paid when their only payment is piggy.

Saving a negative amount to the piggy bank set the payment to
payment_status_piggy_token but left some invoices in confirmed/expired.
Find those cases (exactly one active payment, in piggy status) and set the
invoice to paid.
"""
from django.core.management.color import color_style
from django.db.models import Count, Q

from billing.models import Invoice, InvoiceStatus
from billing.utils.payment_service import (
    disconnect_payment_signals,
    log_invoice_status,
    reconnect_payment_signals,
)
from contract.models import PaymentType
from coredata.models import ConfigProject

style = color_style()


def run():
    try:
        paid_invoice_token = ConfigProject.objects.get(token='invoice_status_paid_token').value
        confirmed_token = ConfigProject.objects.get(token='invoice_status_confirmed_token').value
        expired_token = ConfigProject.objects.get(token='invoice_status_expired_token').value
        piggy_token = ConfigProject.objects.get(token='payment_status_piggy_token').value
    except ConfigProject.DoesNotExist:
        return

    try:
        paid_status = InvoiceStatus.objects.get(token=paid_invoice_token)
    except InvoiceStatus.DoesNotExist:
        return

    try:
        balance_type = PaymentType.objects.get(token='BALANCE')
    except PaymentType.DoesNotExist:
        balance_type = None

    invoices = (
        Invoice.objects.filter(
            is_active=True,
            status__token__in=[confirmed_token, expired_token],
        )
        .annotate(
            payment_count=Count(
                'payments',
                filter=Q(payments__is_active=True),
                distinct=True,
            ),
            piggy_payment_count=Count(
                'payments',
                filter=Q(payments__is_active=True, payments__status__token=piggy_token),
                distinct=True,
            ),
        )
        .filter(payment_count=1, piggy_payment_count=1)
    )

    updated = 0
    disconnect_payment_signals()
    try:
        for invoice in invoices.iterator():
            log_invoice_status(invoice, paid_status, None)
            invoice.status = paid_status
            update_fields = ['status']
            if balance_type:
                invoice.payment_type_final = balance_type.name
                invoice.payment_type_token_final = balance_type.token
                update_fields.extend(['payment_type_final', 'payment_type_token_final'])
            invoice.save(update_fields=update_fields)
            updated += 1
    finally:
        reconnect_payment_signals()

    print(style.SUCCESS(
        f"Marked {updated} confirmed/expired invoices with a single piggy payment as paid"
    ))
