from django.utils import timezone
from django.utils.translation import gettext
from rest_framework import serializers

from auth.serializers import UserMinimalSerializer
from coredata.models import ConfigProject
from .models import *

class DocumentSerializer(serializers.ModelSerializer):
    class Meta:
        model = SupplyPointConsumption
        fields = '__all__'
class BillingReportSerializer(serializers.ModelSerializer):
    class Meta:
        model = BillingReport
        fields = '__all__'
class ReportTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReportType
        fields = '__all__'

class GeneralReportSerializer(serializers.ModelSerializer):
    type = ReportTypeSerializer(read_only=True, required=False, allow_null=True)
    class Meta:
        model = GeneralReport
        fields = '__all__'

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # El nom de la secció (Facturació, Estadístiques...) és un text de la BD: es mostra en l'idioma de l'usuari
        if data.get('type') and data['type'].get('name'):
            data['type']['name'] = gettext(data['type']['name'])
        return data

class AccountingValueSerializer(serializers.ModelSerializer):
    class Meta:
        model = AccountingValue
        fields = '__all__'

class AccountingCodeSerializer(serializers.ModelSerializer):
    class Meta:
        model = AccountingCode
        fields = '__all__'

class AccountingCodeGroupedSerializer(serializers.ModelSerializer):
    values = serializers.SerializerMethodField()
    class Meta:
        model = AccountingCode
        fields = '__all__'

    def get_values(self, obj):
        return AccountingValueSerializer(obj.values.all().order_by('token'), many=True).data

class BillingConsumptionSerializer(serializers.ModelSerializer):
    class Meta:
        model = BillingConsumption
        fields = '__all__'


class ReadingBatchExportColumnSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReadingBatchExportColumn
        fields = "__all__"


class ReadingBatchExportColumnSyncItemSerializer(serializers.ModelSerializer):
    """Payload row for POST …/reading-batch-export-column/sync/ (full table replace)."""

    class Meta:
        model = ReadingBatchExportColumn
        fields = ("name", "value", "position")

class ReadingBatchImportColumnSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReadingBatchImportColumn
        fields = "__all__"

class ReadingBatchImportTemplateSerializer(serializers.ModelSerializer):
    columns = ReadingBatchImportColumnSerializer(many=True, read_only=True)
    class Meta:
        model = ReadingBatchImportTemplate
        fields = "__all__"
class ReadingBatchImportColumnSyncItemSerializer(serializers.ModelSerializer):
    """Payload row for POST …/reading-batch-import-column/sync/ (per-template replace)."""

    class Meta:
        model = ReadingBatchImportColumn
        fields = ("original_name", "mapped_name")

class AvailableReportSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()
    description = serializers.SerializerMethodField()
    download_button_name = serializers.SerializerMethodField()
    section_name = serializers.SerializerMethodField()
    section_token = serializers.CharField(source='section.token', read_only=True, allow_null=True)
    
    class Meta:
        model = AvailableReport
        fields = [
            'id', 'name', 'description', 'is_active', 'function_name', 
            'section', 'section_name', 'section_token', 
            'download_button_name', 'has_custom_config', 'required_fields', 'position',
            'submission_channel', 'allow_pdf_export',
        ]

    def get_name(self, obj):
        from django.utils.translation import gettext as _, override
        from django.conf import settings
        with override(settings.LANGUAGE_CODE):
            return _(obj.name) if obj.name else ""

    def get_description(self, obj):
        from django.utils.translation import gettext as _, override
        from django.conf import settings
        with override(settings.LANGUAGE_CODE):
            return _(obj.description) if obj.description else ""

    def get_download_button_name(self, obj):
        from django.utils.translation import gettext as _, override
        from django.conf import settings
        with override(settings.LANGUAGE_CODE):
            return _(obj.download_button_name) if obj.download_button_name else ""

    def get_section_name(self, obj):
        from django.utils.translation import gettext as _, override
        from django.conf import settings
        if obj.section and obj.section.name:
            with override(settings.LANGUAGE_CODE):
                return _(obj.section.name)
        return ""

class DailyDocumentStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = DailyDocumentStatus
        fields = '__all__'


class DailyDocumentSubmissionStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = DailyDocumentSubmissionStatus
        fields = '__all__'

class GroupMinimalSerializer(serializers.ModelSerializer):
    class Meta:
        from django.contrib.auth.models import Group
        model = Group
        fields = ['id', 'name']


class DailyDocumentTemplateListSerializer(serializers.ModelSerializer):
    
    available_report_name = serializers.CharField(source='available_report.name', read_only=True)
    integration_name = serializers.CharField(source='integration.name', read_only=True)
    
    class Meta:
        model = DailyDocumentTemplate
        fields = '__all__'
        
