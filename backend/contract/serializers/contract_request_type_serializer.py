from django.db import transaction
from rest_framework import serializers
from django_filters import rest_framework as filters

from contract.serializers.clause_template_serializer import ClauseTemplateSerializer
from pricing.serializers.price_rate_serializer import PriceRateSerializer
from ..models import ( ContractRequest, ContractRequestType )
from .value_objects_serializer import ContractRequestDocumentationTypeSerializer, VariableTypeSerializer
from order.serializers.value_objects_serializer import OrderTypeSerializer
from service.serializers.value_objects_serializer import MeterCaliberSerializer, SupplyPointTypeSerializer

class ContractRequestTypeSerializer(serializers.ModelSerializer):
    
    variable_types = VariableTypeSerializer(many=True, read_only=True, required=False, allow_null=True)
    documentation_types = ContractRequestDocumentationTypeSerializer(many=True, read_only=True, required=False, allow_null=True)
    order_types = OrderTypeSerializer(many=True, read_only=True, required=False, allow_null=True)
    change_of_name_order_types = OrderTypeSerializer(many=True, read_only=True, required=False, allow_null=True)
    clause_templates = serializers.SerializerMethodField()
    supply_point_types = SupplyPointTypeSerializer(many=True, read_only=True, required=False, allow_null=True)
    meter_calibers = MeterCaliberSerializer(many=True, read_only=True, required=False, allow_null=True)
    
    registration_price_rates = serializers.SerializerMethodField()
    change_of_name_registration_price_rates = serializers.SerializerMethodField()
    price_rates = serializers.SerializerMethodField()
    #write only
    variable_types_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    order_types_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    change_of_name_order_types_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    clause_templates_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    supply_point_types_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    meter_calibers_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    default_clause_templates_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    price_rates_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    registration_price_rates_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)
    change_of_name_registration_price_rates_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False, allow_null=True)

    
    class Meta:
        model = ContractRequestType
        fields = '__all__'


    def get_registration_price_rates(self, obj):
        return PriceRateSerializer(obj.registration_price_rates.filter(product__origin__token="contracte"), many=True).data

    def get_change_of_name_registration_price_rates(self, obj):
        return PriceRateSerializer(obj.change_of_name_registration_price_rates.filter(product__origin__token="contracte"), many=True).data

    def get_price_rates(self, obj):
        return PriceRateSerializer(obj.price_rates.filter(product__origin__token="aigua"), many=True).data

    def get_clause_templates(self, obj):
        # Logically deleted templates are hidden from the type and not copied into new requests
        data = ClauseTemplateSerializer(obj.clause_templates.filter(is_active=True), many=True).data
        default_ids = set(obj.default_clause_templates.values_list('id', flat=True))
        return [{**item, 'is_default': item['id'] in default_ids} for item in data]

    
    # Camps d'escriptura amb els ids de cada relació M2M del tipus
    RELATION_IDS_FIELDS = {
        'variable_types_ids': 'variable_types',
        'order_types_ids': 'order_types',
        'change_of_name_order_types_ids': 'change_of_name_order_types',
        'clause_templates_ids': 'clause_templates',
        'supply_point_types_ids': 'supply_point_types',
        'meter_calibers_ids': 'meter_calibers',
        'default_clause_templates_ids': 'default_clause_templates',
        'price_rates_ids': 'price_rates',
        'registration_price_rates_ids': 'registration_price_rates',
        'change_of_name_registration_price_rates_ids': 'change_of_name_registration_price_rates',
    }

    def validate(self, attrs):
        # Un id que no existeix a la relació ha de ser un 400, no un IntegrityError (500) en desar
        errors = {}
        for field, relation in self.RELATION_IDS_FIELDS.items():
            ids = attrs.get(field)
            if not ids:
                continue
            related_model = ContractRequestType._meta.get_field(relation).related_model
            existing = set(related_model.objects.filter(pk__in=ids).values_list('pk', flat=True))
            missing = sorted(set(ids) - existing)
            if missing:
                errors[field] = [f"Els ids {missing} no existeixen."]
        if errors:
            raise serializers.ValidationError(errors)
        return super().validate(attrs)

    def _pop_relation_ids(self, validated_data):
        return {relation: validated_data.pop(field, None) for field, relation in self.RELATION_IDS_FIELDS.items()}

    def _set_relations(self, instance, relation_ids):
        for relation, ids in relation_ids.items():
            if ids is not None:
                getattr(instance, relation).set(ids)
        # A default clause must belong to the type's clauses
        instance.default_clause_templates.set(
            instance.default_clause_templates.filter(id__in=instance.clause_templates.values('id'))
        )

    @transaction.atomic
    def create(self, validated_data):
        relation_ids = self._pop_relation_ids(validated_data)
        instance = super().create(validated_data)
        self._set_relations(instance, relation_ids)
        return instance

    @transaction.atomic
    def update(self, instance, validated_data):
        relation_ids = self._pop_relation_ids(validated_data)
        instance = super().update(instance, validated_data)
        self._set_relations(instance, relation_ids)
        instance.save()
        return instance


class ContractRequestTypeListSerializer(serializers.ModelSerializer):
    
    class Meta:
        model = ContractRequestType
        fields = '__all__'
