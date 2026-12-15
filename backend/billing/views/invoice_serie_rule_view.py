from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from billing.models import InvoiceSerieRule
from billing.permissions import InvoicePermission
from billing.serializers.value_objects_serializer import InvoiceSerieRuleSerializer
from billing.utils.invoice_serie_origin import is_serie_by_origin_disabled

DISABLED_MESSAGE = 'Les regles de sèrie estan desactivades en aquesta instal·lació.'


class InvoiceSerieRuleViewSet(viewsets.ModelViewSet):
    """Regles que trien la sèrie de numeració. Amb numeració pròpia de la instal·lació
    (`invoice_serie_by_origin_disabled`) només es poden consultar."""
    queryset = InvoiceSerieRule.objects.select_related(
        'serie', 'origin', 'invoice_type', 'product'
    ).order_by('position', 'id')
    serializer_class = InvoiceSerieRuleSerializer
    permission_classes = [IsAuthenticated, InvoicePermission]

    def _ensure_enabled(self):
        if is_serie_by_origin_disabled():
            raise serializers.ValidationError({'detail': DISABLED_MESSAGE})

    def perform_create(self, serializer):
        self._ensure_enabled()
        serializer.save()

    def perform_update(self, serializer):
        self._ensure_enabled()
        serializer.save()

    def perform_destroy(self, instance):
        self._ensure_enabled()
        instance.delete()

    @action(detail=False, methods=['post'], url_path='update-positions')
    def update_positions(self, request):
        self._ensure_enabled()
        ids = request.data
        if not isinstance(ids, list):
            return Response({'detail': 'Cal una llista d\'ids.'}, status=status.HTTP_400_BAD_REQUEST)
        for position, rule_id in enumerate(ids, start=1):
            InvoiceSerieRule.objects.filter(id=rule_id).update(position=position)
        return Response({'status': 'positions updated'}, status=status.HTTP_200_OK)
