"""Liquidació de facturació (`InvoiceSettlement`): separació de factures per empresa,
numeració i imports. Tot queda sense efecte si `invoice_settlement_enabled` no és 'true'."""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from billing.models import Invoice, InvoiceLineItem, InvoiceSequence, InvoiceSettlement, Payment
from coredata.models import ConfigProject

CONFIG_TOKEN = 'invoice_settlement_enabled'
SEQUENCE_PREFIX = 'SETTLEMENT/'


def is_invoice_settlement_enabled():
    value = ConfigProject.objects.filter(token=CONFIG_TOKEN).values_list('value', flat=True).first()
    return str(value or '').strip().lower() == 'true'


def assign_settlement_number(settlement):
    """Posa el codi AAAA/T/NNNNN segons la data d'emissió (o avui). El correlatiu
    torna a començar cada trimestre. No canvia un codi ja assignat."""
    with transaction.atomic():
        locked = InvoiceSettlement.objects.select_for_update().get(pk=settlement.pk)
        if not locked.serie_final:
            date = locked.issue_date or timezone.localdate()
            period = f"{date.year}/{(date.month - 1) // 3 + 1}"
            InvoiceSequence.objects.get_or_create(prefix=SEQUENCE_PREFIX + period)
            sequence = InvoiceSequence.objects.select_for_update().get(prefix=SEQUENCE_PREFIX + period)
            sequence.last_number += 1
            sequence.save(update_fields=['last_number'])
            locked.serie_final = f"{period}/{sequence.last_number:05d}"
            locked.save(update_fields=['serie_final', 'updated_at'])
    settlement.serie_final = locked.serie_final
    return settlement.serie_final


def recalculate_settlement_totals(settlement):
    """Imports de la liquidació: la suma de les seves factures actives."""
    totals = settlement.invoices.filter(is_active=True).aggregate(
        subtotal=Sum('subtotal_final'), total=Sum('total_final'), left=Sum('left_to_pay'),
    )
    settlement.subtotal_final = totals['subtotal'] or Decimal('0')
    settlement.total_final = totals['total'] or Decimal('0')
    settlement.left_to_pay = totals['left'] or Decimal('0')
    settlement.save(update_fields=['subtotal_final', 'total_final', 'left_to_pay', 'updated_at'])
    return settlement


# Camps que la factura separada no hereta. El consum es queda només a la principal
# perquè els informes, que el sumen per factura, no el comptin dues vegades.
_NOT_COPIED = ('created_at', 'updated_at', 'invoice_file', 'invoice_file_template')

# Dades que la liquidació pren de la factura principal
_FROM_INVOICE = (
    'exploitation', 'billing', 'contract', 'person', 'status', 'issue_date', 'due_date',
    'billing_period_year', 'billing_period_month', 'billing_period_days',
    'customer_final', 'customer_token_final', 'payer_final', 'payer_token_final',
    'address_final', 'postal_code_final', 'city_final', 'province_final', 'country_final',
    'payment_type', 'payment_bank', 'payment_company_bank', 'payment_type_final',
    'payment_type_token_final', 'payment_bank_final', 'payment_swift_final',
)


def _separate_lines(invoice):
    """Les línies que van a part: {empresa amb facturació separada: [línies]} i la resta."""
    separate, rest = {}, []
    for line in invoice.line_items.select_related('product__company'):
        company = line.product.company if line.product_id else None
        if company and company.separate_invoicing:
            separate.setdefault(company, []).append(line)
        else:
            rest.append(line)
    return separate, rest


def _set_totals(invoice, balance):
    """Imports d'una pre-factura separada. `balance` és el saldo de cartera que encara
    no s'ha descomptat en una altra factura de la mateixa liquidació."""
    from billing.utils.invoice_service import balance_line_taxes, check_piggy_bank, get_totals

    balance_line_taxes(invoice)
    subtotal, _taxes, _bases, total = get_totals(invoice)
    paid = min(Decimal(str(check_piggy_bank(invoice, total))), balance)
    paid = max(paid, Decimal('0'))
    # Decimal també en memòria: qui separa pot confirmar la factura tot seguit
    invoice.subtotal_final = Decimal(str(subtotal))
    invoice.total_final = Decimal(str(total))
    invoice.left_to_pay = invoice.total_final - paid
    invoice.save()
    return balance - paid


