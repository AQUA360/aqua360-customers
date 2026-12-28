"""Liquidació de facturació (`InvoiceSettlement`): numeració i imports."""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from billing.models import InvoiceSequence, InvoiceSettlement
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
