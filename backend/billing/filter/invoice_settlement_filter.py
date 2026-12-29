from django.db.models import Q
from django_filters import rest_framework as filters

from billing.models import InvoiceSettlement


class InvoiceSettlementFilter(filters.FilterSet):
    search = filters.CharFilter(method='filter_search')
    billing = filters.NumberFilter(field_name='billing_id')
    contract = filters.NumberFilter(field_name='contract_id')
    status = filters.CharFilter(method='filter_status')
    start_issue_date = filters.DateFilter(field_name='issue_date', lookup_expr='gte')
    end_issue_date = filters.DateFilter(field_name='issue_date', lookup_expr='lte')

    class Meta:
        model = InvoiceSettlement
        fields = []

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(serie_final__icontains=value)
            | Q(customer_final__icontains=value)
            | Q(customer_token_final__icontains=value)
            | Q(contract__token__icontains=value)
            # Pel número de qualsevol de les seves factures
            | Q(invoices__serie_final__icontains=value)
        ).distinct()

    def filter_status(self, queryset, name, value):
        return queryset.filter(status_id__in=[v for v in value.split(',') if v.isdigit()])