def _copy_invoice(invoice, company):
    from billing.utils.invoice_service import generate_invoice_id

    data = {
        field.attname: getattr(invoice, field.attname)
        for field in Invoice._meta.concrete_fields
        if not field.primary_key and field.name not in _NOT_COPIED
    }
    number = generate_invoice_id(
        exploitation_token=invoice.exploitation.token if invoice.exploitation else '0'
    )
    data.update(token=number, number=number, company_id=company.id, is_consumption_copy=True,
                serie_final=f"{invoice.serie_token_final}/PROV/{number}")
    copy = Invoice.objects.create(**data)
    copy.serie_final = f"{copy.serie_token_final}/{copy.id}"
    copy.save(update_fields=['serie_final'])
    copy.readings.set(invoice.readings.all())
    return copy


def create_settlement(invoice):
    """Separa una pre-factura acabada de generar per les empreses amb facturació separada
    i l'agrupa en una liquidació (també quan queda una sola factura)."""
    if invoice.settlement_id or not is_invoice_settlement_enabled():
        return None

    with transaction.atomic():
        settlement = InvoiceSettlement.objects.create(
            **{name: getattr(invoice, name) for name in _FROM_INVOICE}
        )
        invoice.settlement = settlement

        separate, rest = _separate_lines(invoice)
        if separate and not rest:
            # Tot és d'empreses a part: la factura original es queda amb la primera
            first = next(iter(separate))
            separate.pop(first)
            invoice.company = first
        elif invoice.company and invoice.company.separate_invoicing:
            # La principal no pot ser d'una empresa que va a part
            other = next((line.product.company for line in rest
                          if line.product_id and line.product.company), None)
            invoice.company = other or invoice.company
        invoice.save()

        copies = []
        for company, lines in separate.items():
            copy = _copy_invoice(invoice, company)
            invoice.line_items.filter(id__in=[line.id for line in lines]).update(invoice=copy)
            copies.append(copy)

        if copies:
            balance = Decimal('0')
            contract = invoice.contract
            if contract and contract.piggy_bank and contract.piggy_bank.amount > 0:
                balance = Decimal(str(contract.piggy_bank.amount))
            for part in [invoice] + copies:
                balance = _set_totals(part, balance)

        refresh_settlement(settlement)
    return settlement


def _siblings(invoice):
    if not invoice.settlement_id:
        return Invoice.objects.none()
    return Invoice.objects.filter(settlement_id=invoice.settlement_id).exclude(id=invoice.id)


def copy_to_siblings(invoice):
    """Avís, exclusió i contractes generals que el procés posa a la factura principal."""
    if not is_invoice_settlement_enabled():
        return
    for sibling in _siblings(invoice):
        sibling.warning = invoice.warning
        sibling.is_excluded = invoice.is_excluded
        sibling.save(update_fields=['warning', 'is_excluded'])
        sibling.general_contracts.set(invoice.general_contracts.all())


def merge_settlement(invoice):
    """Torna totes les línies a `invoice` i esborra les altres factures i la liquidació.
    Es crida abans de recalcular, excloure o esborrar una pre-factura."""
    if not invoice.settlement_id:
        return
    with transaction.atomic():
        siblings = list(_siblings(invoice).select_related('status'))
        pending = ConfigProject.objects.get(token='invoice_status_pending_token').value
        if any(not s.status or s.status.token != pending for s in siblings):
            raise ValueError(f"Invoice {invoice.id} belongs to a settlement with confirmed invoices")
        settlement_id = invoice.settlement_id
        for sibling in siblings:
            sibling.line_items.all().update(invoice=invoice)
        Invoice.objects.filter(id=invoice.id).update(settlement=None, is_consumption_copy=False)
        invoice.settlement = None
        invoice.is_consumption_copy = False
        for sibling in siblings:
            sibling.delete()
        InvoiceSettlement.objects.filter(id=settlement_id).delete()


