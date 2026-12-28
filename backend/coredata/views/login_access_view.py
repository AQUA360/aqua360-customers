from django_filters import rest_framework as filters
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response

from auth.roles import is_canonical_superuser
from django.db.models import Exists, OuterRef

from coredata.models import LoginAccess
from coredata.utils import login_access_service


class IsCanonicalSuperuser(BasePermission):
    """Només els superusuaris (comptes `customers*` i EXTRA_SUPERUSER_USERNAMES) gestionen els accessos."""

    def has_permission(self, request, view):
        return is_canonical_superuser(request.user)


class LoginAccessSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username", read_only=True)
    decided_by_username = serializers.CharField(source="decided_by.username", read_only=True, default=None)
    # Identificador curt del dispositiu per agrupar les parelles a la pantalla (no és el secret)
    device = serializers.SerializerMethodField()
    # Usuari controlat pels rangs: les seves files no es poden aprovar ni bloquejar
    range_controlled = serializers.SerializerMethodField()

    class Meta:
        model = LoginAccess
        fields = [
            "id", "user", "username", "kind", "device", "ip", "status", "user_agent",
            "first_seen", "last_seen", "decided_by_username", "decided_at", "range_controlled",
        ]
        read_only_fields = fields

    def get_device(self, obj):
        return obj.device_hash[:12] if obj.device_hash else None

    def get_range_controlled(self, obj):
        has_ranges = getattr(obj, "user_has_ranges", None)
        if has_ranges is None:
            return login_access_service.range_controlled(obj.user)
        return bool(has_ranges) or login_access_service.requires_network(obj.user)


class LoginAccessFilter(filters.FilterSet):
    class Meta:
        model = LoginAccess
        fields = ["user", "kind", "status"]


class LoginAccessViewSet(viewsets.ReadOnlyModelViewSet):
    """Dispositius i adreces amb què entren els usuaris: llistat i decisions (aprovar o bloquejar).

    Només lectura, a part de les dues accions. Les files `network` (rangs dels usuaris restringits)
    es mostren però no es poden canviar: només amb l'ordre `login_access` o a la base de dades."""
    queryset = LoginAccess.objects.select_related("user", "decided_by").annotate(
        user_has_ranges=Exists(LoginAccess.objects.filter(
            user=OuterRef("user"), kind=LoginAccess.KIND_NETWORK, status=LoginAccess.STATUS_TRUSTED,
        ))
    )
    serializer_class = LoginAccessSerializer
    permission_classes = [IsAuthenticated, IsCanonicalSuperuser]
    filter_backends = [DjangoFilterBackend, OrderingFilter, SearchFilter]
    filterset_class = LoginAccessFilter
    search_fields = ["user__username", "ip", "user_agent"]
    ordering_fields = ["last_seen", "first_seen", "status", "user__username"]
    ordering = ["-last_seen"]

    def _decide(self, request, new_status):
        row = self.get_object()
        if row.kind == LoginAccess.KIND_NETWORK:
            return Response(
                {"detail": "Network rows can only be changed with the login_access command."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if login_access_service.range_controlled(row.user):
            return Response(
                {"detail": "This user is controlled by network ranges: change them with the login_access command."},
                status=status.HTTP_403_FORBIDDEN,
            )
        row = login_access_service.decide(row, new_status, decided_by=request.user)
        # La fila decidida, sense tornar a aplicar els filtres de la petició (p. ex. ?status=pending)
        return Response(self.get_serializer(row).data)

    @action(detail=False, methods=["get"])
    def mode(self, request):
        """Estat del control per a la pantalla: actiu i, si l'aprovació és activa o en aprenentatge."""
        return Response({
            "control_enabled": login_access_service.is_enabled(),
            "approval_enabled": login_access_service.approval_enabled(),
        })

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        return self._decide(request, LoginAccess.STATUS_TRUSTED)

    @action(detail=True, methods=["post"])
    def block(self, request, pk=None):
        return self._decide(request, LoginAccess.STATUS_BLOCKED)
