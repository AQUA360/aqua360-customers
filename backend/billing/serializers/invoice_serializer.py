import datetime
from rest_framework import serializers
from auth.serializers import UserMinimalSerializer

from billing.models import Invoice, InvoiceLog, InvoiceStatus, JoinedPayment, Payment, PaymentStatus
from billing.serializers.invoice_line_item_serializer import InvoiceLineItemSerializer
from billing.serializers.reading_serializer import ReadingMinimalSerializer
from billing.serializers.value_objects_serializer import (
    InvoiceSerieSerializer, InvoiceStatusSerializer, InvoiceSuppressionReasonSerializer, 
    InvoiceTypeSerializer, PaymentStatusSerializer, RejectMotiveSerializer, InvoiceWarningSerializer
)
from billing.utils.confirm_invoice_service import confirm_invoice
from billing.utils.payment_service import log_payment_status
from billing.utils.barcode_service import refresh_late_payment_due_date
from contract.serializers.contract_request_serializer import ContractRequestMinimalSerializer
from contract.serializers.contract_serializer import ContractMinimalSerializer, ContractSerializer
from statistics.serializers import BillingConsumptionSerializer
from verifactu.serializers.verifactu_serializer import VerifactuNotificationSerializer

from billing.utils.invoice_service import change_status_logger, get_totals, log_invoice_data_change
from billing.utils.invoice_list_queryset import invoice_list_config_tokens, invoice_paid_date
from billing.utils.invoice_period import (
    invoice_billing_cycles, invoice_payment_states, invoice_payment_summaries, invoice_relations_map,
)
from billing.utils.invoice_suppression_service import invoice_needs_return, suppress_invoice
from django.db import transaction
from billing.utils.invoice_settlement_service import siblings, siblings_to_return
from claimrequest.utils.claim_invoice_exclusion_service import exclude_invoice_from_open_claims
from contract.serializers.contract_termination_request_serializer import ContractTerminationRequestMinimalSerializer
from communication.utils.communication_process_service import filter_readings_by_active_process
from coredata.models import ConfigProject
from pricing.serializers.value_objects_serializer import ProductOriginSerializer
from service.serializers.company_serializer import CompanySerializer
from service.serializers.connection_request_serializer import ConnectionRequestListSerializer
from service.serializers.exploitation_serializer import ExploitationSerializer
from billing.utils.message_service import invoice_add_messages
from verifactu.utils.notify_verifactu_service import notify_cancelled_invoices
from billing.serializers.billing_serializer import BillingListSerializer


class PdfPageCountMixin:
    """El nombre de pàgines només el desa qui genera el PDF.

    Si l'API canvia el document de la factura, el recompte anterior deixa de valer.
    """

    def to_internal_value(self, data):
        validated_data = super().to_internal_value(data)
        validated_data.pop('pdf_page_count', None)
        instance = getattr(self, 'instance', None)
        if instance is not None and 'invoice_file' in validated_data \
                and validated_data['invoice_file'] != instance.invoice_file:
            validated_data['pdf_page_count'] = None
        return validated_data


class PiggyBankBalanceMixin:
    """Saldo (guardiola) disponible del contracte o, sense contracte, de la persona de la sol·licitud."""

    def get_contract_piggy_bank(self, obj):
        if obj.contract and obj.contract.piggy_bank:
            return obj.contract.piggy_bank.amount
        return 0
    
    def get_person_piggy_bank(self, obj):
        if not obj.contract and (obj.connection_request or obj.contract_request):
            person = obj.connection_request.person if obj.connection_request else obj.contract_request.person if obj.contract_request else None
            if person and person.piggy_bank:
                return person.piggy_bank.amount
        return 0


