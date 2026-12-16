from django.http import HttpResponse
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from contract.utils.documentation_file_rules import validate_dni_file
from documentmanager.permissions import DniPreviewPermission
from documentmanager.utils.dni_masking_service import MAX_FILE_BYTES, is_dni_masking_enabled, mask_uploaded_file
from documentmanager.utils.dni_preview_service import discard_preview, read_preview, store_preview


class DniPreviewView(APIView):
    """POST: previsualització del fitxer emmascarat (es revisa aquí, sigui quin sigui el nom)."""
    permission_classes = [DniPreviewPermission]
    parser_classes = [MultiPartParser]

    def post(self, request):
        file = request.FILES.get('file')
        if file is None:
            raise ValidationError("File is required")
        validate_dni_file(file)
        if not is_dni_masking_enabled() or file.size > MAX_FILE_BYTES:
            # No es revisa (desactivat o massa gran): no hi ha res a previsualitzar i no es desa cap còpia;
            # el client puja el fitxer directament.
            return Response({
                'token': None,
                'enabled': False,
                'masked': False,
                'unverified': False,
                'name': file.name,
                'content_type': '',
            }, status=status.HTTP_200_OK)
        token, meta = store_preview(request.user, mask_uploaded_file(file, source='previsualització'))
        return Response({
            'token': token,
            'enabled': True,
            'masked': meta['masked'],
            'unverified': meta.get('unverified', False),
            'name': meta['name'],
            'content_type': meta['content_type'],
        }, status=status.HTTP_201_CREATED)


class DniPreviewDetailView(APIView):
    """GET: el fitxer de la previsualització. DELETE: la descarta."""
    permission_classes = [DniPreviewPermission]

    def get(self, request, token):
        meta, data = read_preview(request.user, token)
        content_type = meta.get('content_type') or ''
        if not (content_type.startswith('image/') or content_type == 'application/pdf'):
            content_type = 'application/octet-stream'
        response = HttpResponse(data, content_type=content_type)
        response['Content-Disposition'] = 'inline'
        response['X-Content-Type-Options'] = 'nosniff'
        response['Cache-Control'] = 'no-store'
        return response

    def delete(self, request, token):
        discard_preview(request.user, token)
        return Response(status=status.HTTP_204_NO_CONTENT)
