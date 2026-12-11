from rest_framework import permissions
from rest_framework import exceptions

from auth.permissions import DjangoModelViewPermissions


class IncidentModelPermission(DjangoModelViewPermissions):
    """Incidències: veure demana `view_incident` o una fitxa que les llista (contracte, persona,
    factura, fiança, ordre, comunicació); escriure, el permís del model."""

    read_fallback_perms = (
        'contract.view_contract', 'coredata.view_person', 'billing.view_invoice',
        'billing.view_commitmentdeposit', 'order.view_order', 'communication.view_communication',
    )
    # Accions POST que modifiquen una incidència existent: demanen el permís de canvi, no el d'alta
    change_actions = ('resolve', 'rate', 'interaction')

    def has_permission(self, request, view):
        if getattr(view, 'action', None) in self.change_actions:
            user = request.user
            return bool(user and user.is_authenticated and user.has_perm('notification.change_incident'))
        return super().has_permission(request, view)


class IncidentPermission(permissions.BasePermission):
    
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            raise exceptions.MethodNotAllowed(request.method)
        
        method_permissions = {
            'GET': 'view_incident',
            'POST': 'add_incident',
            'PUT': 'change_incident',
            'PATCH': 'change_incident',
            'DELETE': 'delete_incident',
        }
        
        required_permission = method_permissions.get(request.method)
        if not required_permission:
            raise exceptions.MethodNotAllowed(request.method)
        
        return request.user.has_perm(f'notification.{required_permission}')

class NotificationPermission(permissions.BasePermission):
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            raise exceptions.MethodNotAllowed(request.method)
        
        method_permissions = {
            'GET': 'view_notification',
            'POST': 'add_notification',
            'PUT': 'change_notification',
            'PATCH': 'change_notification',
            'DELETE': 'delete_notification',
        }
        
        required_permission = method_permissions.get(request.method)
        if not required_permission:
            raise exceptions.MethodNotAllowed(request.method)
        
        return request.user.has_perm(f'notification.{required_permission}')