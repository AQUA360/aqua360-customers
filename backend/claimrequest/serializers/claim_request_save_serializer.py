from datetime import datetime, timedelta
import uuid
from rest_framework import serializers
from django.utils import timezone
from django.utils.translation import gettext as _
from django.db import transaction
from django.db.models import Sum, Count, Q
from coredata.models import ConfigProject
from coredata.utils.name_utils import generate_token
from logger.models import LogClaimRequestContractChange
from contract.models import Contract, ContractClientType, ContractDebtManagement, ContractRequest, ContractRequestStatus, ContractStatus, ContractUseType
from notification.models import CalendarTask
from service.models import RouteZone
from ..models import ClaimRequest, ClaimRequestStatus, ClaimRequestPayment
from billing.models import Invoice, Payment
from ..utils.claim_invoice_exclusion_service import remove_invoice_from_joined_payments

class ClaimRequestSaveSerializer(serializers.ModelSerializer):
    contract_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    payment_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    ignore_payment_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    ignore_contract_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    status_token = serializers.CharField(write_only=True, required=False, allow_null=True)
    end_step_date = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    
    class Meta:
        model = ClaimRequest
        fields = '__all__'
    
    def validate_end_step_date(self, value):
        if value == '' or value is None:
            return None
        try:
            # Intentem primer amb el format ISO 8601 amb Z
            try:
                return datetime.fromisoformat(value.replace('Z', '+00:00'))
            except ValueError:
                # Si falla, provem amb el format estàndard
                return datetime.fromisoformat(value)
        except ValueError:
            raise serializers.ValidationError(
                "Format de data incorrecte. Utilitza el format: YYYY-MM-DDThh:mm[:ss[.uuuuuu]][+HH:MM|-HH:MM|Z]"
            )
    
    def create(self, validated_data):
        contract_ids = validated_data.pop('contract_ids', None)
        payment_ids = validated_data.pop('payment_ids', None)
        ignore_payment_ids = validated_data.pop('ignore_payment_ids', None)
        ignore_contract_ids = validated_data.pop('ignore_contract_ids', None)
        step_id = validated_data.get('step', None)
        
        request = self.context.get('request')
        user = request.user if request else None
        print("user")
        print(user)
        
        validated_data['user'] = user
        
        random_uuid = uuid.uuid4()
        validated_data['token'] = generate_claim_id()      #generate_token(ClaimRequest)
        
        if not validated_data.get('name'):
            validated_data['name'] = f"Solicitud de reclamació {validated_data['token']}"
        
        status_pending = ClaimRequestStatus.objects.get(token=ConfigProject.objects.get(token='claim_request_status_pending_token').value)
        validated_data['status'] = status_pending

        # Titulars amb un procés d'insolvència obert: no entren a la gestió, encara que el client els enviï
        from billing.utils.insolvency_service import open_insolvency_person_ids
        insolvent_person_ids = set(open_insolvency_person_ids())

        if contract_ids:
            contracts = Contract.objects.filter(id__in=contract_ids).exclude(
                holder_id__in=insolvent_person_ids).distinct('id')
            validated_data['contracts'] = contracts

        # Resoldre els pagaments abans de desar: el post_save de ClaimRequest ja
        # crea els passos, i un ValidationError posterior deixaria la gestió buida.
        from claimrequest.utils.claim_request_service import (
            change_of_name_contract_ids, is_claimable_contract, resolve_invoice_contract,
        )

        claimable_payments = []
        payment_status_paid_token = ConfigProject.objects.get(token='payment_status_paid_token').value
        active_contract_token = ConfigProject.objects.get(token='contract_active_token').value
        if payment_ids:
            payments = Payment.objects.filter(
                id__in=payment_ids).exclude(
                    id__in=ignore_payment_ids).exclude(
                    invoice__is_unpaid_blocked=True).exclude(
                        invoice__contract__id__in=ignore_contract_ids).select_related(
                            'status', 'invoice', 'invoice__contract', 'invoice__contract__status')
            ignored_contract_ids = set(ignore_contract_ids or [])
            payments = list(payments)
            payment_contracts = [resolve_invoice_contract(payment.invoice) for payment in payments]
            change_of_name_ids = change_of_name_contract_ids(
                [contract.id for contract in payment_contracts if contract]
            )
            for payment, contract in zip(payments, payment_contracts):
                # Garantia al servidor, no només a la pantalla: sense contracte
                # reclamable (sol·licitud sense contracte, contracte de baixa o
                # esborrat) el deute no entra a la gestió, perquè després no se li
                # podria comunicar res. Els canvis de nom finalitzats sí que es reclamen.
                if not is_claimable_contract(contract, active_contract_token, change_of_name_ids):
                    continue
                if contract.id in ignored_contract_ids:
                    continue
                if contract.holder_id in insolvent_person_ids:
                    continue
                claimable_payments.append((payment, contract))

        if payment_ids and not claimable_payments:
            raise serializers.ValidationError(
                "Cap dels pagaments triats es pot reclamar: el contracte no està d'alta (ni és un canvi de nom finalitzat) o no existeix, "
                "el titular té un procés d'insolvència obert o la factura està bloquejada per a impagats."
            )

        claim_request = super(ClaimRequestSaveSerializer, self).create(validated_data)

        # Les factures es bloquegen a la base de dades i es tornen a comprovar: un bloqueig
        # per a impagats simultani espera que els rebuts siguin desats i els pot excloure
        with transaction.atomic():
            invoices = Invoice.objects.select_for_update(of=('self',)).filter(
                id__in=[payment.invoice_id for payment, _ in claimable_payments]).order_by('id')
            blocked_invoice_ids = {invoice.id for invoice in invoices if invoice.is_unpaid_blocked}

            claim_payments = [
                ClaimRequestPayment(
                    claim_request=claim_request,
                    payment=payment,
                    contract=contract,
                    is_paid=payment.status and payment.status.token == payment_status_paid_token,
                    is_vulnerable=False,
                )
                for payment, contract in claimable_payments
                if payment.invoice_id not in blocked_invoice_ids
            ]
            ClaimRequestPayment.objects.bulk_create(claim_payments)

            if claim_payments:
                from claimrequest.tasks import (
                    claim_request_groups_payments_without_rates,
                    create_joined_payments_for_claim_request,
                )
                if claim_request_groups_payments_without_rates(claim_request):
                    create_joined_payments_for_claim_request(claim_request)
        
        return claim_request
    
    def update(self, instance, validated_data):
        status_token = validated_data.pop('status_token', None)
        contract_ids = validated_data.pop('contract_ids', None)
        new_step = validated_data.pop('current_step', None)
        end_step_date = validated_data.pop('end_step_date', None)
        request = self.context.get('request')
        user = request.user if request else None
        
        if contract_ids:
            # Obtenim els ClaimRequestPayment que tenen els contractes que volem eliminar
            claim_payments_to_remove = instance.payments.filter(contract__id__in=contract_ids)
            
            # Eliminem els ClaimRequestPayment
            for claim_payment in claim_payments_to_remove:
                LogClaimRequestContractChange.objects.create(
                    object=instance,
                    deleted_contract=claim_payment.contract,
                    user=user,
                )
                claim_payment.delete()
        
        if status_token:
            new_status = ClaimRequestStatus.objects.get(token=status_token)
            LogClaimRequestContractChange.objects.create(
                    object=instance,
                    previous_status=instance.status,
                    current_status=new_status,
                    user=user,
                )
            instance.status = new_status
            # Una gestió que es reobre no recupera les factures bloquejades mentre estava tancada
            blocked_payments = instance.payments.filter(payment__invoice__is_unpaid_blocked=True)
            blocked_payments.update(is_excluded=True)
            for invoice in Invoice.objects.filter(id__in=blocked_payments.values('payment__invoice_id')):
                remove_invoice_from_joined_payments(
                    invoice, [instance.id], user,
                    _("Invoice %(invoice)s blocked for unpaid management") % {
                        'invoice': invoice.serie_final or invoice.token})

        if end_step_date:
            instance.current_step.end_step_date = end_step_date
            instance.current_step.save()
        
        if new_step:
            previous_due_date = instance.current_step.due_date
            today = datetime.now()
            instance.current_step = new_step
            day_type = instance.current_step.duration_type
            if day_type == 'WORK':
                due_date = add_working_days(today, instance.current_step.duration or 0)
            else:
                due_date = today + timedelta(days=instance.current_step.duration or 0)
            
            calendar_task = {
                'token': uuid.uuid4(),
                'name': f"Gestió d'impagats {instance.token}",
                'description': f"Finalitzar pas de {instance.current_step.name} a la gestió d'impagats {instance.token}",
                'color': 'yellow',
                'set_date': due_date,
                'is_active': True,
                'user': instance.user,
            }
            CalendarTask.objects.create(**calendar_task)
            
            instance.current_step.due_date = due_date
            instance.current_step.save()
        
        instance.save()
        
        return instance 

