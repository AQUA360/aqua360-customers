from rest_framework import viewsets, status
from rest_framework.permissions import IsAuthenticated, DjangoModelPermissions
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import OrderingFilter
from rest_framework.response import Response
from rest_framework.decorators import action

from django.db import transaction
from django.db.models import Prefetch, F, CharField, Value
from django.db.models.functions import Concat

from django.conf import settings

from auth.permissions import PermissionManager
from service.filters.connection_filter import ConnectionFilter, annotate_supply_points_count
from coredata.models import PostalCode
from service.models import SupplyPoint, ConnectionObservation, Connection, ConnectionStatus, ClusterNozzleStatus, ConnectionInstallationType, ClusterNozzleType, ClusterStatus, Cluster, ClusterNozzle, ConnectionDocumentationType, ConnectionDocumentationFile, SupplyPointPlacement
from service.views.cluster_view import ClusterViewSet
from service.serializers.connection_serializer import ConnectionSaveSerializer, ConnectionSerializer, ConnectionListSerializer
from coredata.models import ConfigProject
from documentmanager.utils.main_utils import upload_document
from service.permissions import ConnectionModelPermission

class ConnectionViewSet(viewsets.ModelViewSet):
    """
    API endpoint that allows connection to be viewed or edited.
    """
    MAX_OCCUPIED_POSITIONS_TO_INDIVIDUAL = 1
    queryset = Connection.objects.filter(is_active=True).all()
    # serializer_class = ConnectionSerializer
    permission_classes = [IsAuthenticated, ConnectionModelPermission]
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_class = ConnectionFilter
    ordering_fields = ['token', 'installation_at','dma_name','exploitation_name','use_type_name','diameter_name','status_name',
                       'installation_type_name', 'supply_points_count']

    def get_queryset(self):
        queryset = super().get_queryset()
        queryset = queryset.annotate(
            status_token=F('status__name'),
            status_name=F('status__name'),
            exploitation_name=F('exploitation__name'),
            exploitation_token=F('exploitation__token'), 
            dma_name=F('dma__name'),
            diameter_name=F('diameter__name'),
            use_type_name=F('use_type__name'),
            installation_type_name=F('installation_type__name'),
        ).prefetch_related(
            Prefetch('observations', queryset=ConnectionObservation.objects.order_by('-created_at'))
        )
        if self.action == 'list':
            queryset = annotate_supply_points_count(queryset)
        return queryset
    
    def get_serializer_class(self):
        if self.request.method in ['GET']:
            if self.action == 'list':  # Corresponds to GET / (list view)
                return ConnectionListSerializer
            elif self.action == 'retrieve':  # Corresponds to GET /id (detail view)
                return ConnectionSerializer
        return ConnectionSaveSerializer
    
    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        instance.is_active = False
        instance.save()
        return Response(status=status.HTTP_204_NO_CONTENT)
    
    @action(detail=True, methods=['post'], url_path='activate')
    def activate(self, request, pk=None):
        """
        Activate a connection by changing its status.
        Expects 'status_id' in request data to specify the new status.
        """
        connection = self.get_object()
        
        # Get the new status ID from request data
        conn_status = ConnectionStatus.objects.get(token=ConfigProject.objects.get(token='connection_status_active_token').value)

        connection.status = conn_status
        connection.save()
        
        return Response({
            'message': f'Connection status updated',
        }, status=status.HTTP_200_OK)
        
    @action(detail=False, methods=['get'], url_path='check-duplicate-address')
    def check_duplicate_address(self, request):
        """Avís no bloquejant: escomeses/sol·licituds ja existents a la mateixa adreça exacta."""
        from service.permissions import can_read_service_model
        from service.utils.duplicate_address import find_duplicate_addresses
        params = request.query_params
        return Response(find_duplicate_addresses(
            params, 'connection', params.get('exclude_connection_id'), params.get('exclude_request_id'),
            include_connections=can_read_service_model(request.user, 'connection'),
            include_requests=can_read_service_model(request.user, 'connectionrequest')))

    @action(detail=False, methods=['get'], url_path='permissions')
    def permissions(self, request):
        pk = request.query_params.get('id')
        if pk:
            from django.contrib.auth.models import Group
            user_permissions = PermissionManager.get_model_permissions(request.user, 'group', 'auth')
            if not user_permissions['can_view'] or not user_permissions['can_change'] or not request.user.is_superuser:
                return Response( None, status=status.HTTP_403_FORBIDDEN )
            group = Group.objects.filter(id=pk).first()
            if not group:
                return Response( None, status=status.HTTP_404_NOT_FOUND )
            group_permissions = PermissionManager.get_model_group_permissions(group, 'connection')
            return Response(group_permissions, status=status.HTTP_200_OK)
        permissions = PermissionManager.get_model_permissions(request.user, 'connection', 'service')
        return Response(permissions, status=status.HTTP_200_OK)
    
    @action(detail=True, methods=['put'], url_path='convert-to-cluster')
    def convert_to_cluster(self, request, pk=None):
        connection = self.get_object()

        # Tot o res: si falla la creació de la bateria, l'escomesa no canvia de tipus
        with transaction.atomic():
            connection.installation_type = ConnectionInstallationType.objects.get(token='cluster')
            connection.save()

            cluster_status = ClusterStatus.objects.get(is_default=True)

            # Cada punt de subministrament actiu té la seva boquilla (mínim una)
            supply_points = list(connection.supply_points.filter(is_active=True).order_by('id'))
            # L'adreça de la bateria és la del primer punt que en tingui (l'adreça és opcional)
            sp = next((point for point in supply_points if point.address), supply_points[0] if supply_points else None)

            if sp:
                address = sp.address
                postalCode = PostalCode.objects.get_or_create(code=address.postal_code)[0] if address else None

                cluster = Cluster.objects.create(
                    token=connection.token,
                    connection=connection,
                    status=cluster_status,
                    nb_nozzles = len(supply_points),
                    address_street = address.street if address else None,
                    address_street_number = address.street_number if address else None,
                    address_postal_code = postalCode,
                    address_city = address.city if address else None,
                    property = sp.property if sp.property else None
                )

                nozzle_status = ClusterNozzleStatus.objects.get(is_default=True)
                nozzle_type = ClusterNozzleType.objects.get(is_default=True)
                # Ubicació de bateria configurable; si no existeix, el punt conserva la que tenia
                placement = self._get_cluster_placement()

                for position, point in enumerate(supply_points, start=1):
                    point.cluster_nozzle = ClusterNozzle.objects.create(
                        token=f'{connection.token}/{position}',
                        cluster=cluster,
                        status=nozzle_status,
                        type=nozzle_type,
                        position=position,
                        col=position,
                        row=1
                    )
                    if placement:
                        point.placement = placement
                    point.save()

        return Response({'message': 'Connection converted to cluster'}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['put'], url_path='convert-to-individual')
    def convert_to_individual(self, request, pk=None):
        """Passa una escomesa de bateria a individual. Només si té 0 o 1 posicions ocupades."""
        with transaction.atomic():
            connection = Connection.objects.select_for_update().get(pk=self.get_object().pk)

            if not connection.installation_type or connection.installation_type.token != 'cluster':
                return Response({'error': 'La connexió no és una bateria.'}, status=status.HTTP_400_BAD_REQUEST)

            individual_type = ConnectionInstallationType.objects.filter(token='individual').first()
            if not individual_type:
                return Response({'error': "No existeix el tipus d'instal·lació individual."}, status=status.HTTP_400_BAD_REQUEST)

            occupied = connection.occupied_positions_count()
            if occupied > self.MAX_OCCUPIED_POSITIONS_TO_INDIVIDUAL:
                return Response(
                    {'error': f"No es pot passar a individual: la bateria té {occupied} posicions ocupades (màxim {self.MAX_OCCUPIED_POSITIONS_TO_INDIVIDUAL})."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Els punts queden separats (individuals) i les bateries es desactiven, com en eliminar-les
            clusters = connection.clusters.filter(is_active=True)
            ClusterViewSet._detach_supply_points(
                SupplyPoint.objects.select_for_update().filter(cluster_nozzle__cluster__in=clusters)
            )
            clusters.update(is_active=False)
            connection.installation_type = individual_type
            connection.save()

        return Response({'message': 'Connection converted to individual'}, status=status.HTTP_200_OK)

    @staticmethod
    def _get_cluster_placement():
        """Ubicació que es posa al punt en convertir l'escomesa a bateria (ConfigProject)."""
        config = ConfigProject.objects.filter(token='cluster_supply_point_placement_token').first()
        token = (config.value or '').strip() if config else ''
        if not token:
            return None
        return SupplyPointPlacement.objects.filter(token=token).order_by('id').first()

    @action(detail=True, methods=['put'], url_path='save-file')
    def save_file(self, request, pk=None):
        instance = self.get_object()
        file = request.data.get('file', None)
        connection_type_id = request.data.get('connection_type', None)

        if not file:
            from rest_framework.exceptions import ValidationError
            raise ValidationError("File is required")

        try:
            connection_type = ConnectionDocumentationType.objects.get(id=connection_type_id)
        except ConnectionDocumentationType.DoesNotExist:
            connection_type = None

        service = settings.DOCUMENT_MANAGER_SERVICES.get("connection")
        document = upload_document(
            file,
            'CONNECTION',
            'CONNECTION',
            instance.id,
            instance.token,
            '',
            service,
            file.name.replace(' ', '_').replace('/', '_'),
            instance.created_at
        )

        ConnectionDocumentationFile.objects.create(
            connection=instance,
            file=document,
            type=connection_type
        )

        serializer = ConnectionSerializer(instance, context=self.get_serializer_context())
        return Response(serializer.data, status=status.HTTP_200_OK)

    def get_permissions(self):
        if self.action == 'permissions':
            return [IsAuthenticated()]
        return super().get_permissions()
