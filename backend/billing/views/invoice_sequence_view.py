from rest_framework import viewsets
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
