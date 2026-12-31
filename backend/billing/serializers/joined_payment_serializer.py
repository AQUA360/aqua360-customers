from billing.utils.commitment_deposit_resolvers import get_deposit_exploitation
from django.db import transaction
from rest_framework import serializers
from django_filters import rest_framework as filters

from auth.serializers import UserMinimalSerializer
from billing.utils.joined_payment_service import generate_joined_payment_id, mark_payments_as_paid, register_joined_payment_log
from billing.utils.commitment_deposit_service import (
    get_configured_status, get_configured_token, lock_quota_receipts, locked_quota_receipts)
from billing.utils.commitment_return_service import CommitmentReturnConflict
from billing.utils.payment_remittance_lock_service import cancelled_quota_receipts
from claimrequest.serializers.claim_request_list_serializer import ClaimRequestListSerializer
from contract.models import Contract, PaymentType
from contract.serializers.contract_serializer import ContractMinimalSerializer
from coredata.models import ConfigProject, Person
from coredata.serializers import PersonMinimalSerializer
from billing.serializers.payment_serializer import PaymentListSerializer
from billing.serializers.value_objects_serializer import JoinedPaymentStatusSerializer
from ..models import ( JoinedPayment, JoinedPaymentObservation, JoinedPaymentStatus, Payment, PaymentStatus )
from django.utils.translation import gettext as _

class JoinedPaymentObservationSerializer(serializers.ModelSerializer):
    user = UserMinimalSerializer(required=False, allow_null=True)
    
    class Meta:
        model = JoinedPaymentObservation
        fields = '__all__'

class JoinedPaymentSerializer(serializers.ModelSerializer):
    status = JoinedPaymentStatusSerializer(read_only=True, required=False, allow_null=True)
    person = PersonMinimalSerializer(read_only=True, required=False, allow_null=True)
    contract = ContractMinimalSerializer(read_only=True, required=False, allow_null=True)
    payments = PaymentListSerializer(many=True, read_only=True, required=False, allow_null=True)
    claim_request = ClaimRequestListSerializer(read_only=True, required=False, allow_null=True)
    
    class Meta:
        model = JoinedPayment
        fields = '__all__'
    
    def get_supply_point(self, obj):
        from service.serializers.supply_point_serializer import SupplyPointMinimalSerializer
        return SupplyPointMinimalSerializer(obj.supply_point).data

def _reject_cancelled_quota_receipts(payments):
    """Un cobrament agrupat no pot incloure ni cobrar rebuts de quota anul·lats. Cal cridar-ho amb els
    rebuts bloquejats."""
    ids = [payment.pk for payment in payments]
    if cancelled_quota_receipts(Payment.objects.filter(pk__in=ids)).exists():
        raise CommitmentReturnConflict(_("A joined payment cannot include cancelled commitment receipts."))


