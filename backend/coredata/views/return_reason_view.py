# coredata/views/return_reason_view.py
from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated

from coredata.models import ReturnReason
from coredata.permissions import ReturnReasonPermission
from coredata.serializers import ReturnReasonSerializer


class ReturnReasonViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ReturnReason.objects.all()
    serializer_class = ReturnReasonSerializer
    permission_classes = [IsAuthenticated, ReturnReasonPermission]
