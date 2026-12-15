# contract/views/contract_request_finalize_view.py

from django.utils.translation import gettext
from rest_framework import status, views
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, DjangoModelPermissions

from contract.models import ContractRequest,Contract
from coredata.models import ConfigProject
from order.models import OrderStatus
from ..utils.contract_service import contract_create
from ..utils.contract_service import ContractRequestUnpaidInvoiceError
from contract.serializers.contract_serializer import ContractSerializer
from contract.permissions import ContractRequestPermission, required_permission_class
from contract.utils.contract_request_service import contract_request_change_status

class ContractCreateView(views.APIView):
    # Modifica la sol·licitud i en crea el contracte: cal poder fer totes dues coses.
    permission_classes = [IsAuthenticated, ContractRequestPermission, required_permission_class('contract.add_contract')]
    def get_queryset(self):
        return Contract.objects.all()
    
    def put(self, request, contract_request_id):
        try:
            # Cridar la funció de servei
            contract = contract_create(request.user, contract_request_id)
            # Serialitzar el ContractRequest actualitzat
            serializer = ContractSerializer(contract)
            # passem el status del contract_request a finalitzat
            # 4. Actualitzar l'estat del ContractRequest
            contract_request = ContractRequest.objects.get(id=contract_request_id)
            contract_request_finalize_token_config = ConfigProject.objects.get(token='contract_request_finalize_token')
            if contract_request.status.token != contract_request_finalize_token_config.value:
                contract_request_change_status(request.user, contract_request, contract_request_finalize_token_config.value)

            return Response(serializer.data, status=status.HTTP_200_OK)
        except ContractRequest.DoesNotExist:
            return Response({"error": "ContractRequest no trobat."}, status=status.HTTP_404_NOT_FOUND)
        except ContractRequestUnpaidInvoiceError as e:
            return Response({
                "error": "La sol·licitud té una factura sense cobrar.",
                "errors": e.errors,
            }, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({"error": gettext("An unexpected error has occurred.")}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
