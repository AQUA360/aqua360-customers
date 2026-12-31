from contextlib import nullcontext

from django.db import transaction
from django.utils.translation import gettext as _
from rest_framework import serializers

from billing.models import CommitmentDeposit, Payment, PaymentRemittance, PaymentStatus
from billing.serializers.commitment_deposit_serializer import CommitmentDepositSerializer
from billing.serializers.invoice_serializer import InvoiceMinimalSerializer
from billing.serializers.value_objects_serializer import PaymentStatusSerializer, PaymentStatusMinimalSerializer, RejectMotiveSerializer
from billing.utils.commitment_close_service import commitment_to_liquidate, liquidate_original_payments
from billing.utils.commitment_deposit_service import (
    get_configured_token, lock_receipt_deposits, prepare_quota_release, release_quota, update_deposit)
from billing.utils.commitment_return_service import CommitmentReturnConflict
from billing.utils.payment_remittance_lock_service import quota_receipt_release_blocker
from billing.utils.payment_service import muted_payment_signals
from contract.serializers.contract_minimal_serializer import ContractMinimalSerializer
from coredata.models import ConfigProject
from documentmanager.serializers import DocumentSerializer

class PaymentListSerializer(serializers.ModelSerializer):
    
    status = PaymentStatusSerializer(read_only=True, required=False, allow_null=True)
    invoice = serializers.SerializerMethodField()
    commitment_deposit = serializers.SerializerMethodField()
    reject = RejectMotiveSerializer(read_only=True, required=False, allow_null=True)

    payment_origin = serializers.CharField(read_only=True, required=False, allow_null=True)

    class Meta:
        model = Payment
        fields = ['id', 'token', 'status', 'name', 'due_date', 'amount', 'is_excluded', 'payment_type', 'payment_origin', 'payment_date', 'invoice', 'commitment_deposit', 'reject']
    
    def get_invoice(self, obj):
        if obj.invoice:
            return {
                'id': obj.invoice.id,
                'token': obj.invoice.token,
                'serie_final': obj.invoice.serie_final,
            }
        return None
    
    
    def get_commitment_deposit(self, obj):
        if obj.commitment_deposit:
            return {
                'id': obj.commitment_deposit.id,
                'token': obj.commitment_deposit.token,
            }
        return None

class PaymentSerializer(serializers.ModelSerializer):
    
    invoice = InvoiceMinimalSerializer(read_only=True, required=False, allow_null=True)
    status = PaymentStatusSerializer(read_only=True, required=False, allow_null=True)
    reject = RejectMotiveSerializer(read_only=True, required=False, allow_null=True)
    commitment_deposit = CommitmentDepositSerializer(read_only=True, required=False, allow_null=True)
    document = DocumentSerializer(read_only=True, required=False, allow_null=True)
    contract = ContractMinimalSerializer(read_only=True, required=False, allow_null=True)
    remittances = serializers.SerializerMethodField()
    joined_payments = serializers.SerializerMethodField()
    
    payment_origin = serializers.CharField(read_only=True, required=False, allow_null=True)

    class Meta:
        model = Payment
        fields = '__all__'
        read_only_fields = ['payment_commitment']

    def get_remittances(self, obj):
        remittances = PaymentRemittance.objects.filter(payments=obj).order_by('-created_at')
        rem_data = []
        for remittance in remittances:
            rem_data.append({
                'id': remittance.id,
                'created_at': remittance.created_at,
                'token': remittance.token,
                'sent_at': remittance.sent_at,
                'sent_by': remittance.sent_by.username if remittance.sent_by else None
            })
        return rem_data
    
    def get_joined_payments(self, obj):
        joined_payments = obj.joined_payments.all()
        # Lectura: si falta la configuració no es peta, simplement no es permet canviar
        status_paid_token = ConfigProject.objects.filter(token="joined_payment_status_paid_token").values_list('value', flat=True).first()
        status_cancel_token = ConfigProject.objects.filter(token="joined_payment_status_cancelled_token").values_list('value', flat=True).first()
        joined_data = []
        for joined_payment in joined_payments:
            joined_data.append({
                'id': joined_payment.id,
                'token': joined_payment.token,
                'status_name': joined_payment.status.name,
                'status_color': joined_payment.status.color,
                'payment_type': joined_payment.payment_type.name,
                'payment_date': joined_payment.payment_date,
                'due_date': joined_payment.due_date,
                'total_final': joined_payment.total_final,
                'allow_change': bool(joined_payment.status.token) and joined_payment.status.token in [token for token in (status_paid_token, status_cancel_token) if token]
            })
        return joined_data