def siblings(invoice):
    """Les altres factures de la mateixa liquidació, llegides de nou."""
    return list(_siblings(invoice).select_related('status', 'type').order_by('id'))


def settlement_line_items(invoice):
    """Les línies de totes les factures de la liquidació (o les de la factura, si no en té)."""
    if not isinstance(invoice.settlement_id, int):
        return invoice.line_items
    return InvoiceLineItem.objects.filter(invoice__settlement_id=invoice.settlement_id)


def settlement_pending_payments(invoice):
    """Rebuts per cobrar de les altres factures de la liquidació."""
    if not invoice.settlement_id:
        return []
    settled = ConfigProject.objects.filter(token__in=[
        'payment_status_paid_token', 'payment_status_cancelled_token', 'payment_status_payoff_token',
        'payment_status_dropped_token', 'payment_status_piggy_token',
    ]).values_list('value', flat=True)
    return list(Payment.objects.filter(
        invoice__in=_siblings(invoice), is_active=True, is_excluded=False,
    ).exclude(status__token__in=list(settled)).order_by('id'))


def split_refactured(invoice):
    """Una factura que en refà una d'una liquidació es torna a separar, i cada part queda
    lligada a l'original de la seva empresa. Retorna les factures resultants."""
    original = Invoice.objects.filter(
        token=invoice.refactored_token, settlement__isnull=False,
    ).order_by('-id').first() if invoice.refactored_token else None
    settlement = create_settlement(invoice) if original else None
    if not settlement:
        return [invoice]
    originals = dict(original.settlement.invoices.values_list('company_id', 'token'))
    parts = [invoice] + siblings(invoice)
    for part in parts:
        if part.company_id in originals:
            part.refactored_token = originals[part.company_id]
            Invoice.objects.filter(id=part.id).update(refactored_token=part.refactored_token)
    return parts


def siblings_to_return(invoice):
    """Les altres factures de la liquidació que s'han d'abonar amb aquesta."""
    from billing.utils.invoice_suppression_service import invoice_needs_return

    siblings = _siblings(invoice).select_related('status', 'type').order_by('id')
    return [sibling for sibling in siblings if invoice_needs_return(sibling)]


def group_rectifications(rectifications):
    """Liquidació dels abonaments: les rectificatives també van sempre juntes."""
    lead = rectifications[0]
    settlement = InvoiceSettlement.objects.create(**{name: getattr(lead, name) for name in _FROM_INVOICE})
    Invoice.objects.filter(id__in=[r.id for r in rectifications]).update(settlement=settlement)
    for rectification in rectifications:
        rectification.settlement = settlement
    return refresh_settlement(settlement)


def refresh_settlement(settlement):
    """Posa al dia la liquidació segons les seves factures: imports, estat i, quan totes
    tenen número definitiu, la confirmació i el codi."""
    recalculate_settlement_totals(settlement)
    invoices = list(settlement.invoices.filter(is_active=True).select_related('status').order_by('id'))
    if not invoices:
        return settlement
    pre_serie = ConfigProject.objects.filter(token='token_pre_invoice_serie') \
        .values_list('value', flat=True).first()
    confirmed = all(i.serie_token_final and i.serie_token_final != pre_serie for i in invoices)
    lead = next((i for i in invoices if i.left_to_pay), invoices[0])
    settlement.status = lead.status
    settlement.issue_date = lead.issue_date
    settlement.due_date = lead.due_date
    settlement.is_confirmed = confirmed
    settlement.save(update_fields=['status', 'issue_date', 'due_date', 'is_confirmed', 'updated_at'])
    if confirmed and not settlement.serie_final:
        assign_settlement_number(settlement)
    return settlement
