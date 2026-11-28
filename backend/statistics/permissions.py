from rest_framework import permissions
from rest_framework import exceptions
from billing.permissions import BillingPermission, PaymentPermission
from order.permissions import OrderPermission

class StatisticsPermission(permissions.BasePermission):
    
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            raise exceptions.MethodNotAllowed(request.method)
        
        order_permission = OrderPermission().has_permission(request, view)
        payment_permission = PaymentPermission().has_permission(request, view)
        billing_permission = BillingPermission().has_permission(request, view)
        
        return order_permission or payment_permission or billing_permission

class ReportViewPermission(permissions.BasePermission):
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            raise exceptions.MethodNotAllowed(request.method)
        
        order_view_permission = request.user.has_perm('order.view_order')
        payment_view_permission = request.user.has_perm('billing.view_payment')
        billing_view_permission = request.user.has_perm('billing.view_billing')
        
        return order_view_permission or payment_view_permission or billing_view_permission

class CustomReportPermission(permissions.BasePermission):
    """Informes personalitzats (explorer.Query).

    - Consultar i executar informes desats: `explorer.view_query`.
    - Crear, editar, esborrar, executar SQL lliure i veure l'esquema: `explorer.change_query`.
    """

    VIEW_ACTIONS = ('list', 'retrieve', 'run', 'export', 'status')

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if getattr(view, 'action', None) in self.VIEW_ACTIONS:
            return request.user.has_perm('explorer.view_query') or request.user.has_perm('explorer.change_query')
        return request.user.has_perm('explorer.change_query')


# --- Vistes d'estadístiques sense permís propi (tiquet 2704) -------------------------------

def _requires_any(name, *required):
    class _RequiresAny(permissions.BasePermission):
        required_permissions = required

        def has_permission(self, request, view):
            user = request.user
            return bool(
                user and user.is_authenticated
                and any(user.has_perm(permission) for permission in self.required_permissions)
            )

    _RequiresAny.__name__ = _RequiresAny.__qualname__ = name
    return _RequiresAny


# Qui veu els informes (comptadors i resums de consum i facturació, cua d'informes, estat de
# les tasques): els mateixos permisos de lectura que ReportViewPermission, més els dels
# contractes i factures, que són les dades que resumeixen.
StatisticsReadPermission = _requires_any(
    'StatisticsReadPermission',
    'order.view_order', 'billing.view_payment', 'billing.view_billing', 'billing.view_invoice',
    'contract.view_contract', 'statistics.view_contractconsumption', 'statistics.view_billingconsumption',
)
# Aturar, saltar o reiniciar un informe de la cua i crear o canviar la definició dels informes
ReportQueueChangePermission = _requires_any(
    'ReportQueueChangePermission',
    'order.change_order', 'billing.change_payment', 'billing.change_billing',
)
AvailableReportAdminPermission = _requires_any(
    'AvailableReportAdminPermission', 'statistics.change_availablereport',
)
# Processos que recalculen tots els consums: cal poder modificar-los
DailyConsumptionUpdatePermission = _requires_any(
    'DailyConsumptionUpdatePermission', 'statistics.change_contractconsumption',
)
BillingConsumptionBackfillPermission = _requires_any(
    'BillingConsumptionBackfillPermission', 'statistics.change_billingconsumption',
)
