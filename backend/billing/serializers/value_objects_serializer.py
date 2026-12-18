from rest_framework import serializers
from django_filters import rest_framework as filters
from ..models import *

class InvoiceTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = InvoiceType
        fields = '__all__'

class InvoiceCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = InvoiceCategory
        fields = '__all__'

class InvoiceSerieSerializer(serializers.ModelSerializer):
    class Meta:
        model = InvoiceSerie
        fields = '__all__'

    def validate_number_format(self, value):
        from billing.utils.invoice_number_format import InvoiceNumberFormatError, error_code, validate_number_format
        if value in (None, ''):
            return None
        try:
            validate_number_format(value)
        except InvoiceNumberFormatError as error:
            raise serializers.ValidationError(error_code(error))
        return value

    def validate_token(self, value):
        # El token és el prefix del número de factura (`FDF/202612/000001`): ha de ser
        # únic (es busca per token) i no pot portar el separador.
        value = (value or '').strip()
        if not value:
            raise serializers.ValidationError('El token de la sèrie és obligatori.')
        if '/' in value or any(char.isspace() for char in value):
            raise serializers.ValidationError('El token no pot contenir «/» ni espais.')
        duplicated = InvoiceSerie.objects.filter(token=value)
        if self.instance is not None:
            duplicated = duplicated.exclude(pk=self.instance.pk)
        if duplicated.exists():
            raise serializers.ValidationError('Ja hi ha una sèrie amb aquest token.')
        return value

class InvoiceSerieRuleSerializer(serializers.ModelSerializer):
    serie_token = serializers.CharField(source='serie.token', read_only=True)
    serie_name = serializers.CharField(source='serie.name', read_only=True)
    origin_name = serializers.CharField(source='origin.name', read_only=True, default=None)
    invoice_type_name = serializers.CharField(source='invoice_type.name', read_only=True, default=None)
    product_name = serializers.CharField(source='product.name', read_only=True, default=None)

    class Meta:
        model = InvoiceSerieRule
        fields = '__all__'

    def validate(self, attrs):
        def value(name):
            if name in attrs:
                return attrs[name]
            return getattr(self.instance, name, None) if self.instance else None

        # Sense cap criteri la regla encaixaria amb totes les factures: per a això hi ha
        # la sèrie ordinària configurada, no una regla.
        if not any(value(name) for name in ('origin', 'invoice_type', 'business_kind', 'product')):
            raise serializers.ValidationError(
                'Cal informar almenys un criteri (origen, tipus de factura, tipus de negoci o producte).'
            )
        return attrs


class InvoiceSerieRuleLogSerializer(serializers.ModelSerializer):
    user_name = serializers.SerializerMethodField()
    action_label = serializers.CharField(source='get_action_display', read_only=True)

    class Meta:
        model = InvoiceSerieRuleLog
        fields = '__all__'
        read_only_fields = [field.name for field in InvoiceSerieRuleLog._meta.fields]

    def get_user_name(self, obj):
        if not obj.user_id:
            return None
        return obj.user.get_full_name() or obj.user.get_username()


class InvoiceSequenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = InvoiceSequence
        fields = '__all__'
    
class PaymentStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentStatus
        fields = '__all__'
class PaymentStatusMinimalSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentStatus
        fields = [
            'id', 'token', 'name', 'color'
            ]
        
class InvoiceStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = InvoiceStatus
        fields = '__all__'
class InvoiceWarningSerializer(serializers.ModelSerializer):
    class Meta:
        model = InvoiceWarning
        fields = '__all__'
        
class RejectMotiveSerializer(serializers.ModelSerializer):
    class Meta:
        model = RejectMotive
        fields = '__all__'
        
class RejectMotiveTypeSerializer(serializers.ModelSerializer):
    
    rejects = RejectMotiveSerializer(many=True, read_only=True)
    
    class Meta:
        model = RejectMotiveType
        fields = '__all__'

class InvoiceClassSerializer(serializers.ModelSerializer):
    class Meta:
        model = InvoiceClass
        fields = '__all__'

class ReadingAlertSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReadingAlert
        fields = '__all__'

class CommitmentDepositStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = CommitmentDepositStatus
        fields = '__all__'

class PaymentCommitmentStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentCommitmentStatus
        fields = '__all__'

class PaymentRemittanceStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentRemittanceStatus
        fields = '__all__'

class InvoiceSuppressionReasonSerializer(serializers.ModelSerializer):
    class Meta:
        model = InvoiceSuppressionReason
        fields = '__all__'

class RemoteReadingAlertSerializer(serializers.ModelSerializer):
    class Meta:
        model = RemoteReadingAlert
        fields = '__all__'

class BankRNDDocumentSerializer(serializers.ModelSerializer):
    class Meta:
        model = BankRNDDocument
        fields = '__all__'
    
class JoinedPaymentStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = JoinedPaymentStatus
        fields = '__all__'
