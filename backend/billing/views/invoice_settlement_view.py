from django.db.models import Prefetch
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response

from billing.filter.invoice_settlement_filter import InvoiceSettlementFilter
from billing.models import Billing, Invoice, InvoiceSettlement
from billing.serializers.invoice_settlement_serializer import InvoiceSettlementSerializer
from billing.utils.invoice_settlement_service import is_invoice_settlement_enabled


class CanViewInvoices(BasePermission):
    """Una liquidació és una agrupació de factures: la veu qui pot veure factures, i
    només amb el ConfigProject `invoice_settlement_enabled` activat."""

    def has_permission(self, request, view):
        return request.user.has_perm('billing.view_invoice') and is_invoice_settlement_enabled()


class InvoiceSettlementViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = InvoiceSettlement.objects.filter(is_active=True)
    serializer_class = InvoiceSettlementSerializer
    permission_classes = [IsAuthenticated, CanViewInvoices]
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = InvoiceSettlementFilter
    ordering_fields = [
        'serie_final', 'issue_date', 'due_date', 'customer_token_final', 'total_final', 'left_to_pay',
    ]
    ordering = ['-issue_date', '-created_at']

    def get_queryset(self):
        return super().get_queryset().select_related('contract', 'billing', 'status').prefetch_related(
            Prefetch(
                'invoices',
                queryset=Invoice.objects.filter(is_active=True).select_related('company').order_by('id'),
                to_attr='active_invoices',
            )
        )

    @action(detail=False, methods=['get'])
    def billings(self, request):
        """Les facturacions que tenen liquidacions, per al filtre de la llista."""
        billing_ids = InvoiceSettlement.objects.filter(is_active=True).values('billing_id')
        return Response(list(
            Billing.objects.filter(id__in=billing_ids).order_by('-created_at').values('id', 'name')
        ))