class DailyDocumentTemplateSerializer(serializers.ModelSerializer):
    
    available_report = AvailableReportSerializer(read_only=True, required=False, allow_null=True)
    integration_name = serializers.CharField(source='integration.name', read_only=True)
    integration_token = serializers.CharField(source='integration.token', read_only=True)
    notify_users = UserMinimalSerializer(many=True, read_only=True)
    notify_groups = GroupMinimalSerializer(many=True, read_only=True)
    
    class Meta:
        model = DailyDocumentTemplate
        fields = '__all__'
        
class DailyDocumentTemplateSaveSerializer(serializers.ModelSerializer):
    
    available_report_id = serializers.IntegerField(required=False, allow_null=True)
    user_ids = serializers.ListField(
        child=serializers.IntegerField(), write_only=True, required=False
    )
    group_ids = serializers.ListField(
        child=serializers.IntegerField(), write_only=True, required=False
    )
    
    class Meta:
        model = DailyDocumentTemplate
        exclude = ('notify_users', 'notify_groups')

    def validate(self, attrs):
        periodicity = attrs.get(
            'periodicity',
            getattr(self.instance, 'periodicity', DailyDocumentTemplate.PERIODICITY_DAILY),
        )
        weekday = attrs.get('weekday', getattr(self.instance, 'weekday', None) if self.instance else None)
        month_day = attrs.get('month_day', getattr(self.instance, 'month_day', None) if self.instance else None)
        interval_days = attrs.get(
            'interval_days',
            getattr(self.instance, 'interval_days', None) if self.instance else None,
        )
        period_anchor_date = attrs.get(
            'period_anchor_date',
            getattr(self.instance, 'period_anchor_date', None) if self.instance else None,
        )

        # Una plantilla genera el fitxer d'un informe O els lots d'una integració.
        has_report = bool(self.initial_data.get('available_report_id')) if 'available_report_id' in self.initial_data \
            else bool(self.instance and self.instance.available_report_id)
        has_integration = attrs['integration'] is not None if 'integration' in attrs \
            else bool(self.instance and self.instance.integration_id)
        if has_report and has_integration:
            raise serializers.ValidationError('Choose either an available report or an integration, not both.')
        if not has_report and not has_integration:
            raise serializers.ValidationError('An available report or an integration is required.')

        if periodicity == DailyDocumentTemplate.PERIODICITY_WEEKLY:
            if weekday is None or weekday < 0 or weekday > 6:
                raise serializers.ValidationError({'weekday': 'Weekday (0=Mon … 6=Sun) is required for weekly periodicity.'})
            attrs['month_day'] = None
            attrs['interval_days'] = None
            attrs['period_anchor_date'] = None
        elif periodicity == DailyDocumentTemplate.PERIODICITY_MONTHLY:
            if month_day is None or month_day < 1 or month_day > 31:
                raise serializers.ValidationError({'month_day': 'Day of month (1–31) is required for monthly periodicity.'})
            attrs['weekday'] = None
            attrs['interval_days'] = None
            attrs['period_anchor_date'] = None
        elif periodicity == DailyDocumentTemplate.PERIODICITY_EVERY_X_DAYS:
            if not interval_days or interval_days < 1:
                raise serializers.ValidationError({'interval_days': 'Interval days must be at least 1.'})
            if not period_anchor_date:
                raise serializers.ValidationError({'period_anchor_date': 'Anchor date is required for every-X-days periodicity.'})
            attrs['weekday'] = None
            attrs['month_day'] = None
        else:
            attrs['weekday'] = None
            attrs['month_day'] = None
            attrs['interval_days'] = None
            attrs['period_anchor_date'] = None
            attrs['periodicity'] = DailyDocumentTemplate.PERIODICITY_DAILY

        return attrs
    
    def _apply_notify_targets(self, instance, user_ids=None, group_ids=None):
        from django.contrib.auth.models import Group, User
        if user_ids is not None:
            instance.notify_users.set(User.objects.filter(id__in=user_ids))
        if group_ids is not None:
            instance.notify_groups.set(Group.objects.filter(id__in=group_ids))

    def create(self, validated_data):
        user = self.context['request'].user
        user_ids = validated_data.pop('user_ids', None)
        group_ids = validated_data.pop('group_ids', None)
            
        available_report_id = validated_data.pop('available_report_id', None)
        available_report = None
        now = timezone.now()
        if available_report_id:
            available_report = AvailableReport.objects.get(id=available_report_id)
            validated_data['available_report'] = available_report
        if available_report:
            token = f"{available_report.function_name}_{now.strftime('%Y%m%d')}"
            if user and user.username:
                token += f"_{user.username}"
            validated_data['token'] = token

        instance = super().create(validated_data)
        if not available_report and instance.integration_id:
            # <provider>_<username>_<YYYYMMDD><ID>: l'id fa el token únic.
            token = instance.integration.token
            if user and user.username:
                token += f"_{user.username}"
            instance.token = f"{token}_{now.strftime('%Y%m%d')}{instance.id}"
            instance.save(update_fields=['token'])
        self._apply_notify_targets(instance, user_ids, group_ids)
        return instance
    
    def update(self, instance, validated_data):
        user_ids = validated_data.pop('user_ids', None)
        group_ids = validated_data.pop('group_ids', None)
        available_report_id = validated_data.pop('available_report_id', None)
        if available_report_id:
            available_report = AvailableReport.objects.get(id=available_report_id)
            instance.available_report = available_report
            instance.integration = None
        elif validated_data.get('integration'):
            instance.available_report = None
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        self._apply_notify_targets(instance, user_ids, group_ids)
        return instance

