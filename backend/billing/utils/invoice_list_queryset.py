"""
Optimized queryset for InvoiceViewSet list (InvoiceMinimalSerializer).
"""
from functools import lru_cache

from django.db.models import Case, OuterRef, Prefetch, Subquery, When

from billing.models import Invoice, Payment, Reading
from coredata.models import ConfigProject


@lru_cache(maxsize=1)
def invoice_list_config_tokens():
    return {
        'paid': ConfigProject.objects.get(token='invoice_status_paid_token').value,
        'payoff': ConfigProject.objects.get(token='invoice_status_payoff_token').value,
        'budget': ConfigProject.objects.get(token='invoice_type_budget_token').value,
        'invoice': ConfigProject.objects.get(token='invoice_type_invoice_token').value,
        'vulnerable': ConfigProject.objects.get(token='debt_vulnerable_token').value,
        # Estats d'un cobrament que s'ha fet efectiu (pagat, amb saldo o compensat)
        'payment_done': frozenset(ConfigProject.objects.filter(token__in=[
            'payment_status_paid_token', 'payment_status_piggy_token', 'payment_status_payoff_token',
        ]).exclude(value__isnull=True).exclude(value='').values_list('value', flat=True)),
    }


def invoice_paid_date(invoice, payments, tokens):
    """Data de pagament d'una factura pagada: la del darrer cobrament efectiu.

    No compten els cobraments inactius, retornats ni anul·lats, perquè una factura retornada i
    cobrada després tingui la data del cobrament que l'ha deixat pagada.
    """
    if not (invoice.status_id and invoice.status.token in (tokens['paid'], tokens['payoff'])):
        return None
    dates = [
        payment.payment_date for payment in payments
        if payment.is_active and payment.payment_date and payment.status_id
        and payment.status.token in tokens['payment_done']
    ]
    return max(dates, default=None)


def invoice_paid_date_subquery():
    """La mateixa data que `invoice_paid_date`, per anotar-la en una consulta de factures."""
    tokens = invoice_list_config_tokens()
    paid_date = Subquery(
        Payment.objects.filter(
            invoice_id=OuterRef('pk'), is_active=True, payment_date__isnull=False,
            status__token__in=tokens['payment_done'],
        ).order_by('-payment_date').values('payment_date')[:1]
    )
    return Case(
        When(status__token__in=[tokens['paid'], tokens['payoff']], then=paid_date),
        default=None,
    )


def invoice_list_queryset():
    return (
        Invoice.objects.filter(is_active=True)
        .select_related(
            'status',
            'type',
            'origin',
            'exploitation',
            'contract',
            'contract__piggy_bank',
            'contract__debt_management',
            'contract_request',
            'contract_request__person',
            'contract_request__person__piggy_bank',
            'contract_termination',
            'contract_termination__contract',
            'connection_request',
            'connection_request__person',
            'connection_request__person__piggy_bank',
        )
        .prefetch_related(
            Prefetch(
                'payments',
                queryset=Payment.objects.select_related('status').only(
                    'id', 'invoice_id', 'payment_date', 'is_excluded', 'is_active', 'status_id',
                    'status__token',
                ).order_by('payment_date'),
            ),
            Prefetch(
                'readings',
                queryset=Reading.objects.only(
                    'id', 'reading_date'
                ).order_by('-reading_date'),
            ),
        )
        .order_by('-issue_date', '-created_at', 'status__position')
    )