class InvoiceSerializer(PdfPageCountMixin, serializers.ModelSerializer):
    line_items = InvoiceLineItemSerializer(many=True, read_only=True, required=False, allow_null=True)
    type = InvoiceTypeSerializer(read_only=True, required=False, allow_null=True)
    serie = InvoiceSerieSerializer(read_only=True, required=False, allow_null=True)
    
    contract = ContractMinimalSerializer(read_only=True, required=False, allow_null=True)
    contract_request = ContractRequestMinimalSerializer(read_only=True, required=False, allow_null=True)
    contract_termination = ContractTerminationRequestMinimalSerializer(read_only=True, required=False, allow_null=True)
    """ reading = ReadingMinimalSerializer(read_only=True, required=False, allow_null=True)
    reading_last = ReadingMinimalSerializer(read_only=True, required=False, allow_null=True) """
    readings = ReadingMinimalSerializer(many=True, read_only=True, required=False, allow_null=True)
    origin = ProductOriginSerializer(read_only=True, required=False, allow_null=True)
    exploitation = ExploitationSerializer(read_only=True, required=False, allow_null=True)
    company = CompanySerializer(read_only=True, required=False, allow_null=True)
    status = InvoiceStatusSerializer(read_only=True, required=False, allow_null=True)
    billing = BillingListSerializer(read_only=True, required=False, allow_null=True)
    
    
    parent_invoice = serializers.SerializerMethodField()
    period_from = serializers.SerializerMethodField()
    period_to = serializers.SerializerMethodField()
    
    entity = serializers.SerializerMethodField()
    object_id = serializers.SerializerMethodField()
    type_token = serializers.CharField(source='type.token', read_only=True)
    
    class Meta:
        model = Invoice
        fields = '__all__'
        
    
    def get_parent_invoice(self, obj):
        if obj.parent_invoice:
            return {
                'id': obj.parent_invoice.id,
                'token': obj.parent_invoice.token,
                'status_name': obj.parent_invoice.status.name if obj.parent_invoice.status else None,
                'status_color': obj.parent_invoice.status.color if obj.parent_invoice.status else None,
                'total': obj.parent_invoice.total_final,
            }
        return None

    def get_period_to(self, obj):
        last_reading = obj.readings.order_by('-reading_date').first()
        return last_reading.reading_date if last_reading else None

    def get_period_from(self, obj):
        last_reading = obj.readings.order_by('-reading_date').first()
        if last_reading and obj.consumption_days:
            return last_reading.reading_date - datetime.timedelta(days=obj.consumption_days)
        return None

    def get_entity(self, obj):
        if obj.contract_termination:
            return "contract_termination_request"
        if obj.contract_request:
            return "contract_request"
        if obj.contract:
            return "contract"
        if obj.connection_request:
            return "connection_request"
        return None

    def get_object_id(self, obj):
        if obj.contract_termination:
            return obj.contract_termination.id
        if obj.contract_request:
            return obj.contract_request.id
        if obj.contract:
            return obj.contract.id
        if obj.connection_request:
            return obj.connection_request.id
        return None


class InvoiceMinimalBatchListSerializer(serializers.ListSerializer):
    def to_representation(self, data):
        iterable = list(data.all() if hasattr(data, 'all') else data)
        tokens = invoice_list_config_tokens()
        budget_tokens = [
            obj.token for obj in iterable
            if obj.token and obj.type_id and obj.type and obj.type.token == tokens['budget']
        ]
        budget_invoice_by_token = {}
        if budget_tokens:
            try:
                linked = (
                    Invoice.objects.filter(
                        budget_token__in=budget_tokens,
                        type__token=tokens['invoice'],
                    )
                    .order_by('budget_token', '-created_at')
                    .distinct('budget_token')
                )
                for inv in linked:
                    budget_invoice_by_token[inv.budget_token] = inv
            except Exception:
                for inv in Invoice.objects.filter(
                    budget_token__in=budget_tokens,
                    type__token=tokens['invoice'],
                ).order_by('-created_at'):
                    budget_invoice_by_token.setdefault(inv.budget_token, inv)

        self.child.context['budget_invoice_by_token'] = budget_invoice_by_token
        self.child.context['invoice_list_tokens'] = tokens
        self.child.context['invoice_relations'] = invoice_relations_map(iterable, tokens['invoice'])
        request = self.context.get('request')
        if request is not None and 'period_year' in request.query_params:
            # Pestanya de factures del contracte: cicle del facturador per agrupar-les
            self.child.context['billing_cycles'] = invoice_billing_cycles(
                Invoice.objects.filter(id__in=[obj.id for obj in iterable])
            )
            self.child.context['payment_states'] = invoice_payment_states(iterable, datetime.date.today())
        if self.context.get('with_payment_summary'):
            # Llistes de factures (principal i del contracte): estat del cobrament i retorns bancaris
            self.child.context['payment_summaries'] = invoice_payment_summaries(iterable)
        return [self.child.to_representation(item) for item in iterable]


