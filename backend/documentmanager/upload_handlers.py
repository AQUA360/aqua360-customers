"""
Gestors de pujades de Django que passen cada fitxer rebut pel servei d'emmascarament de DNI
(`documentmanager.utils.dni_masking_service`). Substitueixen els dos gestors per defecte
(memòria i fitxer temporal) i es registren a `FILE_UPLOAD_HANDLERS`.

Si l'emmascarament no és activat (ConfigProject `DNI_MASKING_ENABLED`) o el fitxer no és una
imatge ni un PDF, el fitxer es retorna tal com ha arribat.
"""
from django.core.files.uploadedfile import InMemoryUploadedFile
from django.core.files.uploadhandler import MemoryFileUploadHandler, TemporaryFileUploadHandler

from documentmanager.utils.dni_masking_service import mask_dni_in_upload


class _DniMaskingMixin:
    def file_complete(self, file_size):
        uploaded = super().file_complete(file_size)
        if uploaded is None:
            return None
        print('[DNI] gestor de pujades: file_complete (camp=%s)' % uploaded.field_name, flush=True)
        masked = mask_dni_in_upload(uploaded, source='gestor de pujades')
        if masked is uploaded:
            return uploaded  # amb `_dni_unverified` si la revisió ha fallat o no ha acabat
        content = masked.getvalue()
        result = InMemoryUploadedFile(
            file=masked,
            field_name=uploaded.field_name,
            name=uploaded.name,
            content_type=uploaded.content_type,
            size=len(content),
            charset=uploaded.charset,
            content_type_extra=uploaded.content_type_extra,
        )
        result._dni_checked = True
        result._dni_masked = True
        result._dni_unverified = getattr(masked, '_dni_unverified', False)
        uploaded.close()
        return result


class DniMaskingMemoryUploadHandler(_DniMaskingMixin, MemoryFileUploadHandler):
    pass


class DniMaskingTemporaryUploadHandler(_DniMaskingMixin, TemporaryFileUploadHandler):
    pass
