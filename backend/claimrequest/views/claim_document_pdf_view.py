import logging

from celery.result import AsyncResult
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from claimrequest.models import ClaimRequest
from claimrequest.permissions import ClaimRequestPermission
from claimrequest.tasks import generate_claim_documents_pdf

logger = logging.getLogger(__name__)


class ClaimDocumentPDFDownloadViewSet(APIView):
    """
    PDF amb les cartes de la reclamació, generat en segon pla.

    PUT llança la tasca i torna el task_id (202). GET ?task_id=... en torna l'estat i, quan
    és llest, el PDF en base64. Només el pot llegir qui l'ha demanat (o un superusuari).
    """
    permission_classes = [IsAuthenticated, ClaimRequestPermission]
    queryset = ClaimRequest.objects.all().order_by('-created_at')

    def put(self, request, id, *args, **kwargs):
        claim_request = get_object_or_404(ClaimRequest, id=id)

        step_id = request.data.get("step_id", None)
        if isinstance(step_id, bool) or not isinstance(step_id, (int, str)) or not str(step_id).isdigit():
            return Response({"error": "Cal indicar el pas (step_id)."}, status=status.HTTP_400_BAD_REQUEST)

        task = generate_claim_documents_pdf.delay(claim_request.id, int(step_id), request.user.id)
        return Response({
            "task_id": task.id,
            "status": "pending",
            "message": "Generant el PDF de la reclamació. Utilitza el task_id per comprovar l'estat.",
        }, status=status.HTTP_202_ACCEPTED)

    def get(self, request, id, *args, **kwargs):
        task_id = request.query_params.get('task_id')
        if not task_id:
            return Response({"error": "Cal proporcionar el paràmetre task_id"}, status=status.HTTP_400_BAD_REQUEST)

        task_result = AsyncResult(task_id)
        if task_result.state == 'FAILURE':
            logger.error("Error a la tasca del PDF de reclamació %s: %s", task_id, task_result.info)
            return Response({
                'status': task_result.state,
                'error': "No s'ha pogut generar el PDF de la reclamació.",
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        if task_result.state == 'SUCCESS':
            result = dict(task_result.result or {})
            if result.get('requested_by') != request.user.id and not request.user.is_superuser:
                return Response({'error': 'No autoritzat.'}, status=status.HTTP_403_FORBIDDEN)
            if result.get('status') != 'success':
                return Response({
                    'status': 'FAILURE',
                    'error': result.get('message') or "No s'ha pogut generar el PDF de la reclamació.",
                }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
            return Response({
                'status': 'SUCCESS',
                'filename': result.get('filename'),
                'pdf': result.get('pdf'),
            })

        return Response({'status': task_result.state, 'task_id': task_id})
