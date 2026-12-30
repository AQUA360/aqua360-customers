"""Bloqueig de factures per a la gestió d'impagats.

Una factura que ja es gestiona per una altra via (acord de pagament, reclamació o
gestió externa) es bloqueja perquè no entri a cap gestió d'impagats ni generi
recàrrecs. Els processos que hi afegeixen factures ho comproven al servidor.
"""
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from billing.models import Invoice
from claimrequest.utils.claim_invoice_exclusion_service import (
    exclude_invoice_from_open_claims, invoice_open_claims,
)


def invoices_open_claims(invoices):
    """Gestions d'impagats obertes on és alguna de les factures, per avisar abans de bloquejar-les."""
    result = []
    for invoice in invoices:
        if invoice.is_unpaid_blocked:
            continue
        for claim in invoice_open_claims(invoice):
            result.append({
                'invoice_id': invoice.id,
                'invoice': invoice.serie_final or invoice.token,
                'id': claim['id'],
                'token': claim['token'],
                'name': claim['name'],
                'has_expenses': claim['has_expenses'],
            })
    return result


def block_invoices(invoices, user, reason=None):
    """Bloqueja les factures i les treu de les gestions obertes. Retorna quantes en bloqueja.

    Les que ja ho estaven conserven l'usuari, la data i el motiu del primer bloqueig.
    """
    with transaction.atomic():
        to_block = list(Invoice.objects.select_for_update(of=('self',)).filter(
            id__in=[invoice.id for invoice in invoices], is_unpaid_blocked=False,
        ).order_by('id'))
        # update() i no save(): el bloqueig no ha de disparar els automatismes de la factura
        Invoice.objects.filter(id__in=[invoice.id for invoice in to_block]).update(
            is_unpaid_blocked=True,
            unpaid_block_reason=reason or None,
            unpaid_blocked_by=user,
            unpaid_blocked_at=timezone.now(),
            updated_at=timezone.now(),
        )
        for invoice in to_block:
            observation = _("Invoice %(invoice)s blocked for unpaid management") % {
                'invoice': invoice.serie_final or invoice.token,
            }
            exclude_invoice_from_open_claims(invoice, user, observation)
    return len(to_block)


def unblock_invoices(invoices):
    """Desbloqueja les factures. No les torna a les gestions d'on s'havien tret."""
    return Invoice.objects.filter(
        id__in=[invoice.id for invoice in invoices], is_unpaid_blocked=True,
    ).update(
        is_unpaid_blocked=False,
        unpaid_block_reason=None,
        unpaid_blocked_by=None,
        unpaid_blocked_at=None,
        updated_at=timezone.now(),
    )