class ExcludeContractSerializer(serializers.Serializer):
    """Què s'exclou d'una gestió (o es torna a incloure, amb `include`): un contracte, una
    llista de contractes (p. ex. els del filtre de la pantalla) o tots els contractes d'uns titulars."""
    request_id = serializers.IntegerField(required=True)
    include = serializers.BooleanField(default=False)
    contract_id = serializers.IntegerField(required=False)
    contract_ids = serializers.ListField(child=serializers.IntegerField(), required=False)
    holder_ids = serializers.ListField(child=serializers.IntegerField(), required=False)

    def validate(self, attrs):
        contract_ids = set(attrs.get('contract_ids') or [])
        if attrs.get('contract_id') is not None:
            contract_ids.add(attrs['contract_id'])
        holder_ids = set(attrs.get('holder_ids') or [])
        if not contract_ids and not holder_ids:
            raise serializers.ValidationError("Cal indicar algun contracte o titular")
        attrs['contract_ids'] = contract_ids
        attrs['holder_ids'] = holder_ids
        return attrs


def add_working_days(start_date, work_days):
    # Dies hàbils comuns a tota l'aplicació (també descompta els festius configurats).
    # Conserva el tipus d'entrada: si rep un datetime, en manté l'hora.
    import datetime as dt
    from coredata.utils.working_days import add_working_days as add_business_days
    result = add_business_days(start_date, work_days)
    if isinstance(start_date, dt.datetime):
        return dt.datetime.combine(result, start_date.timetz())
    return result

def generate_claim_id():
    current_year = datetime.now().strftime('%y')
    total = ClaimRequest.objects.filter(created_at__year=datetime.now().year).count()
    ident = str(total).zfill(9)
    return current_year + ident