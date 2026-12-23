from django_filters import rest_framework as filters
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import serializers, viewsets
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.permissions import IsAuthenticated

from coredata.models import LoginEvent
from coredata.views.login_access_view import IsCanonicalSuperuser


class LoginEventSerializer(serializers.ModelSerializer):
    # Identificador curt del dispositiu, el mateix que mostra el llistat d'accessos
    device = serializers.SerializerMethodField()

    class Meta:
        model = LoginEvent
        fields = [
            "id", "created_at", "user", "username", "event", "outcome", "channel", "ip",
            "user_agent", "device", "login_access",
        ]
        read_only_fields = fields

    def get_device(self, obj):
        return obj.device_hash[:12] if obj.device_hash else None


class LoginEventFilter(filters.FilterSet):
    date_from = filters.DateFilter(field_name="created_at", lookup_expr="date__gte")
    date_to = filters.DateFilter(field_name="created_at", lookup_expr="date__lte")

    class Meta:
        model = LoginEvent
        fields = ["user", "event", "outcome", "channel", "ip", "login_access"]


class LoginEventViewSet(viewsets.ReadOnlyModelViewSet):
    """Registre de logins, intents, logouts i finals de sessió. Només lectura i només superusuaris."""
    queryset = LoginEvent.objects.all()
    serializer_class = LoginEventSerializer
    permission_classes = [IsAuthenticated, IsCanonicalSuperuser]
    filter_backends = [DjangoFilterBackend, OrderingFilter, SearchFilter]
    filterset_class = LoginEventFilter
    search_fields = ["username", "ip", "user_agent"]
    ordering_fields = ["created_at", "username", "outcome"]
    ordering = ["-created_at", "-id"]
