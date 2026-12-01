from rest_framework.permissions import IsAuthenticated, DjangoModelPermissions
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

import logging

from django.db import transaction
from django.db.models import Q

from celery.result import AsyncResult
from django.http import QueryDict
from billing.utils.payment_service import check_paid_claim_request
from coredata.models import ConfigProject
from claimrequest.tasks import obtain_claim_request_data
from claimrequest.permissions import CanChangeClaimRequest, CanViewClaimRequestData
from ..models import ClaimRequest, ClaimRequestPayment
from ..serializers.claim_request_save_serializer import ExcludeContractSerializer

logger = logging.getLogger(__name__)


class ClaimManageViewSet(APIView):
    permission_classes = [IsAuthenticated, CanViewClaimRequestData]
    queryset = ClaimRequest.objects.all().order_by('-created_at')

    def post(self, request, *args, **kwargs):
        if isinstance(request.data, QueryDict):
            payload = {
                key: request.data.getlist(key)
                if len(request.data.getlist(key)) > 1
                else request.data.get(key)
                for key in request.data
            }
        else:
            payload = dict(request.data)
        # La tasca desa qui l'ha demanada al resultat: només ho pot llegir ell (o un superusuari).
        payload['_requested_by'] = request.user.id
        task = obtain_claim_request_data.delay(payload)
        return Response({
            "task_id": task.id,
            "status": "pending",
            "message": "Obtenint dades de reclamació. Utilitza el task_id per comprovar l'estat.",
        }, status=status.HTTP_202_ACCEPTED)

    def get(self, request, *args, **kwargs):
        task_id = request.query_params.get('task_id')
        if not task_id:
            return Response(
                {"error": "Cal proporcionar el paràmetre task_id"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        task_result = AsyncResult(task_id)
        if task_result.state == 'FAILURE':
            logger.error("Error a la tasca de dades de reclamació %s: %s", task_id, task_result.info)
            return Response({
                'status': task_result.state,
                'error': 'No s\'ha pogut obtenir les dades de la reclamació.',
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        if task_result.state == 'SUCCESS':
            result = dict(task_result.result or {})
            requested_by = result.pop('requested_by', None)
            if requested_by != request.user.id and not request.user.is_superuser:
                return Response({'error': 'No autoritzat.'}, status=status.HTTP_403_FORBIDDEN)
            return Response({
                'status': task_result.state,
                **result,
            })
        return Response({
            'status': task_result.state,
            'task_id': task_id,
        })


# Vista per excloure contractes d'una reclamació
# Marca com exclosos tots els pagaments dels contractes indicats dins la reclamació: un contracte,
# una llista (p. ex. el que surt amb el filtre de la pantalla) o tots els d'uns titulars.
# Deixa un registre per contracte exclòs per mantenir l'històric dels canvis.

class ExcludeContractViewSet(APIView):
    permission_classes = [IsAuthenticated, DjangoModelPermissions]
    queryset = ClaimRequest.objects.all().order_by('-created_at')

    def get(self, request, *args, **kwargs):
        return Response({"message": "Aquesta vista només accepta mètodes POST"}, status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def post(self, request, *args, **kwargs):
        serializer = ExcludeContractSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        request_id = serializer.validated_data['request_id']
        contract_ids = serializer.validated_data['contract_ids']
        holder_ids = serializer.validated_data['holder_ids']

        claim_request = ClaimRequest.objects.filter(id=request_id).first()
        if not claim_request:
            return Response({"error": "La reclamació no existeix"}, status=status.HTTP_404_NOT_FOUND)

        claim_payments = ClaimRequestPayment.objects.filter(claim_request=claim_request)

        # Tot el que es demana ha de ser a la gestió: si no, no s'exclou res
        found_contract_ids = set(
            claim_payments.filter(contract_id__in=contract_ids).values_list('contract_id', flat=True)
        )
        found_holder_ids = set(
            claim_payments.filter(contract__holder_id__in=holder_ids).values_list('contract__holder_id', flat=True)
        )
        if found_contract_ids != contract_ids or found_holder_ids != holder_ids:
            return Response(
                {"error": "Algun dels contractes o titulars no és a la gestió"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        to_exclude = claim_payments.filter(
            Q(contract_id__in=contract_ids) | Q(contract__holder_id__in=holder_ids),
            is_excluded=False,
        )

        from logger.models import LogClaimRequestContractChange
        user = request.user

        with transaction.atomic():
            excluded_contract_ids = set(to_exclude.values_list('contract_id', flat=True))
            updated_count = to_exclude.update(is_excluded=True)
            LogClaimRequestContractChange.objects.bulk_create([
                LogClaimRequestContractChange(object=claim_request, deleted_contract_id=contract_id, user=user)
                for contract_id in excluded_contract_ids
            ])

        try:
            payment_status_paid_token = ConfigProject.objects.get(token="payment_status_paid_token").value
            check_paid_claim_request(claim_request, payment_status_paid_token)
        except Exception:
            logger.exception("Error comprovant si la reclamació %s queda pagada", claim_request.id)

        return Response({
            "message": f"S'han exclòs {updated_count} pagaments de {len(excluded_contract_ids)} contractes",
            "updated_count": updated_count,
            "excluded_contracts": len(excluded_contract_ids),
        })