class DailyDocumentSerializer(serializers.ModelSerializer):
    
    status = DailyDocumentStatusSerializer(read_only=True, required=False, allow_null=True)
    submission_status = DailyDocumentSubmissionStatusSerializer(read_only=True, required=False, allow_null=True)
    template = DailyDocumentTemplateSerializer(read_only=True, required=False, allow_null=True)
    
    completed_by = UserMinimalSerializer(read_only=True, required=False, allow_null=True)
    cancelled_by = UserMinimalSerializer(read_only=True, required=False, allow_null=True)
    document = serializers.SerializerMethodField()
    
    class Meta:
        model = DailyDocument
        fields = '__all__'
        
    def get_document(self, obj):
        from documentmanager.serializers import DocumentSerializer
        if obj.document:
            return DocumentSerializer(obj.document).data
        return None

    def update(self, instance, validated_data):
        user = self.context['request'].user
        if 'is_completed' in validated_data and validated_data['is_completed']:
            completed_status_token = ConfigProject.objects.get(token='daily_document_status_completed_token').value
            validated_data['status'] = DailyDocumentStatus.objects.get(token=completed_status_token)
            validated_data['completed_by'] = user
        elif 'cancelled_observation' in validated_data:
            cancelled_status_token = ConfigProject.objects.get(token='daily_document_status_cancelled_token').value
            validated_data['status'] = DailyDocumentStatus.objects.get(token=cancelled_status_token)
            validated_data['cancelled_by'] = user
            validated_data['cancelled_at'] = timezone.now()
        
        return super().update(instance, validated_data)

class DailyDocumentListSerializer(serializers.ModelSerializer):
    
    status_name = serializers.CharField(source='status.name', read_only=True)
    status_color = serializers.CharField(source='status.color', read_only=True)
    submission_status = DailyDocumentSubmissionStatusSerializer(read_only=True, required=False, allow_null=True)
    template_name = serializers.CharField(source='template.name', read_only=True)
    completed_by_name = serializers.CharField(source='completed_by.username', read_only=True)
    cancelled_by_name = serializers.CharField(source='cancelled_by.username', read_only=True)
    document_name = serializers.CharField(source='document.document_name', read_only=True)
    
    class Meta:
        model = DailyDocument
        exclude = ('submission_response',)

class CustomReportSerializer(serializers.ModelSerializer):
    """Informe personalitzat (consulta SQL desada de django-sql-explorer)."""

    created_by = serializers.SerializerMethodField()
    params = serializers.SerializerMethodField()
    run_count = serializers.IntegerField(read_only=True, default=0)
    last_run_at = serializers.DateTimeField(read_only=True, default=None)

    class Meta:
        from explorer.models import Query

        model = Query
        fields = ['id', 'title', 'description', 'sql', 'created_by', 'created_at', 'params', 'run_count', 'last_run_at']
        read_only_fields = ['id', 'created_by', 'created_at', 'params', 'run_count', 'last_run_at']

    def get_created_by(self, instance):
        user = instance.created_by_user
        if not user:
            return None
        return user.get_full_name() or user.username

    def get_params(self, instance):
        from .utils.custom_report_service import get_params
        return get_params(instance.sql)

    def validate_sql(self, value):
        from .utils.custom_report_service import CustomReportError, validate_sql
        try:
            validate_sql(value)
        except CustomReportError as exc:
            raise serializers.ValidationError(exc.public_message)
        return value.strip()
