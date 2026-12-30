"""Factures vinculades a les lectures d'un lot que es vol revertir.

`Invoice.type_final` només distingeix factura de pressupost: una pre-factura també és
factura, i el que la distingeix és l'estat (pendent).
"""
from billing.models import BillingQueue, BillingStatus, Invoice
from billing.views.exclude_invoice_view import _delete_pre_invoice
from coredata.models import ConfigProject


def _pending_invoice_token():
    return ConfigProject.objects.get(token='invoice_status_pending_token').value


def final_invoiced_reading_ids(reading_batch):
    """Lectures del lot amb una factura que ja ha passat de pre-factura."""
    final_invoices = Invoice.objects.filter(type_final='F').exclude(status__token=_pending_invoice_token())
    return list(
        reading_batch.readings.filter(invoices__in=final_invoices).distinct().values_list('id', flat=True)
    )


def pre_invoices_to_delete(reading_batch):
    """Pre-factures que s'han d'esborrar en revertir el lot, i les seves facturacions.

    La facturació torna al pas anterior a la pre-factura, així que s'esborren totes les
    seves pre-factures, no només les que tenen lectures del lot.
    """
    pre_invoices = Invoice.objects.filter(type_final='F', status__token=_pending_invoice_token())
    linked = pre_invoices.filter(readings__batch=reading_batch).distinct()
    billings = {invoice.billing for invoice in linked.select_related('billing') if invoice.billing}
    ids = set(linked.values_list('id', flat=True))
    ids.update(pre_invoices.filter(billing__in=billings).values_list('id', flat=True))
    return Invoice.objects.filter(id__in=ids), sorted(billings, key=lambda billing: billing.id)


def has_billing_in_progress(billings):
    return BillingQueue.objects.filter(billing__in=billings, status__in=['pending', 'running']).exists()


def returns_to_start(billing):
    """La facturació torna a «Pendent» si no li queda cap factura ja confirmada."""
    return not billing.invoices.filter(type_final='F').exclude(status__token=_pending_invoice_token()).exists()


def delete_pre_invoices(pre_invoices, billings):
    for invoice_id in list(pre_invoices.values_list('id', flat=True)):
        # Es rellegeix: esborrar-ne una en pot haver eliminat d'altres
        invoice = Invoice.objects.filter(id=invoice_id).first()
        if invoice:
            _delete_pre_invoice(invoice)
    default_status = BillingStatus.objects.get(is_default=True)
    for billing in billings:
        if returns_to_start(billing):
            billing.status = default_status
            billing.task_id = ""
            billing.save(update_fields=['status', 'task_id', 'updated_at'])
