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


def _claim_status_tokens():
    tokens = dict(ConfigProject.objects.filter(token__in=[
        'payment_status_paid_token',
        'claim_request_status_finalized_token',
        'claim_request_status_cancelled_token',
    ]).values_list('token', 'value'))
    return (
        tokens.get('payment_status_paid_token'),
        {tokens.get('claim_request_status_finalized_token'), tokens.get('claim_request_status_cancelled_token')} - {None},
    )


# Vista per excloure contractes d'una reclamació, o tornar-los a incloure (`include`)
# Marca com exclosos tots els pagaments dels contractes indicats dins la reclamació: un contracte,
# una llista (p. ex. el que surt amb el filtre de la pantalla) o tots els d'uns titulars.
# Deixa un registre per contracte per mantenir l'històric dels canvis.

class ExcludeContractViewSet(APIView):
    permission_classes = [IsAuthenticated, CanChangeClaimRequest]
    queryset = ClaimRequest.objects.all().order_by('-created_at')

    def get(self, request, *args, **kwargs):
        return Response({"message": "Aquesta vista només accepta mètodes POST"}, status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def post(self, request, *args, **kwargs):
        serializer = ExcludeContractSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        # Tot dins una transacció i amb la gestió bloquejada: dues peticions sobre la mateixa
        # gestió es fan una darrere l'altra (cap reinclusió en una gestió que s'acaba de
        # finalitzar ni registres repetits per una doble exclusió).
        with transaction.atomic():
            return self._apply(request, serializer.validated_data)

    def _apply(self, request, data):
        contract_ids = data['contract_ids']
        holder_ids = data['holder_ids']
        include = data['include']

        claim_request = ClaimRequest.objects.select_for_update().filter(id=data['request_id']).first()
        if not claim_request:
            return Response({"error": "La reclamació no existeix"}, status=status.HTTP_404_NOT_FOUND)

        paid_token, closed_status_tokens = _claim_status_tokens()
        # Una gestió tancada no es toca: per excloure o tornar a incloure, primer se n'ha de canviar l'estat
        if claim_request.status and claim_request.status.token in closed_status_tokens:
            return Response(
                {"error": "La gestió està finalitzada o cancel·lada: canvia'n l'estat per excloure o incloure contractes"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        claim_payments = ClaimRequestPayment.objects.filter(claim_request=claim_request)

        # Tot el que es demana ha de ser a la gestió: si no, no es canvia res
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

        # Només els que canvien: en excloure, els inclosos; en tornar a incloure, els exclosos
        to_change = claim_payments.filter(
            Q(contract_id__in=contract_ids) | Q(contract__holder_id__in=holder_ids),
            is_excluded=include,
        )
        if include:
            # Els pagaments ja cobrats es queden exclosos: no hi ha res a reclamar
            to_change = to_change.filter(is_paid=False).exclude(payment__invoice__is_unpaid_blocked=True)
            if paid_token:
                to_change = to_change.exclude(payment__status__token=paid_token)

        from logger.models import LogClaimRequestContractChange
        user = request.user
        contract_field = 'included_contract_id' if include else 'deleted_contract_id'

        changed_contract_ids = set(to_change.values_list('contract_id', flat=True))
        updated_count = to_change.update(is_excluded=not include)
        LogClaimRequestContractChange.objects.bulk_create([
            LogClaimRequestContractChange(object=claim_request, user=user, **{contract_field: contract_id})
            for contract_id in changed_contract_ids
        ])

        if not include:
            # Si ja no queda res per cobrar, la gestió es finalitza; es deixa constància del canvi d'estat
            previous_status = claim_request.status
            check_paid_claim_request(claim_request, paid_token)
            if previous_status and claim_request.status_id != previous_status.id:
                LogClaimRequestContractChange.objects.create(
                    object=claim_request, previous_status=previous_status,
                    current_status=claim_request.status, user=user,
                )

        return Response({
            "updated_count": updated_count,
            "changed_contracts": len(changed_contract_ids),
        })
