from django_filters import rest_framework as filters
from ..models import PaymentCommitment
from ..utils.commitment_deposit_service import get_requestable_quotas
from django.db.models import Q


class PaymentCommitmentFilter(filters.FilterSet):
    search = filters.CharFilter(method='filter_search')
    deposit = filters.CharFilter(field_name='commitment_deposit__id', lookup_expr='exact')
    is_guide = filters.BooleanFilter(field_name='is_guide', label='is_guide')
    status_tokens = filters.CharFilter(method='filter_status_tokens')
    requestable = filters.BooleanFilter(method='filter_requestable')

    class Meta:
        model = PaymentCommitment
        fields = ['search', 'deposit', 'is_guide', 'status_tokens', 'requestable']

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(token__icontains=value) |
            Q(invoices__token__icontains=value)
        )
    
    def filter_status_tokens(self, queryset, name, value):
        if value:
            status_tokens = value.split(',')
            return queryset.filter(status__token__in=status_tokens)
        return queryset

    def filter_requestable(self, queryset, name, value):
        return get_requestable_quotas(queryset) if value else queryset