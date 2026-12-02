"""
Avisos de la LecturApp.

- /lecturapp/announcements/: els administradors del Customers els creen i els
  gestionen (permisos del model AppAnnouncement).
- /lecturapp/v2/announcements/: l'app (amb el seu token) rep els que li toquen.
  L'app recorda quins ja ha mostrat i cada avís surt un sol cop.
"""
from django.http import JsonResponse
from django.utils import timezone
from rest_framework import exceptions, permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from auth.permissions import PermissionManager

from .decorators import lecturapp_auth_required
from .models import AppAnnouncement
from .utils.announcement_service import announcement_app_data, announcements_for_app, parse_version


class AppAnnouncementPermission(permissions.BasePermission):
    METHOD_PERMISSIONS = {
        'GET': 'view', 'POST': 'add', 'PUT': 'change', 'PATCH': 'change', 'DELETE': 'delete',
    }

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if getattr(view, 'action', None) == 'permissions':
            return True
        required = self.METHOD_PERMISSIONS.get(request.method)
        if not required:
            raise exceptions.MethodNotAllowed(request.method)
        return request.user.has_perm(f'lecturapp.{required}_appannouncement')


class AppAnnouncementSerializer(serializers.ModelSerializer):
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = AppAnnouncement
        fields = [
            'id', 'title', 'message', 'kind', 'link_url', 'below_version', 'starts_at', 'expires_at',
            'is_active', 'created_at', 'updated_at', 'created_by_name',
        ]
        read_only_fields = ['created_at', 'updated_at', 'created_by_name']

    def get_created_by_name(self, obj):
        user = obj.created_by
        return (user.get_full_name() or user.username) if user else None

    def validate_below_version(self, value):
        value = (value or '').strip()
        if value and parse_version(value) is None:
            raise serializers.ValidationError('Version must look like 1.2.3.')
        return value

    def validate(self, attrs):
        if self.instance is None and attrs.get('starts_at') is None:
            # El mateix valor per defecte del model, per validar i desar la mateixa data
            attrs['starts_at'] = timezone.now()
        starts_at = attrs.get('starts_at', getattr(self.instance, 'starts_at', None))
        expires_at = attrs.get('expires_at', getattr(self.instance, 'expires_at', None))
        if starts_at and expires_at and expires_at <= starts_at:
            raise serializers.ValidationError({'expires_at': 'Must be after the start date.'})
        return attrs


class AppAnnouncementViewSet(viewsets.ModelViewSet):
    """Gestió dels avisos de la LecturApp des del Customers."""
    serializer_class = AppAnnouncementSerializer
    permission_classes = [IsAuthenticated, AppAnnouncementPermission]

    def get_queryset(self):
        queryset = AppAnnouncement.objects.select_related('created_by').order_by('-starts_at', '-id')
        if self.request.query_params.get('active') in ('1', 'true'):
            queryset = queryset.filter(is_active=True)
        return queryset

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @action(detail=False, methods=['get'], url_path='permissions')
    def permissions(self, request):
        return Response(PermissionManager.get_model_permissions(request.user, 'appannouncement', 'lecturapp'))


@lecturapp_auth_required
def app_announcements(request):
    """Avisos vigents per a aquesta app (segons la versió que envia a X-App-Version)."""
    if request.method != 'GET':
        return JsonResponse({'success': False, 'message': 'Method not allowed'}, status=405)
    app_version = request.headers.get('X-App-Version', '')
    data = [announcement_app_data(a) for a in announcements_for_app(app_version)]
    return JsonResponse({'success': True, 'data': data})
