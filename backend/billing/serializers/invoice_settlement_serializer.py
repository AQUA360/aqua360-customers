from rest_framework import serializers

from billing.models import Invoice, InvoiceSettlement


class InvoiceSettlementInvoiceSerializer(serializers.ModelSerializer):
    company_name = serializers.CharField(source='company.name', read_only=True, default=None)

    class Meta:
        model = Invoice
        fields = ['id', 'token', 'serie_final', 'company_name', 'total_final', 'left_to_pay']


class InvoiceSettlementSerializer(serializers.ModelSerializer):
    contract_token = serializers.CharField(source='contract.token', read_only=True, default=None)
    billing_name = serializers.CharField(source='billing.name', read_only=True, default=None)
    status_name = serializers.CharField(source='status.name', read_only=True, default=None)
    status_color = serializers.CharField(source='status.color', read_only=True, default=None)
    # La vista les carrega ja filtrades (només les actives)
    invoices = InvoiceSettlementInvoiceSerializer(source='active_invoices', many=True, read_only=True)

    class Meta:
        model = InvoiceSettlement
        fields = [
            'id', 'token', 'serie_final', 'issue_date', 'due_date',
            'billing_period_year', 'billing_period_month',
            'customer_final', 'customer_token_final', 'payer_final', 'address_final',
            'subtotal_final', 'total_final', 'left_to_pay',
            'payment_type_final', 'payment_iban_final',
            'contract', 'contract_token', 'billing', 'billing_name',
            'status', 'status_name', 'status_color',
            'is_confirmed', 'is_sent', 'invoices',
        ]
