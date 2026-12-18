from rest_framework import viewsets,status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, DjangoModelPermissions

from billing.models import InvoiceSerie
from billing.serializers.value_objects_serializer import InvoiceSerieSerializer
from billing.permissions import CustomersAccountWritePermission, InvoicePermission
from billing.utils.invoice_serie_rule_audit import log_change
class InvoiceSerieViewSet(viewsets.ModelViewSet):
    queryset = InvoiceSerie.objects.all().order_by('position')
    serializer_class = InvoiceSerieSerializer
    permission_classes = [IsAuthenticated, InvoicePermission, CustomersAccountWritePermission]
    
    @action(detail=False, methods=['get'], url_path='number-format-preview')
    def number_format_preview(self, request):
        """Vista prèvia d'un format de número (?format=...) i variables disponibles."""
        from billing.utils.invoice_number_format import (
            VARIABLE_EXAMPLES, InvoiceNumberFormatError, error_code, preview_number_format)
        variables = [{'token': key, 'example': example} for key, example in VARIABLE_EXAMPLES.items()]
        number_format = request.query_params.get('format', '')
        if not number_format:
            return Response({'variables': variables, 'preview': None, 'error': None})
        try:
            return Response({'variables': variables, 'error': None,
                             'preview': preview_number_format(number_format)})
        except InvoiceNumberFormatError as error:
            return Response({'variables': variables, 'preview': None, 'error': error_code(error)})

    # Les sèries marquen el prefix del número de factura: tots els canvis queden a
    # l'historial (`InvoiceSerieRuleLog`).
    @staticmethod
    def _label(serie):
        return f"{serie.token} · {serie.name}"

    def perform_create(self, serializer):
        serie = serializer.save()
        log_change(self.request.user, 'serie_created', f"Sèrie creada: {self._label(serie)}", serie=serie)

    def perform_update(self, serializer):
        before = {field: getattr(serializer.instance, field) for field in ('token', 'name', 'color', 'position', 'is_default', 'number_format')}
        serie = serializer.save()
        changes = [
            {'field': field, 'label': field, 'old': str(old), 'new': str(getattr(serie, field))}
            for field, old in before.items() if old != getattr(serie, field)
        ]
        if changes:
            log_change(self.request.user, 'serie_updated', f"Sèrie modificada: {self._label(serie)}",
                       changes=changes, serie=serie, affects=any(c['field'] == 'token' for c in changes))

    def perform_destroy(self, instance):
        label = self._label(instance)
        instance.delete()
        log_change(self.request.user, 'serie_deleted', f"Sèrie esborrada: {label}")

    @action(detail=False, methods=['post'], url_path='update-positions')
    def update_positions(self, request):
        updated_positions = []
        ids = request.data

        for new_position, id in enumerate(ids):
            instance = InvoiceSerie.objects.filter(id=id).first()
            if instance:
                instance.position = new_position
                instance.save()
                updated_positions.append({
                    'id': instance.id,
                    'position': instance.position,
                    'name': instance.name,
                    'is_default': instance.is_default
                })

        return Response({
            "status": "positions updated",
            "updated": updated_positions
        }, status=status.HTTP_200_OK)
    
    @action(detail=False, methods=['post'], url_path='update-default')
    def update_default(self, request):
        updated_items = []
        id = request.data

        # Validar que el ID existeix
        if not InvoiceSerie.objects.filter(id=id).exists():
            return Response({
                "status": "error",
                "message": "No valid ID provided."
            }, status=status.HTTP_400_BAD_BAD_REQUEST)

        # Marcar tots els ids com a no default
        InvoiceSerie.objects.update(is_default=False)

        # Després marcar el que toca com a default
        default_item = InvoiceSerie.objects.get(id=id)
        default_item.is_default = True
        default_item.save()
        updated_items.append({
            'id': default_item.id,
            'is_default': default_item.is_default
        })

        return Response({
            "status": "is_default updated",
            "updated": updated_items
        }, status=status.HTTP_200_OK)