class PaymentSaveSerializer(serializers.ModelSerializer):
    
    status_token = serializers.CharField(write_only=True, required=False, allow_null=True)

    class Meta:
        model = Payment
        fields = '__all__'
        # La quota d'origen només l'assigna el servei en sol·licitar el rebut
        read_only_fields = ['payment_commitment']

    def create(self, validated_data):
        print("create payment")
        status_token = validated_data.pop('status_token', None)
        if status_token:
            status = PaymentStatus.objects.filter(token=status_token).first()
            if status is None:
                raise serializers.ValidationError({'detail': _("A required status is not configured.")})
            validated_data['status'] = status
        return super(PaymentSaveSerializer, self).create(validated_data)
    
    def update(self, instance, validated_data):
        print("update payment")
        status_token = validated_data.pop('status_token', None)
        # Un cobrament ja fet no pot canviar de mètode: no en quedaria cap moviment i la comptabilitat
        # continuaria dient el mètode original. Primer s'ha de fer el retorn i tornar-lo a pagar
        paid_token = get_configured_token('payment_status_paid_token')
        new_payment_type_token = validated_data.get('payment_type_token')
        if (instance.status and instance.status.token == paid_token
                and (not status_token or status_token == paid_token)
                and new_payment_type_token and new_payment_type_token != instance.payment_type_token):
            raise serializers.ValidationError({
                'payment_type_token': "No es pot canviar el mètode de pagament d'un pagament cobrat: primer cal fer-ne el retorn i tornar-lo a pagar."
            })
        due_date = validated_data.pop('due_date', None)
        mutes_signals = 'is_excluded' in validated_data and not status_token
        with muted_payment_signals() if mutes_signals else nullcontext():
            # Atòmic: si falta un estat configurat (400), el pagament no es queda mig desat
            with transaction.atomic():
                release = self._check_quota_receipt_change(instance, status_token, validated_data)
                # Marcar pagat un original en compromís és liquidar-lo amb els diners de les quotes: sense
                # moviment de cobrament, com «Liquidar tot». Els cobraments van per `manual-payment` o remesa
                deposit = commitment_to_liquidate(instance) if status_token == paid_token else None
                if deposit:
                    # La data i la forma de pagament les decideix la liquidació
                    if validated_data.get('is_excluded') is not None:
                        Payment.objects.filter(pk=instance.pk).update(is_excluded=validated_data['is_excluded'])
                    liquidate_original_payments(deposit, [instance.pk])
                    instance.refresh_from_db()
                    update_deposit(instance)
                    return instance

                if due_date:
                    instance.due_date = due_date
                    invoice = instance.invoice
                    if invoice.due_date < due_date:
                        invoice.due_date = due_date
                        invoice._skip_signal = True
                        invoice.save()
        
                if status_token:
                    new_status = PaymentStatus.objects.filter(token=status_token).first()
                    if new_status is None:
                        raise serializers.ValidationError({'detail': _("A required status is not configured.")})
                    instance.status = new_status
            
        
                if validated_data.get('is_excluded') != None:
                    instance.is_excluded = validated_data.get('is_excluded')
        
                for attr, value in validated_data.items():
                    setattr(instance, attr, value)
                instance.save()
                release_quota(release)

                update_deposit(instance)
        return instance

    def _check_quota_receipt_change(self, instance, status_token, validated_data):
        """En un rebut de quota, rebutja (409) les anul·lacions que no es poden fer i retorna la quota que
        s'ha d'alliberar, o None. Bloqueja compromís i rebut i rellegeix `instance`."""
        if not instance.commitment_deposit_id or instance.invoice_id:
            return None
        lock_receipt_deposits([instance.pk])
        Payment.objects.select_for_update().filter(pk=instance.pk).values('pk').get()
        instance.refresh_from_db()

        # L'estat que quedarà desat: el camp `status` s'aplica després de `status_token`
        new_status = instance.status
        if status_token:
            new_status = PaymentStatus.objects.filter(token=status_token).first() or new_status
        new_status = validated_data.get('status', new_status)
        cancelled_tokens = set(ConfigProject.objects.filter(
            token='payment_status_cancelled_token').values_list('value', flat=True))
        was_cancelled = bool(instance.status and instance.status.token in cancelled_tokens)
        is_cancelled = bool(new_status and new_status.token in cancelled_tokens)
        # Sense compromís deixaria de ser un rebut de quota i se saltaria aquesta comprovació
        detached = any(field in validated_data and validated_data[field] != getattr(instance, field)
                       for field in ('commitment_deposit', 'invoice'))
        if (was_cancelled and not is_cancelled) or (is_cancelled and detached):
            raise CommitmentReturnConflict(_(
                "A cancelled receipt cannot be reactivated: request the installment again."))

        cancels = is_cancelled and not was_cancelled
        deactivates = instance.is_active and validated_data.get('is_active') is False
        if cancels or deactivates:
            blocker = quota_receipt_release_blocker(instance)
            if blocker:
                raise CommitmentReturnConflict(blocker)
        return prepare_quota_release(instance) if cancels else None

