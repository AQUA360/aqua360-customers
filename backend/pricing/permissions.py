from rest_framework import permissions
from rest_framework import exceptions

from auth.permissions import DjangoModelViewPermissions

# Pantalles d'altres mòduls que llegeixen tarifes i productes (selectors i línies)
PRICING_READ_FALLBACK_PERMS = (
    'contract.view_contract', 'contract.view_contractrequest', 'claimrequest.view_claimrequest',
    'billing.view_invoice', 'billing.view_payment', 'billing.view_billing',
)


class PriceRateModelPermission(DjangoModelViewPermissions):
    """Tarifes: veure demana `view_pricerate` o una pantalla que les fa servir; escriure, el permís del model."""

    read_fallback_perms = PRICING_READ_FALLBACK_PERMS


class ProductModelPermission(DjangoModelViewPermissions):
    """Productes: veure demana `view_product` o una pantalla que els fa servir; escriure, el permís del model."""

    read_fallback_perms = PRICING_READ_FALLBACK_PERMS


class PriceRatePermission(permissions.BasePermission):
    
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            raise exceptions.MethodNotAllowed(request.method)
        
        method_permissions = {
            'GET': 'view_pricerate',
            'POST': 'add_pricerate',
            'PUT': 'change_pricerate',
            'PATCH': 'change_pricerate',
            'DELETE': 'delete_pricerate',
        }
        
        required_permission = method_permissions.get(request.method)
        if not required_permission:
            raise exceptions.MethodNotAllowed(request.method)
        
        return request.user.has_perm(f'pricing.{required_permission}')

class ProductPermission(permissions.BasePermission):
    
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            raise exceptions.MethodNotAllowed(request.method)
        
        method_permissions = {
            'GET': 'view_product',
            'POST': 'add_product',
            'PUT': 'change_product',
            'PATCH': 'change_product',
            'DELETE': 'delete_product',
        }
        
        required_permission = method_permissions.get(request.method)
        if not required_permission:
            raise exceptions.MethodNotAllowed(request.method)
        
        return request.user.has_perm(f'pricing.{required_permission}')


class CoverageGapsPermission(permissions.BasePermission):
    """Avisos de cobertura comptable: n'hi ha prou amb veure productes o tarifes (sense `billing.view_billing`)."""

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user and user.is_authenticated
            and (user.has_perm('pricing.view_product') or user.has_perm('pricing.view_pricerate'))
        )
