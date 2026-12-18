from rest_framework import permissions

from auth.permissions import DjangoModelViewPermissions


class DocumentPermission(DjangoModelViewPermissions):
    """Permisos de `DocumentViewSet` (només lectura per l'API, més les accions de descàrrega
    i d'esborrat). Descarregar és llegir encara que es faci amb POST (llista d'ids), i
    esborrar demana `delete_document`; les altres accions segueixen DjangoModelViewPermissions."""

    read_only_actions = ('view_document', 'download_documents', 'download_single_pdf_document')

    def has_permission(self, request, view):
        if getattr(view, 'action', None) == 'delete_documents':
            user = request.user
            return bool(user and user.is_authenticated and user.has_perm('documentmanager.delete_document'))
        return super().has_permission(request, view)


class DniPreviewPermission(permissions.BasePermission):
    """
    Previsualització del document d'identitat emmascarat: serveix per desar-lo després a un contracte
    o a una sol·licitud (`save-file`), així que demana poder-ne modificar un dels dos. La
    previsualització és sempre de l'usuari que l'ha creada (es comprova a `dni_preview_service`).
    """

    required_perms = ('contract.change_contract', 'contract.change_contractrequest')

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if request.method == 'OPTIONS':
            return True
        return any(user.has_perm(perm) for perm in self.required_perms)
