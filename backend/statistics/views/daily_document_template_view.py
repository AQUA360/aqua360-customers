from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import OrderingFilter, SearchFilter
from statistics.models import DailyDocumentTemplate
from statistics.serializers import DailyDocumentTemplateSerializer, DailyDocumentTemplateListSerializer, DailyDocumentTemplateSaveSerializer
from statistics.permissions import StatisticsPermission


class DailyDocumentTemplateViewSet(viewsets.ModelViewSet):
    
    queryset = DailyDocumentTemplate.objects.all().order_by('-created_at')
    serializer_class = DailyDocumentTemplateSerializer
    permission_classes = [IsAuthenticated, StatisticsPermission]
    filter_backends = [DjangoFilterBackend, OrderingFilter, SearchFilter]
    ordering_fields = ['type', 'created_at', 'token', 'name']
    
    def get_queryset(self):
        qs = super().get_queryset()
        if self.action in ('retrieve', 'list'):
            qs = qs.select_related('available_report', 'available_report__section', 'integration').prefetch_related(
                'notify_users',
                'notify_groups',
            )
        return qs

    def get_serializer_class(self):
        if self.action == 'list':
            return DailyDocumentTemplateListSerializer
        elif self.action == 'retrieve':
            return DailyDocumentTemplateSerializer
        return DailyDocumentTemplateSaveSerializer
    
    @action(detail=False, methods=['get'], url_path='integrations')
    def integrations(self, request):
        """Integracions seleccionables en lloc d'un informe (poden crear lots diaris)."""
        from integrations.utils.send_batch_providers import providers_with_daily_batches
        return Response([
            {'id': p.id, 'token': p.token, 'name': p.name}
            for p in providers_with_daily_batches()
        ])

    def get_permissions(self):
        if self.action == 'permissions':
            return [IsAuthenticated()]
        return super().get_permissions()
