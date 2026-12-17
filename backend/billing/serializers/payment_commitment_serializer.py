import uuid
from decimal import Decimal
from django.db import transaction
from django.utils.translation import gettext as _
from rest_framework import serializers

from billing.serializers.commitment_deposit_serializer import CommitmentDepositSerializer
from billing.serializers.value_objects_serializer import PaymentCommitmentStatusSerializer
from billing.utils.commitment_deposit_service import (
    add_new_payment_deposit, add_wallet_payment, get_configured_status, get_requested_payment_quota,
    get_requested_payments, get_unrequested_amount
)
from contract.models import PiggyBankMovement
from coredata.models import ConfigProject
from coredata.utils.name_utils import generate_token

from ..models import *

class PaymentCommitmentSerializer(serializers.ModelSerializer):
    
    commitment_deposit = CommitmentDepositSerializer(read_only=True, required=False, allow_null=True)
    status = PaymentCommitmentStatusSerializer(read_only=True, required=False, allow_null=True)
    payment_type = serializers.SerializerMethodField()
    
    class Meta:
        model = PaymentCommitment
        fields = '__all__'
        
    def get_invoices(self, obj):
        invoices = obj.invoices.all()
        data = []
        for invoice in invoices:
            data.append({
                'id': invoice.id,
                'token': invoice.token,
                'number': invoice.number,
                'serie_final': invoice.serie_final,
                'left_to_pay': invoice.left_to_pay,
                'status_token': invoice.status.token,
                'status_name': invoice.status.name,
                'status_color': invoice.status.color,
                'title_final': invoice.title_final,
                'total_final': invoice.total_final,
            })
        
        return data
    
    def get_payment_type(self, obj):
        from contract.serializers.value_objects_serializer import PaymentTypeSerializer 
        return PaymentTypeSerializer(read_only=True, required=False, allow_null=True).to_representation(obj.payment_type)
        
    