class JoinedPaymentSaveSerializer(serializers.ModelSerializer):
    
    contract_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    person_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    payments_data = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    payment_method_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    due_date = serializers.DateField(write_only=True, required=False, allow_null=True)
    payment_date = serializers.DateField(write_only=True, required=False, allow_null=True)
    status_token = serializers.CharField(write_only=True, required=False, allow_null=True)
    
    
    class Meta:
        model = JoinedPayment
        fields = '__all__'
        
    @transaction.atomic
    def create(self, validated_data):
        contract_id = validated_data.pop('contract_id', None)
        person_id = validated_data.pop('person_id', None)
        payments_data = validated_data.pop('payments_data', None)
        payment_method_id = validated_data.pop('payment_method_id', None)
        
        person_ins = None
        exploitation = None
        
        if contract_id:
            contract = Contract.objects.get(id=contract_id)
            exploitation = contract.supply_point_default.connection.exploitation
            person_ins = contract.holder
            validated_data['contract'] = contract
            validated_data['person'] = contract.holder
        if person_id:
            person = Person.objects.get(id=person_id)
            person_ins = person
            validated_data['person'] = person
        
        if person_ins:
            validated_data['customer_final'] = f"{person_ins.name} {person_ins.surname if person_ins.surname else ''}"
            validated_data['customer_token_final'] = person_ins.token
        
        if payment_method_id:
            payment_method = PaymentType.objects.get(id=payment_method_id)
            validated_data['payment_type'] = payment_method
            validated_data['payment_type_name'] = payment_method.name
            validated_data['payment_type_token'] = payment_method.token
        
        if payments_data:
            payments = Payment.objects.filter(id__in=payments_data)
            if not exploitation:
                if any(payment.invoice for payment in payments):
                    exploitation = payments.filter(invoice__isnull=False).first().invoice.exploitation
                elif any(payment.commitment_deposit for payment in payments):
                    exploitation = get_deposit_exploitation(payments.filter(commitment_deposit__isnull=False).first().commitment_deposit)
                elif any(payment.contract for payment in payments):
                    exploitation = payments.filter(contract__isnull=False).first().contract.supply_point_default.connection.exploitation
            validated_data['payments'] = payments
            validated_data['total_final'] = sum(payment.amount for payment in payments)
        
        payments = validated_data.get('payments') or []
        lock_quota_receipts([payment.pk for payment in payments])
        _reject_cancelled_quota_receipts(payments)
        validated_data['status'] = JoinedPaymentStatus.objects.get(is_default=True)
            
            
        number = generate_joined_payment_id('05', exploitation_token=exploitation.token if exploitation else '0')
        validated_data['token'] = number
        validated_data['number'] = number
        object = super().create(validated_data)
        
        register_joined_payment_log(object, None, object.status, _("Joined payment created"), self.context['request'].user)
        
        return object
    
    def update(self, instance, validated_data):
        ids = [payment.pk for payment in [*instance.payments.all(), *validated_data.get('payments', [])]]
        # Amb rebuts de quota, comprovar i cobrar van a la mateixa transacció, amb ells bloquejats
        with locked_quota_receipts(ids) as locked:
            if locked:
                instance.refresh_from_db()
            return self._update(instance, validated_data)

    def _update(self, instance, validated_data):
        status_token = validated_data.pop('status_token', None)
        # Acció d'escriptura: si falta la configuració, 400 abans de desar res (no es pot decidir si cal marcar com a pagats)
        status_paid_token = get_configured_token("joined_payment_status_paid_token") if status_token else None
        if status_token and status_token == status_paid_token:
            # mark_payments_as_paid també necessita l'estat de pagament pagat: es valida abans del log i de desar res
            get_configured_status(PaymentStatus, 'payment_status_paid_token')
        payment_method_id = validated_data.pop('payment_method_id', None)
        user = self.context['request'].user
        # Abans del log i de desar res: ni cobrar ni afegir rebuts de quota anul·lats
        new_status_obj = validated_data.get('status')
        marks_paid = (status_token and status_token == status_paid_token) or bool(
            new_status_obj and ConfigProject.objects.filter(
                token='joined_payment_status_paid_token', value=new_status_obj.token).exists())
        if marks_paid:
            # El que es cobra són els rebuts que ja té
            _reject_cancelled_quota_receipts(instance.payments.all())
        _reject_cancelled_quota_receipts(validated_data.get('payments', []))
        
        if payment_method_id:
            payment_method = PaymentType.objects.get(id=payment_method_id)
            validated_data['payment_type'] = payment_method
            validated_data['payment_type_name'] = payment_method.name
            validated_data['payment_type_token'] = payment_method.token
        
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        
        if status_token:
            new_status = JoinedPaymentStatus.objects.get(token=status_token)
            
            register_joined_payment_log(instance, instance.status, new_status, None, user)
            instance.status = new_status
            if new_status.token == status_paid_token:
                mark_payments_as_paid(instance, user)
        
        instance.save()
        
        return super().update(instance, validated_data)

class JoinedPaymentListSerializer(serializers.ModelSerializer):
    status_name = serializers.CharField(source='status.name', read_only=True)
    status_color = serializers.CharField(source='status.color', read_only=True)
    
    class Meta:
        model = JoinedPayment
        fields = [
            'id', 'token', 'customer_final', 'customer_token_final', 
            'status_name', 'status_color', 'total_final',
            'due_date', 'created_at', 'payment_date', 'payment_type_name'
            ]
    def to_representation(self, instance):
        representation = super().to_representation(instance)
        return representation