class InvoiceMinimalSerializer(PiggyBankBalanceMixin, serializers.ModelSerializer):
    
    contract_is_vulnerable = serializers.SerializerMethodField()
    contract_id = serializers.CharField(read_only=True, source='contract.id')
    contract_token = serializers.CharField(read_only=True, source='contract.token')
    contract_request_token = serializers.CharField(read_only=True, source='contract_request.token')
    contract_termination_token = serializers.CharField(read_only=True, source='contract_termination.token')
    contract_termination_contract_token = serializers.CharField(read_only=True, source='contract_termination.contract.token')
    contract_termination_id = serializers.CharField(read_only=True, source='contract_termination.id')
    exploitation_token = serializers.CharField(read_only=True, source='exploitation.token')
    origin_name = serializers.CharField(read_only=True, source='origin.name')
    status_name = serializers.CharField(read_only=True, source='status.name')
    status_color = serializers.CharField(read_only=True, source='status.color')
    status_token = serializers.CharField(read_only=True, source='status.token')
    contract_piggy_bank = serializers.SerializerMethodField()
    person_piggy_bank = serializers.SerializerMethodField()
    period_from = serializers.SerializerMethodField()
    period_to = serializers.SerializerMethodField()
    paid_at = serializers.SerializerMethodField()
    entity = serializers.SerializerMethodField()
    object_id = serializers.SerializerMethodField()
    type_token = serializers.CharField(source='type.token', read_only=True)
    
    
    class Meta:
        model = Invoice
        list_serializer_class = InvoiceMinimalBatchListSerializer
        fields = '__all__'

    def _tokens(self):
        tokens = self.context.get('invoice_list_tokens')
        if tokens is None:
            tokens = invoice_list_config_tokens()
            self.context['invoice_list_tokens'] = tokens
        return tokens
    
    def get_paid_at(self, obj):
        payments = obj.payments.all()
        if 'payments' not in getattr(obj, '_prefetched_objects_cache', {}):
            payments = payments.select_related('status')
        return invoice_paid_date(obj, payments, self._tokens())
    
    def to_representation(self, instance):
        representation = super().to_representation(instance)
        
        payments = list(instance.payments.all())
        tokens = self._tokens()
        if instance.type and instance.type.token == tokens['budget']:
            budget_map = self.context.get('budget_invoice_by_token')
            invoice = budget_map.get(instance.token) if budget_map is not None else None
            if budget_map is None:
                invoice = (
                    Invoice.objects.filter(
                        budget_token=instance.token,
                        type__token=tokens['invoice'],
                    )
                    .order_by('-created_at')
                    .first()
                )
            if invoice:
                representation['invoice_budget'] = InvoiceIdListSerializer(invoice).data
        representation['excluded_payments'] = any(payment.is_excluded for payment in payments)
        relations = self.context.get('invoice_relations')
        if relations is not None:
            representation.update(relations.get(instance.id, {}))
        cycles = self.context.get('billing_cycles')
        if cycles is not None:
            representation['billing_cycle'] = cycles.get(instance.id)
            representation['payment_state'] = self.context.get('payment_states', {}).get(instance.id)
        summaries = self.context.get('payment_summaries')
        if summaries is not None:
            representation['payment_summary'] = summaries.get(instance.id)
        
        return representation
    
    def get_contract_is_vulnerable(self, obj):
        vulnerable_token = self._tokens()['vulnerable']
        return obj.contract and obj.contract.debt_management and obj.contract.debt_management.token == vulnerable_token

    def _latest_reading(self, obj):
        readings = list(obj.readings.all())
        if not readings:
            return None
        # Prefetch ordered by -reading_date; otherwise pick max in Python.
        return readings[0]

    def get_period_to(self, obj):
        last_reading = self._latest_reading(obj)
        return last_reading.reading_date if last_reading else None

    def get_period_from(self, obj):
        last_reading = self._latest_reading(obj)
        if last_reading and obj.consumption_days:
            return last_reading.reading_date - datetime.timedelta(days=obj.consumption_days)
        return None

    def get_entity(self, obj):
        if obj.contract_termination:
            return "contract_termination_request"
        if obj.contract_request:
            return "contract_request"
        if obj.contract:
            return "contract"
        if obj.connection_request:
            return "connection_request"
        return None

    def get_object_id(self, obj):
        if obj.contract_termination:
            return obj.contract_termination.id
        if obj.contract_request:
            return obj.contract_request.id
        if obj.contract:
            return obj.contract.id
        if obj.connection_request:
            return obj.connection_request.id
        return None