class PaymentMinimalSerializer(serializers.ModelSerializer):
    
    invoice_id = serializers.IntegerField(source='invoice.id', read_only=True)
    commitment_deposit_id = serializers.IntegerField(source='commitment_deposit.id', read_only=True)
    invoice_token = serializers.CharField(source='invoice.token', read_only=True)
    invoice_serie_final = serializers.CharField(source='invoice.serie_final', read_only=True)
    invoice_status_name = serializers.CharField(source='invoice.status.name', read_only=True)
    invoice_status_color = serializers.CharField(source='invoice.status.color', read_only=True)
    status = PaymentStatusMinimalSerializer(read_only=True, required=False, allow_null=True)
    contract_id = serializers.IntegerField(source='invoice.contract.id', read_only=True)
    contract_token = serializers.CharField(source='invoice.contract.token', read_only=True)
    invoice_is_unpaid_blocked = serializers.BooleanField(source='invoice.is_unpaid_blocked', read_only=True)
    
    payment_origin = serializers.CharField(read_only=True, required=False, allow_null=True)
    
    class Meta:
        model = Payment
        fields = [
            'id', 'token', 'status',
            'invoice_id', 'invoice_token', 'commitment_deposit_id', 'due_date',
            'amount', 'contract_id', 'contract_token',
            'payment_type', 'payment_origin', 'invoice_serie_final',
            'invoice_status_name', 'invoice_status_color', 'invoice_is_unpaid_blocked'
            ]

class PaymentSEPASerializer(serializers.ModelSerializer):
    status = PaymentStatusMinimalSerializer(read_only=True, required=False, allow_null=True)
    invoice = serializers.SerializerMethodField()
    contract = serializers.SerializerMethodField()
    person = serializers.SerializerMethodField()
    commitment_deposit = serializers.SerializerMethodField()
    reject_name = serializers.CharField(source='reject.name', read_only=True)
    
    class Meta:
        model = Payment
        fields = [
            'id', 'token', 'status',
            'invoice', 'commitment_deposit', 'due_date',
            'amount', 'is_excluded', 'payment_bank',
            'payment_date', 'payment_type_token', 'payment_type',
            'customer_final', 'customer_token_final', 'contract',
            'reject_name', 'person'
            ]
    
    def get_invoice(self, obj):
        if obj.invoice:
            return {
                'id': obj.invoice.id,
                'token': obj.invoice.serie_final,
                'due_date': obj.invoice.due_date,
                'customer_final': obj.invoice.customer_final,
                'customer_token_final': obj.invoice.customer_token_final,
            }
        return None
    
    def get_person(self, obj):
        if obj.person:
            return {
                'id': obj.person.id,
                'token': obj.person.token,
                'name': str(obj.person),
            }
        return None

    def get_contract(self, obj):
        # Les devolucions de saldo no tenen factura ni dipòsit: el contracte va
        # directament al pagament.
        contract = (
            (obj.invoice.contract if obj.invoice else None)
            or (obj.commitment_deposit.contract if obj.commitment_deposit else None)
            or obj.contract
        )
        if contract:
            return {
                'id': contract.id,
                'token': contract.token,
            }
        return None
    
    def get_commitment_deposit(self, obj):
        if obj.commitment_deposit:
            return {
            'id': obj.commitment_deposit.id,
            'token': obj.commitment_deposit.token,
            'due_date': obj.commitment_deposit.due_date,
            'customer_final': obj.commitment_deposit.customer_final,
            'customer_token_final': obj.commitment_deposit.customer_token_final,
            }
        return None

class ContractPaymentSerializer(serializers.ModelSerializer):
    status = PaymentStatusSerializer(read_only=True)
    invoice_id = serializers.IntegerField(source='invoice.id')
    invoice_token = serializers.CharField(source='invoice.token')
    
    class Meta:
        model = Payment
        fields = ['id', 'token', 'status', 'invoice_id', 'invoice_token', 'due_date', 'amount']