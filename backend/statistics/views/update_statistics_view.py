from celery.result import AsyncResult
from django.core.cache import cache
import logging

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from django.utils.translation import gettext_lazy as _
from ..permissions import (
    BillingConsumptionBackfillPermission,
    DailyConsumptionUpdatePermission,
    StatisticsReadPermission,
)
from ..tasks import calculate_median_consumption, backfill_billing_consumption
from ..throttles import HeavyProcessThrottle

logger = logging.getLogger(__name__)

LOCK_SECONDS = 15 * 60


def launch_exclusive(lock_key, task):
    """Llança la tasca només si l'anterior (mateix procés) ja ha acabat.

    Retorna (id, True) si l'ha llançat o (id de la que ja corre, False).
    """
    running_id = cache.get(lock_key)
    if running_id and not AsyncResult(running_id).ready():
        return running_id, False
    result = task.delay()
    cache.set(lock_key, result.id, LOCK_SECONDS)
    return result.id, True


def already_running_response(task_id):
    return Response(
        {
            "task_id": task_id,
            "message": _("Aquest procés ja s'està executant."),
        },
        status=status.HTTP_409_CONFLICT,
    )

class TriggerDailyConsumptionUpdate(APIView):
    """
    Endpoint per llançar manualment el càlcul de estadístiques de consum diari (ContractConsumption)
    sense esperar al procés automàtic mensual. Recalcula els consums de tots els contractes:
    demana poder modificar-los, té un límit d'execucions i no es pot llançar si ja corre.
    """
    permission_classes = [IsAuthenticated, DailyConsumptionUpdatePermission]
    throttle_classes = [HeavyProcessThrottle]

    def post(self, request, *args, **kwargs):
        # Llançem la tasca de celery en segon pla
        task_id, launched = launch_exclusive('statistics:daily-consumption-task', calculate_median_consumption)
        if not launched:
            return already_running_response(task_id)
        logger.info('Recàlcul de consums diaris llançat per l\'usuari %s', request.user.pk)
        return Response(
            {
                "task_id": task_id,
                "message": _("S'ha iniciat el procés de recàlcul de consums diaris en segon pla.")
            },
            status=status.HTTP_202_ACCEPTED
        )

class TaskStatusView(APIView):
    """
    Retorna l'estat i el progrés d'una tasca Celery pel seu task_id.
    """
    permission_classes = [IsAuthenticated, StatisticsReadPermission]

    def get(self, request, task_id, *args, **kwargs):
        res = AsyncResult(task_id)

        if res.state == 'PROGRESS' and res.info:
            current = res.info.get('current', 0)
            total = res.info.get('total', 0)
            percent = float(res.info.get('percent', 0.0))
        elif res.state == 'SUCCESS':
            current = None
            total = None
            percent = 100.0
        else:
            current = 0
            total = 0
            percent = 0.0

        return Response({
            'task_id': task_id,
            'state': res.state,
            'current': current,
            'total': total,
            'percent': percent,
        })


class TriggerBillingConsumptionBackfill(APIView):
    """
    Endpoint per llançar el backfill de factures (BillingConsumption) que falten per processar.
    Demana poder modificar-les, té un límit d'execucions i no es pot llançar si ja corre.
    """
    permission_classes = [IsAuthenticated, BillingConsumptionBackfillPermission]
    throttle_classes = [HeavyProcessThrottle]

    def post(self, request, *args, **kwargs):
        # Llançem la tasca de celery en segon pla
        task_id, launched = launch_exclusive('statistics:billing-backfill-task', backfill_billing_consumption)
        if not launched:
            return already_running_response(task_id)
        logger.info('Backfill de consums de facturació llançat per l\'usuari %s', request.user.pk)
        return Response(
            {
                "task_id": task_id,
                "message": _("S'ha iniciat el procés d'actualització de dades de facturació en segon pla.")
            },
            status=status.HTTP_202_ACCEPTED
        )