class InvoiceIdListSerializer(serializers.ModelSerializer):
    class Meta:
        model = Invoice
        fields = ['id', 'token', 'serie_final']
        
class InvoiceMinimalListSerializer(serializers.ModelSerializer):
    contract_token = serializers.CharField(read_only=True, source='contract.token')
    billing_consumption = BillingConsumptionSerializer(read_only=True)
    warning = InvoiceWarningSerializer(read_only=True)

    period_from = serializers.SerializerMethodField()
    period_to = serializers.SerializerMethodField()
    use_type_final = serializers.SerializerMethodField()
    
    has_possible_leak_comm = serializers.SerializerMethodField()
    has_readings = serializers.SerializerMethodField()
    pending_termination_new_contract = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = '__all__'

    def get_pending_termination_new_contract(self, obj):
        """Alta nova a la qual es pot passar la factura (avís de baixa pendent), o None."""
        from billing.utils.pending_termination_service import get_successor_contract, is_pending_termination_warning
        if not obj.contract_id or not obj.warning_id or not is_pending_termination_warning(obj.warning):
            return None
        successor = get_successor_contract(obj.contract)
        if successor is None:
            return None
        return {'id': successor.id, 'token': successor.token}

    def get_period_to(self, obj):
        last_reading = obj.readings.order_by('-reading_date').first()
        return last_reading.reading_date if last_reading else None

    def get_period_from(self, obj):
        last_reading = obj.readings.order_by('-reading_date').first()
        if last_reading and obj.consumption_days:
            return last_reading.reading_date - datetime.timedelta(days=obj.consumption_days)
        return None

    def get_use_type_final(self, obj):
        if obj.contract and obj.contract.use_type:
            return {
                'id': obj.contract.use_type.id,
                'token': obj.contract.use_type.token,
                'name': obj.contract.use_type.name,
            }
        return None

    def get_has_possible_leak_comm(self, obj):
        return filter_readings_by_active_process(obj.readings.filter(is_control=False)).exists()

    def get_has_readings(self, obj):
        return obj.readings.filter(is_control=False).exists()

class InvoiceSaveSerializer(PdfPageCountMixin, serializers.ModelSerializer):
    class Meta:
        model = Invoice
        fields = '__all__'

class InvoiceElectronicTotalsSerializer(serializers.BaseSerializer):
    """Només els imports que necessita l'XML de factura electrònica (Facturae):
    subtotal, IVA i base per tipus d'IVA, i total.

    Són els mateixos valors que retorna `InvoiceFullSerializer` (surten de `get_totals`),
    però sense serialitzar la resta de la factura (empreses, línies, adreces, contracte...),
    que feia centenars de consultes per factura i no es feia servir per a l'XML.
    """

    def to_representation(self, instance):
        subtotal, taxes, taxes_base, total = get_totals(instance)
        return {
            'subtotal': subtotal,
            'taxes': taxes,
            'taxes_base': taxes_base,
            'total': total,
        }


class InvoiceFullSerializer(PdfPageCountMixin, PiggyBankBalanceMixin, serializers.ModelSerializer):
    contract_piggy_bank = serializers.SerializerMethodField()
    person_piggy_bank = serializers.SerializerMethodField()
    line_items = InvoiceLineItemSerializer(many=True, read_only=True, required=False, allow_null=True)
    contract = ContractMinimalSerializer(read_only=True, required=False, allow_null=True)
    contract_request = ContractRequestMinimalSerializer(read_only=True, required=False, allow_null=True)
    contract_termination = ContractTerminationRequestMinimalSerializer(read_only=True, required=False, allow_null=True)
    connection_request = ConnectionRequestListSerializer(read_only=True, required=False, allow_null=True)
    """ reading = ReadingMinimalSerializer(read_only=True, required=False, allow_null=True)
    reading_last = ReadingMinimalSerializer(read_only=True, required=False, allow_null=True) """
    readings = ReadingMinimalSerializer(many=True, read_only=True, required=False, allow_null=True)
    origin = ProductOriginSerializer(read_only=True, required=False, allow_null=True)
    exploitation = ExploitationSerializer(read_only=True, required=False, allow_null=True)
    company = CompanySerializer(read_only=True, required=False, allow_null=True)
    status = InvoiceStatusSerializer(read_only=True, required=False, allow_null=True)
    billing = BillingListSerializer(read_only=True, required=False, allow_null=True)
    serie = InvoiceSerieSerializer(read_only=True, required=False, allow_null=True)
    type = InvoiceTypeSerializer(read_only=True, required=False, allow_null=True)
    reject = RejectMotiveSerializer(read_only=True, required=False, allow_null=True)
    suppression_reason = InvoiceSuppressionReasonSerializer(read_only=True, required=False, allow_null=True)
    suppressed_by_username = serializers.CharField(read_only=True, source='suppressed_by.username')
    parent_invoice = serializers.SerializerMethodField()
    general_contracts = serializers.SerializerMethodField()
    verifactu_notification = VerifactuNotificationSerializer(read_only=True, required=False, allow_null=True)
    has_payments_piggy_bank = serializers.SerializerMethodField()
    billing_consumption = BillingConsumptionSerializer(read_only=True)
    warning = InvoiceWarningSerializer(read_only=True)
    period_from = serializers.SerializerMethodField()
    period_to = serializers.SerializerMethodField()
    entity = serializers.SerializerMethodField()
    object_id = serializers.SerializerMethodField()
    type_token = serializers.CharField(source='type.token', read_only=True)
    
    total_payments = serializers.SerializerMethodField()
    payment_in_remittance = serializers.SerializerMethodField()
    remittances = serializers.SerializerMethodField()
    joined_payments = serializers.SerializerMethodField()
    remittance_mark = serializers.SerializerMethodField()
    # Mètode de pagament canviat pel sistema (retorn SEPA o domiciliació bloquejada per deute)
    payment_method_alert = serializers.SerializerMethodField()
    verification_code = serializers.SerializerMethodField()
    
    status_token = serializers.CharField(write_only=True, required=False, allow_null=True)
    delete_payments = serializers.BooleanField(write_only=True, required=False, allow_null=True)
    # En anul·lar-la, treure-la de les gestions d'impagats obertes on és
    exclude_from_claims = serializers.BooleanField(write_only=True, required=False)
    class Meta:
        model = Invoice
        fields = '__all__'
 

    def get_verification_code(self, obj):
        from billing.utils.invoice_verification import invoice_verification_code
        return invoice_verification_code(obj)

    def get_payment_method_alert(self, obj):
        """Avís per a la fitxa de la factura; no es calcula en llistes (faria consultes per factura)."""
        if isinstance(self.parent, serializers.ListSerializer):
            return None
        from billing.utils.payment_method_alert_service import invoice_payment_method_alert
        return invoice_payment_method_alert(obj)

    def get_total_payments(self, obj):
        return obj.payments.count()
 
    def get_has_payments_piggy_bank(self, obj):
        if obj.left_to_pay != obj.total_final:
            payments = obj.payments.filter(
                piggy_bank_movements__isnull=False, piggy_bank_movements__is_positive=False)
            if payments.count() > 0:
                return True
        return False
            
    def get_remittance_mark(self, obj):
        from billing.utils.remittance_mark_service import invoice_remittance_mark_summary
        return invoice_remittance_mark_summary(obj)

    def get_payment_in_remittance(self, obj):
        # RETURN TRUE IF THERE IS A PAYMENT IN A REMITTANCE PENDING TO BE SENT
        for payment in obj.payments.all():
            if payment.remittances.filter(sent_at__isnull=False).exists():
                return True
        return False

    def get_remittances(self, obj):
        from billing.models import PaymentRemittance
        remittances = PaymentRemittance.objects.filter(payments__in=obj.payments.all()).order_by('-created_at')
        invoice_remittances = []
        for remittance in remittances:
            invoice_remittances.append({
                'id': remittance.id,
                'token': remittance.token,
                'sent_at': remittance.sent_at,
                'sent_by': remittance.sent_by.username if remittance.sent_by else None,
            })
        return invoice_remittances
    
    def get_joined_payments(self, obj):
        joined_payments = JoinedPayment.objects.filter(payments__in=obj.payments.all()).order_by('-created_at')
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
    
    def get_general_contracts(self, obj):
        if obj.is_general:
            return [{'id': contract.id, 'token': contract.token} for contract in obj.general_contracts.all()]
        return []
          
    def to_representation(self, instance):
        subtotal, taxes, taxes_base, total = get_totals(instance)
        representation = super().to_representation(instance)
        
        child_invoices = Invoice.objects.filter(parent_invoice=instance)
        child_invoices_data = []
        for child_invoice in child_invoices:
            child_invoices_data.append({
                'id': child_invoice.id,
                'token': child_invoice.token,
                'serie_final': child_invoice.serie_final,
                'status_name': child_invoice.status.name if child_invoice.status else None,
                'status_color': child_invoice.status.color if child_invoice.status else None,
                'total': child_invoice.total_final,
            })
        representation['child_invoices'] = child_invoices_data
        # Factures de la mateixa liquidació: les accions s'apliquen a totes
        returnable = {sibling.id for sibling in siblings_to_return(instance)} if instance.settlement_id else set()
        representation['settlement_siblings'] = [{
            'id': sibling.id, 'serie_final': sibling.serie_final, 'left_to_pay': sibling.left_to_pay,
            'needs_return': sibling.id in returnable,
        } for sibling in siblings(instance)] if instance.settlement_id else []
        
        representation['line_items'] = [
            line_item for line_item in representation['line_items'] if line_item.get('is_active', False)
        ]
        representation['subtotal'] = subtotal
        representation['taxes'] = taxes
        representation['taxes_base'] = taxes_base
        representation['total'] = total

        # Per previsualitzar l'adreça de subministrament del PDF sense generar-lo
        from billing.utils.invoice_pdf import get_invoice_supply_address
        representation['supply_address'] = get_invoice_supply_address(instance)

        from billing.serializers.invoice_serializer import InvoiceMinimalSerializer
        invoice_type_token = ConfigProject.objects.get(token='invoice_type_invoice_token').value
        budget_type_token = ConfigProject.objects.get(token='invoice_type_budget_token').value
        invoice_cancel_token = ConfigProject.objects.get(token='invoice_status_cancelled_token').value
        if instance.type.token == budget_type_token:
            try:
                invoice = Invoice.objects.filter(budget_token=instance.token, type__token=invoice_type_token).order_by('-created_at').first()
                if invoice:
                    representation['invoice_budget'] = InvoiceMinimalSerializer(invoice).data
            except:
                pass
        elif instance.type.token == invoice_type_token:
            try:
                budget = Invoice.objects.get(token=instance.budget_token, type__token=budget_type_token)
                if budget:
                    representation['budget'] = InvoiceMinimalSerializer(budget).data
            except:
                pass
        
        try:
            if instance.return_token:
                return_invoice = Invoice.objects.get(token=instance.return_token, type__token=invoice_type_token)
                representation['return_invoice'] = { 'id': return_invoice.id, 'token': return_invoice.token, 'serie_final': return_invoice.serie_final }
            else:
                return_invoice = Invoice.objects.filter(return_token=instance.token, type__token=invoice_type_token).order_by('-created_at').first()
                if return_invoice:
                    representation['returned_invoice'] = { 'id': return_invoice.id, 'token': return_invoice.token, 'serie_final': return_invoice.serie_final }
        except:
            pass
        
        try:
            if instance.refactored_token and instance.refactored_token != "":
                refactored_invoice = Invoice.objects.get(token=instance.refactored_token, type__token=invoice_type_token)
                representation['refactored_invoice'] = { 'id': refactored_invoice.id, 'token': refactored_invoice.token, 'serie_final': refactored_invoice.serie_final }
            else:
                refactor_invoice = Invoice.objects.filter(refactored_token=instance.token, type__token=invoice_type_token).order_by('-created_at').first()
                if refactor_invoice:
                    representation['refactor_invoice'] = { 'id': refactor_invoice.id, 'token': refactor_invoice.token, 'serie_final': refactor_invoice.serie_final }
        except:
            pass
            
        return representation
    
    
    def get_parent_invoice(self, obj):
        if obj.parent_invoice:
            return {
                'id': obj.parent_invoice.id,
                'token': obj.parent_invoice.token,
                'serie_final': obj.parent_invoice.serie_final,
                'status_name': obj.parent_invoice.status.name if obj.parent_invoice.status else None,
                'status_color': obj.parent_invoice.status.color if obj.parent_invoice.status else None,
                'total': obj.parent_invoice.total_final,
            }
        return None
    
    def get_period_to(self, obj):
        last_reading = obj.readings.order_by('-reading_date').first()
        return last_reading.reading_date if last_reading else None

    def get_period_from(self, obj):
        last_reading = obj.readings.order_by('-reading_date').first()
        if last_reading and obj.consumption_days:
            return last_reading.reading_date - datetime.timedelta(days=obj.consumption_days)
        return None

    def get_entity(self, obj):
        if obj.contract_termination:
            return "contract_termination_request"
        if obj.contract_request:
            return "contract_request"
        if obj.contract:
            return "contract"
        if obj.connection_request:
            return "connection_request"
        return None

    def get_object_id(self, obj):
        if obj.contract_termination:
            return obj.contract_termination.id
        if obj.contract_request:
            return obj.contract_request.id
        if obj.contract:
            return obj.contract.id
        if obj.connection_request:
            return obj.connection_request.id
        return None
    
    def create(self, validated_data):
        # Només té sentit en anul·lar-la: no és un camp de la factura
        validated_data.pop('exclude_from_claims', None)
        instance = Invoice.objects.create(**validated_data)
        
        return instance
    
    def update(self, instance, validated_data):
        """Un canvi d'estat s'aplica a totes les factures de la liquidació."""
        status_token = validated_data.get('status_token')
        if not status_token or not instance.settlement_id:
            return self._update_invoice(instance, validated_data)
        shared = {key: validated_data[key] for key in ('status_token', 'delete_payments', 'exclude_from_claims')
                  if key in validated_data}
        with transaction.atomic():
            sibling_ids = [sibling.id for sibling in siblings(instance)]
            result = self._update_invoice(instance, validated_data)
            for sibling in Invoice.objects.filter(id__in=sibling_ids).select_related('status').order_by('id'):
                # Les ja abonades amb la principal o que ja són en aquest estat no es toquen
                if not sibling.is_suppressed and (not sibling.status or sibling.status.token != status_token):
                    self._update_invoice(sibling, dict(shared))
        return result

    def _update_invoice(self, instance, validated_data):
        user = self.context['request'].user
        status_token = validated_data.pop('status_token', None)
        delete_payments = validated_data.pop('delete_payments', False)
        exclude_from_claims = validated_data.pop('exclude_from_claims', False)
        cancels_invoice = False
        payments = instance.payments.all()
        
        do_confirm = False
        
        # Un canvi de mètode de pagament per aquí també ha de quedar a l'historial: si no, l'avís
        # d'un canvi anterior del sistema podria tornar a sortir (payment_method_alert_service).
        # Abans de l'anul·lació, que retorna sense passar pel final
        new_payment_type = validated_data.get('payment_type_final')
        if 'payment_type_final' in validated_data and new_payment_type != instance.payment_type_final:
            log_invoice_data_change(user, instance, None, new_payment_type)
        
        if status_token:
            cancelled_token = ConfigProject.objects.get(token='invoice_status_cancelled_token').value
            dropped_token = ConfigProject.objects.get(token='invoice_status_dropped_token').value
            status = InvoiceStatus.objects.get(token=status_token)
            # Una factura emesa no es pot anul·lar només canviant-ne l'estat: cal l'abonament (FR),
            # igual que a /billing/invoice/{id}/return/. Es retorna el saldo cobrat al moneder,
            # com feia check_cancel_invoice quan aquest camí només canviava l'estat.
            if status_token in [cancelled_token, dropped_token] and invoice_needs_return(instance):
                for attr, value in validated_data.items():
                    setattr(instance, attr, value)
                returned_too = siblings_to_return(instance) if instance.settlement_id else []
                suppress_invoice(
                    instance, user, return_paid_total=True, target_status=status,
                    exclude_from_claims=exclude_from_claims,
                )
                notify_cancelled_invoices([instance] + returned_too)
                return instance
            invoice_status_irrecoverable_token = ConfigProject.objects.get(token='invoice_status_irrecoverable_token').value
            invoice_status_endowment_token = ConfigProject.objects.get(token='invoice_status_endowment_token').value
            invoice_status_paid_token = ConfigProject.objects.get(token='invoice_status_paid_token').value
            invoice_status_confirmed_token = ConfigProject.objects.get(token='invoice_status_confirmed_token').value
            if status_token == invoice_status_irrecoverable_token:
                payment_status_irrecoverable_token = ConfigProject.objects.get(token='payment_status_irrecoverable_token').value
                payment_status_irrecoverable = PaymentStatus.objects.get(token=payment_status_irrecoverable_token)
                for payment in payments:
                    if payment.status != payment_status_irrecoverable:
                        log_payment_status(payment, payment_status_irrecoverable, user)
                payments.update(status=payment_status_irrecoverable)
                instance.is_active = False
            elif status_token == invoice_status_endowment_token:
                payment_status_endowment_token = ConfigProject.objects.get(token='payment_status_endowment_token').value
                payment_status_endowment = PaymentStatus.objects.get(token=payment_status_endowment_token)
                for payment in payments:
                    if payment.status != payment_status_endowment:
                        log_payment_status(payment, payment_status_endowment, user)
                payments.update(status=payment_status_endowment)
                instance.is_active = False
            elif status_token == invoice_status_confirmed_token and (not instance.status or instance.status.token != invoice_status_confirmed_token) and len(instance.payments.all()) == 0:
                do_confirm = True
            
            change_status_logger(user, instance, status)
            instance.status = status
            cancels_invoice = status_token in [cancelled_token, dropped_token]
            if status.token == cancelled_token:
                notify_cancelled_invoices([instance])
        
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if 'due_date' in validated_data:
            # El termini tardà (recàrrec) segueix el nou venciment
            refresh_late_payment_due_date(instance)
        
        instance.save()
        if cancels_invoice and exclude_from_claims:
            exclude_invoice_from_open_claims(instance, user)
        if delete_payments:
            
            payments.update(is_active=False)
        if do_confirm:
            confirm_invoice(instance)
        return instance
    
class InvoiceLogSerializer(serializers.ModelSerializer):
    user = UserMinimalSerializer(read_only=True)
    
    class Meta:
        model = InvoiceLog
        fields = [
            'id',
            'created_at',
            'field_name',
            'old_value',
            'new_value',
            'operation_token',
            'user'
        ]