class PaymentCommitmentSaveSerializer(serializers.ModelSerializer):
    
    status_token = serializers.CharField(required=False, allow_blank=True)
    commitment_deposit_id = serializers.IntegerField(required=False, allow_null=True)
    payment_type_id = serializers.IntegerField(required=False, allow_null=True)
    wallet_payment_date = serializers.DateField(required=False, allow_null=True)
    new_payer_name = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    new_payer_nif = serializers.CharField(required=False, allow_blank=True, allow_null=True)
    payment_id = serializers.IntegerField(required=False, allow_null=True, write_only=True)
    
    class Meta:
        model = PaymentCommitment
        fields = '__all__'
    
    def validate(self, attrs):
        # El compromís es pot enviar com a `commitment_deposit` (camp del model) o com a `commitment_deposit_id`:
        # es resol a un de sol perquè les comprovacions de `_create` s'apliquin sempre.
        if self.instance is None and attrs.get('commitment_deposit') is not None:
            deposit = attrs.pop('commitment_deposit')
            deposit_id = attrs.get('commitment_deposit_id')
            if deposit_id and deposit_id != deposit.id:
                raise serializers.ValidationError({'detail': _("The commitment is not consistent.")})
            attrs['commitment_deposit_id'] = deposit.id
        return attrs

    def create(self, validated_data):
        # Un cobrament manual i el pagament sol·licitat que s'hi vincula es desen junts o no es desen.
        with transaction.atomic():
            return self._create(validated_data)
    
    def _create(self, validated_data):
        print("creating payment commitment")
        
        commitment_deposit_id = validated_data.pop('commitment_deposit_id', None)
        payment_type_id = validated_data.pop('payment_type_id', None)
        is_guide = validated_data.get('is_guide', False)
        is_wallet = validated_data.pop('is_wallet', False)
        new_payer_name = validated_data.pop('new_payer_name', None)
        new_payer_nif = validated_data.pop('new_payer_nif', None)
        payment_id = validated_data.pop('payment_id', None)
        # Només el signal d'un pagament sol·licitat ho envia: no ha de consumir quotes lliures.
        confirmed_only = validated_data.pop('confirmed_only', False)
        confirmed_quota_id = validated_data.pop('confirmed_quota_id', None)
        
        validated_data['token'] = generate_token(PaymentCommitment)
        
        commitment_deposit = None
        linked_payment = None
        if commitment_deposit_id:
            commitment_deposit = CommitmentDeposit.objects.select_for_update().get(id=commitment_deposit_id)
            # El pagament que ve del signal (is_wallet) ja és un cobrament validat: no es torna a comprovar.
            if not is_guide and not is_wallet:
                if payment_id:
                    linked_payment = get_requested_payments(commitment_deposit).select_for_update().filter(id=payment_id).first()
                    if not linked_payment:
                        raise serializers.ValidationError({'detail': _("The selected payment is not a pending requested payment of this commitment.")})
                    # L'import és el del pagament sol·licitat, no el que envia el client.
                    validated_data['currently_paid'] = linked_payment.amount
                    if not get_requested_payment_quota(linked_payment):
                        raise serializers.ValidationError({'detail': _("The installment of the selected payment cannot be identified.")})
                    self._check_balance_covers(linked_payment, payment_type_id, commitment_deposit)
                else:
                    unrequested = get_unrequested_amount(commitment_deposit)
                    if unrequested <= 0:
                        raise serializers.ValidationError({'detail': _("All the installments of the commitment are already requested. Link the payment to a pending one or cancel one first.")})
                    if Decimal(validated_data.get('currently_paid') or 0) > unrequested:
                        raise serializers.ValidationError({'detail': _("The amount exceeds the installments not yet requested (%(amount)s). Link the payment to a pending one or cancel one first.") % {'amount': unrequested}})
            validated_data['commitment_deposit'] = commitment_deposit
            
            if not is_guide:
                payment_commitment_paid = get_configured_status(PaymentCommitmentStatus, 'payment_commitment_status_paid_token')
                validated_data['status'] = payment_commitment_paid
        
        if payment_type_id:
            payment_type_instance = PaymentType.objects.get(id=payment_type_id)
            validated_data['payment_type'] = payment_type_instance
            # En un pagament vinculat el saldo el descompta el signal en desar el pagament: aquí no, o es
            # descomptaria dues vegades.
            if payment_type_instance.token == "BALANCE" and not linked_payment:
                contract = commitment_deposit.contract if commitment_deposit else None
                if contract and contract.piggy_bank:
                    piggy_bank = contract.piggy_bank
                    piggy_bank.amount = float(piggy_bank.amount) - float(validated_data['currently_paid'])
                    if piggy_bank.amount < 0:
                        piggy_bank.amount = 0
                    piggy_bank.save()
                    PiggyBankMovement.objects.create(
                        token=generate_token(PiggyBankMovement),
                        piggy_bank=piggy_bank,
                        amount=validated_data['currently_paid'],
                        is_positive=False,
                        movement_date=validated_data['payment_date'],
                        commitment_deposit=commitment_deposit,
                    )
        try:
            company_bank_id = self.initial_data.get('company_iban') or self.initial_data.get('company_bank')
            company_bank = None
            if company_bank_id:
                from service.models import CompanyBank
                company_bank = CompanyBank.objects.filter(id=company_bank_id).first()
                if company_bank:
                    if company_bank.iban:
                        validated_data['payment_bank_final'] = company_bank.iban
                    if company_bank.swift:
                        validated_data['payment_swift_final'] = company_bank.swift
        except Exception as e:
            print(e)
            company_bank = None

        if linked_payment:
            return self._collect_requested_payment(linked_payment, validated_data, commitment_deposit)
        
        payment = super().create(validated_data)
        
        if not is_guide:
            # Des dels signals no hi ha petició: arriba l'usuari resolt directament
            request = self.context.get('request')
            user = self.context.get('user') or (request.user if request else None)
            add_new_payment_deposit(
                payment, user, is_wallet, company_bank, new_payer_name, new_payer_nif, confirmed_only=confirmed_only,
                confirmed_quota_id=confirmed_quota_id,
                source_payment=Payment.objects.filter(id=payment_id).first() if is_wallet and payment_id else None)
        
        return payment
    
    def _check_balance_covers(self, linked_payment, payment_type_id, commitment_deposit):
        """Un pagament sol·licitat no es pot cobrar amb saldo si el saldo no el cobreix sencer."""
        if not payment_type_id:
            return
        payment_type = PaymentType.objects.filter(id=payment_type_id).first()
        if not payment_type or payment_type.token != "BALANCE":
            return
        piggy_bank = commitment_deposit.contract.piggy_bank if commitment_deposit.contract else None
        balance = Decimal(str(piggy_bank.amount)) if piggy_bank else Decimal('0')
        if balance < Decimal(linked_payment.amount):
            raise serializers.ValidationError({'detail': _("The balance does not cover the whole requested payment.")})

    def _collect_requested_payment(self, linked_payment, validated_data, commitment_deposit):
        """Marca com a cobrat un pagament ja sol·licitat en lloc de crear-ne un de nou.

        El signal del pagament descompta el cobrament del compromís (i el saldo, si és amb saldo) i paga
        les quotes confirmades, sense consumir les lliures."""
        payment_type = validated_data.get('payment_type')
        if payment_type:
            linked_payment.payment_type = payment_type.name
            linked_payment.payment_type_token = payment_type.token
        if validated_data.get('payment_bank_final'):
            linked_payment.payment_bank = validated_data['payment_bank_final']
        if validated_data.get('payment_swift_final'):
            linked_payment.payment_swift = validated_data['payment_swift_final']
        new_payer_name = self.initial_data.get('new_payer_name')
        new_payer_nif = self.initial_data.get('new_payer_nif')
        if new_payer_name:
            linked_payment.payer_final = new_payer_name
        if new_payer_nif:
            linked_payment.payer_token_final = new_payer_nif
        linked_payment.payment_date = validated_data.get('payment_date') or linked_payment.payment_date
        linked_payment._confirmed_only = True
        linked_payment._confirmed_quota_id = get_requested_payment_quota(linked_payment).id
        linked_payment.status = get_configured_status(PaymentStatus, 'payment_status_paid_token')
        linked_payment.save()
        
        return PaymentCommitment.objects.filter(
            commitment_deposit=commitment_deposit, is_guide=False).order_by('-id').first()
    
    def update(self, instance, validated_data):
        from logger.models import LogCommitmentDepositMovement
        
        print("updating payment commitment")
        
        payment_type_id = validated_data.pop('payment_type_id', None)
        status_token = validated_data.pop('status_token', None)
        wallet_payment_date = validated_data.pop('wallet_payment_date', None)
        
        if status_token:
            status_instance = PaymentCommitmentStatus.objects.get(token=status_token)
            instance.status = status_instance
        
        if payment_type_id:
            payment_type_instance = PaymentType.objects.get(id=payment_type_id)
            validated_data['payment_type'] = payment_type_instance
            
            
        try:
            company_bank_id = self.initial_data.get('company_iban') or self.initial_data.get('company_bank')
            company_bank = None
            if company_bank_id:
                from service.models import CompanyBank
                company_bank = CompanyBank.objects.filter(id=company_bank_id).first()
                if company_bank:
                    if company_bank.iban:
                        validated_data['payment_bank_final'] = company_bank.iban
                    if company_bank.swift:
                        validated_data['payment_swift_final'] = company_bank.swift
        except Exception as e:
            print(e)
            company_bank = None

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        
        if payment_type_id:
            request = self.context.get('request')
            user = request.user if request else None
            new_payment = add_wallet_payment(instance, user, False, wallet_payment_date, company_bank)
            logger_data = {
                'object': instance.commitment_deposit,
                'previous_status': instance.commitment_deposit.status,
                'current_status': instance.commitment_deposit.status,
                'previous_remaining': instance.commitment_deposit.remaining,
                'current_remaining': instance.commitment_deposit.remaining,
                'new_wallet': new_payment,
                'user': user,
            }
            log = LogCommitmentDepositMovement.objects.create(**logger_data)
        
        return instance
