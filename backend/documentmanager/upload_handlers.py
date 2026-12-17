"""
Gestors de pujades de Django que passen els fitxers rebuts amb un nom d'identitat («dni», «nif»,
«nie») pel servei d'emmascarament de DNI (`documentmanager.utils.dni_masking_service`).
Substitueixen els dos gestors per defecte (memòria i fitxer temporal) i es registren a
`FILE_UPLOAD_HANDLERS`.

Els altres fitxers es retornen tal com han arribat: el gestor s'executa abans que la vista llegeixi
el formulari i no en sap el tipus, així que les vistes que el saben (contractes i sol·licituds) i la
previsualització revisen el fitxer pel seu compte amb `mask_uploaded_file`. Tampoc es toca si
l'emmascarament no és activat (ConfigProject `DNI_MASKING_ENABLED`) o si no és una imatge ni un PDF.
"""
from django.core.files.uploadhandler import MemoryFileUploadHandler, TemporaryFileUploadHandler

from documentmanager.utils.dni_masking_service import mask_uploaded_file, mentions_identity_document


class _DniMaskingMixin:
    def file_complete(self, file_size):
        uploaded = super().file_complete(file_size)
        if uploaded is None:
            return None
        if not mentions_identity_document(uploaded.name):
            return uploaded
        print('[DNI] gestor de pujades: file_complete (camp=%s)' % uploaded.field_name, flush=True)
        return mask_uploaded_file(uploaded, source='gestor de pujades')


class DniMaskingMemoryUploadHandler(_DniMaskingMixin, MemoryFileUploadHandler):
    pass


class DniMaskingTemporaryUploadHandler(_DniMaskingMixin, TemporaryFileUploadHandler):
    pass
