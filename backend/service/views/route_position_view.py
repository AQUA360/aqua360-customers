from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated, DjangoModelPermissions
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.filters import OrderingFilter

from django.db import transaction
from django.db.models import F, Max
from rest_framework.response import Response

from lecturapp.mixins import LecturappAuthMixin
from auth.permissions import PermissionManager
from service.models import Cluster, Route, RoutePosition
from service.serializers.route_serializer import RoutePositionAppSerializer, RoutePositionSerializer, RoutePositionListSerializer, position_address
from service.filters.route_position_filter import RoutePositionFilter
from django_filters.rest_framework import DjangoFilterBackend
from service.permissions import RoutePermission
from service.utils.property_route_service import sync_property_tokens_with_route_position
from service.utils.route_positions_service import regenerate_route_position_token, refresh_shifted_positions
from service.utils.route_bulk_service import RouteBulkError, assign_supply_points, resolve_supply_points


class RoutePositionViewSet(viewsets.ModelViewSet):
    """
    API endpoint that allows Meter to be viewed or edited.
    """
    queryset = RoutePosition.objects.select_related(
        'route__route_zone', 'address_street', 'address_street_number__number_type', 'address_city',
    ).order_by('position', 'token')
    serializer_class = RoutePositionSerializer
    permission_classes = [IsAuthenticated, RoutePermission]
    filterset_class = RoutePositionFilter
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    search_fields = ['token', 'name']
    ordering_fields = ['token', 'name', 'reader_observation', 'position', 'address_street__name']

    def get_serializer_class(self):
        if self.action == 'list':
            return RoutePositionListSerializer
        return RoutePositionSerializer

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())

        # Calculem posicions lliures i última posició
        # Idealment ho fem sobre tota la ruta si tenim el filtre de ruta, 
        # ja que el 'search' podria ocultar posicions ocupades.
        route_id = request.query_params.get('route')
        if route_id:
            positions_qs = RoutePosition.objects.filter(route_id=route_id)
        else:
            positions_qs = queryset

        positions_stats = positions_qs.aggregate(max_pos=Max('position'))
        max_pos = positions_stats['max_pos'] or 1
        
        occupied_positions = set(positions_qs.values_list('position', flat=True))
        available_positions = [i for i in range(1, max_pos + 1) if i not in occupied_positions]

        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            response = self.get_paginated_response(serializer.data)
            response.data['available_positions'] = available_positions
            response.data['last_position'] = max_pos
            return response

        serializer = self.get_serializer(queryset, many=True)
        return Response({
            'results': serializer.data,
            'available_positions': available_positions,
            'last_position': max_pos
        })

    @action(detail=False, methods=['get'], url_path='map')
    def map(self, request):
        """
        Totes les posicions d'una ruta amb coordenades, en ordre de ruta, per
        dibuixar-les en un mapa (sense paginar).

        Query params: ?route=<id>
        Opcionals, per al mapa petit de l'edició d'una posició:
        ?around=<número de posició>&count=<n, 5 per defecte>&exclude=<id>
        → només les n posicions amb coordenades més properes abans (position
        < around) i les n després (position >= around), sense la `exclude`.
        A més, `beyond_before` i `beyond_after`: les coordenades de la següent
        posició fora de la finestra per cada costat, o null si per aquell costat
        ja es veu l'extrem de la ruta.
        """
        try:
            route_id = int(request.query_params.get('route'))
        except (TypeError, ValueError):
            return Response({'detail': 'route és obligatori i ha de ser un enter.'},
                            status=status.HTTP_400_BAD_REQUEST)

        positions = (
            RoutePosition.objects.filter(route_id=route_id)
            .select_related('address_street', 'address_street_number__number_type', 'address_city')
            .order_by(F('position').asc(nulls_last=True), 'id')
        )
        around = request.query_params.get('around')
        if around not in (None, ''):
            try:
                around = int(around)
                count = min(max(int(request.query_params.get('count') or 5), 1), 50)
                exclude = request.query_params.get('exclude')
                exclude = int(exclude) if exclude not in (None, '') else None
            except (TypeError, ValueError):
                return Response({'detail': 'around, count i exclude han de ser enters.'},
                                status=status.HTTP_400_BAD_REQUEST)
            with_coordinates = (
                positions.exclude(latitude__isnull=True).exclude(longitude__isnull=True)
                .exclude(latitude=0).exclude(longitude=0).filter(position__isnull=False)
            )
            if exclude is not None:
                with_coordinates = with_coordinates.exclude(id=exclude)
            # Un de més per cada costat: si hi és, la ruta continua més enllà
            before = list(with_coordinates.filter(position__lt=around).order_by('-position', '-id')[:count + 1])
            after = list(with_coordinates.filter(position__gte=around).order_by('position', 'id')[:count + 1])
            beyond = {
                'beyond_before': before.pop() if len(before) > count else None,
                'beyond_after': after.pop() if len(after) > count else None,
            }
            positions = list(reversed(before)) + after
        else:
            beyond = {}

        points, without_coordinates = [], 0
        for rp in positions:
            # 0,0 és un valor per defecte, no una coordenada
            if rp.latitude in (None, 0) or rp.longitude in (None, 0):
                without_coordinates += 1
                continue
            points.append({
                'id': rp.id,
                'token': rp.token,
                'position': rp.position,
                'latitude': rp.latitude,
                'longitude': rp.longitude,
                'address': position_address(rp),
            })
        extra = {
            key: ({'latitude': rp.latitude, 'longitude': rp.longitude} if rp else None)
            for key, rp in beyond.items()
        }
        return Response({'positions': points, 'without_coordinates': without_coordinates, **extra})

    @action(detail=False, methods=['get'])
    def check_position(self, request):
        """
        Comprova si una posició concreta ja està ocupada dins una ruta,
        sense necessitat de carregar totes les posicions de la ruta.

        Query params: ?route=<id>&position=<int>
        """
        route_id = request.query_params.get('route')
        position = request.query_params.get('position')

        if route_id is None or position is None:
            return Response(
                {'detail': 'route i position són obligatoris.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            route_id = int(route_id)
            position = int(position)
        except (TypeError, ValueError):
            return Response(
                {'detail': 'route i position han de ser enters.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        occupant = (
            RoutePosition.objects.filter(route_id=route_id, position=position)
            .select_related('address_street', 'address_street_number__number_type', 'address_city')
            .order_by('id').first()
        )
        return Response({
            'position': position,
            'occupied': occupant is not None,
            # Qui l'ocupa, per explicar-ho al formulari (en desar, aquesta correrà un número)
            'occupant': {
                'id': occupant.id, 'token': occupant.token, 'address': position_address(occupant),
            } if occupant else None,
        })

    @action(detail=True, methods=['post'])
    def move(self, request, pk=None):
        """
        Mou una posició existent a una nova posició dins la ruta, desplaçant
        atòmicament les posicions intermèdies +1 o -1 segons la direcció.

        Body: { "new_position": <int>, "route_id": <int> }
        """
        route_position = self.get_object()
        new_position = request.data.get('new_position')
        route_id = request.data.get('route_id')

        if new_position is None or route_id is None:
            return Response(
                {'detail': 'new_position i route_id són obligatoris.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            new_position = int(new_position)
            route_id = int(route_id)
        except (TypeError, ValueError):
            return Response(
                {'detail': 'new_position i route_id han de ser enters.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        old_position = route_position.position

        if new_position == old_position:
            serializer = self.get_serializer(route_position)
            return Response(serializer.data)

        with transaction.atomic():
            if new_position < old_position:
                # Moviment cap amunt: desplacem +1 les posicions en [new, old-1]
                shifted_qs = RoutePosition.objects.filter(
                    route_id=route_id,
                    position__gte=new_position,
                    position__lt=old_position,
                ).exclude(pk=route_position.pk)
                shifted_ids = list(shifted_qs.values_list('pk', flat=True))
                shifted_qs.update(position=F('position') + 1)
            else:
                # Moviment cap avall: desplacem -1 les posicions en [old+1, new]
                shifted_qs = RoutePosition.objects.filter(
                    route_id=route_id,
                    position__gt=old_position,
                    position__lte=new_position,
                ).exclude(pk=route_position.pk)
                shifted_ids = list(shifted_qs.values_list('pk', flat=True))
                shifted_qs.update(position=F('position') - 1)

            route_position.position = new_position
            route_position.save()

        route_position.refresh_from_db()
        regenerate_route_position_token(route_position)
        sync_property_tokens_with_route_position(route_position)
        # Les veïnes s'han desplaçat amb un update() en bloc: Ident. en bloc i
        # ganxo només si és personalitzat.
        refresh_shifted_positions(route_id, shifted_ids)

        serializer = self.get_serializer(route_position)
        return Response(serializer.data)

    @action(detail=False, methods=['post'], url_path='assign-supply-points')
    def assign_supply_points(self, request):
        """
        Assigna punts de subministrament a una posició de ruta, indicats un a
        un, per finca o per bateria (tots els punts de la bateria a la mateixa
        posició).

        Body: {
            "supply_point_ids": [..], "property_ids": [..], "cluster_ids": [..],
            "position_id": <int|null>,   # posició existent
            "route_id": <int|null>,      # o una posició nova en aquesta ruta,
            "position": <int|null>,      # al número indicat o al final
            "name": <str|null>
        }
        """
        supplypoint_permissions = PermissionManager.get_model_permissions(request.user, 'supplypoint', 'service')
        if not supplypoint_permissions['can_change']:
            return Response({'detail': 'Insufficient permissions to update supply points'},
                            status=status.HTTP_403_FORBIDDEN)

        data = request.data
        route = None
        if data.get('route_id'):
            route = Route.objects.filter(id=data.get('route_id'), is_active=True).first()
            if not route:
                return Response({'detail': 'La ruta no existeix.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            position = int(data['position']) if data.get('position') not in (None, '') else None
            position_id = int(data['position_id']) if data.get('position_id') not in (None, '') else None
        except (TypeError, ValueError):
            return Response({'detail': 'La posició ha de ser un enter.'}, status=status.HTTP_400_BAD_REQUEST)
        if route is None and position_id is None:
            return Response({'detail': 'Cal indicar una ruta o una posició.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            supply_points = resolve_supply_points(
                data.get('supply_point_ids'), data.get('property_ids'), data.get('cluster_ids'))
            address_source = None
            cluster_ids = data.get('cluster_ids') or []
            if cluster_ids and not data.get('supply_point_ids') and not data.get('property_ids'):
                address_source = Cluster.objects.filter(id__in=cluster_ids, address_street__isnull=False).first()
            route_position, moved = assign_supply_points(
                supply_points, route=route, position_id=position_id, position=position,
                name=data.get('name') or None, address_source=address_source,
            )
        except RouteBulkError as e:
            return Response({'detail': e.message}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'route_position': RoutePositionSerializer(route_position).data if route_position else None,
            'supply_points': len(supply_points),
            'moved': moved,
        })


class RoutePositionAppViewSet(LecturappAuthMixin, viewsets.ModelViewSet):
    """
    API endpoint that allows Meter to be viewed or edited.
    """
    queryset = RoutePosition.objects.all().order_by('position', 'token')
    serializer_class = RoutePositionAppSerializer
    permission_classes = [AllowAny] 
    filterset_class = RoutePositionFilter
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    search_fields = ['token', 'name']
    ordering_fields = ['token', 'name']

