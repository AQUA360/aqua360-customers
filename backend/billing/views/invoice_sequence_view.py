from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated

from billing.models import InvoiceSequence
from billing.serializers.value_objects_serializer import InvoiceSequenceSerializer
from billing.permissions import InvoicePermission


# Només lectura: el comptador d'una sèrie no es pot reiniciar ni abaixar des de l'API.
# Només puja en numerar factures (o el corregeix el watchdog, que mai el baixa).
class InvoiceSequenceViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = InvoiceSequence.objects.all().order_by('prefix')
    serializer_class = InvoiceSequenceSerializer
    permission_classes = [IsAuthenticated, InvoicePermission]

    @action(detail=False, methods=['get'], url_path='desynced')
    def desynced(self, request):
        """Comptadors per sota del número màxim ja emès amb el seu prefix (només consulta)."""
        from watchdog.services import find_desynced_invoice_sequences
        return Response([
            {
                'prefix': item['prefix'],
                'last_number': item['last_number'],
                'max_number': item['max_number'],
                'max_serie_final': item['max_serie_final'],
            }
            for item in find_desynced_invoice_sequences()
        ])
