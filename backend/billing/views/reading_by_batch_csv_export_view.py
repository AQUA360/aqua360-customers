import datetime
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework import status

from billing.tasks import export_readings_by_batch_csv_task
import logging
from billing.permissions import CanViewReadingExports

logger = logging.getLogger(__name__)


class ReadingByBatchCSVExportView(APIView):
    """
    API endpoint that exports reading data by batch in CSV format.
    """
    permission_classes = [IsAuthenticated, CanViewReadingExports]

    def get(self, request, *args, **kwargs):
        batch_id = request.query_params.get('batch')
        
        if not batch_id:
            return Response({"error": "El paràmetre 'batch' és obligatori"}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            # Iniciar la tasca de Celery de manera asíncrona
            # Opcional: només les lectures d'una posició de ruta (posició directa del punt)
            route_position = request.query_params.get('route_position')
            route_position_id = int(route_position) if route_position and route_position.isdigit() else None
            task = export_readings_by_batch_csv_task.delay(batch_id, route_position_id)
            
            return Response(
                {"task_id": task.id}, 
                status=status.HTTP_202_ACCEPTED
            )
            
        except Exception as e:
            logger.exception("Error inesperat")
            return Response(
                {"error": "Error intern del servidor."}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )