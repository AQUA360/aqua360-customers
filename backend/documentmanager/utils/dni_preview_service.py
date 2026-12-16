"""
Previsualització del document d'identitat emmascarat abans de pujar-lo.

El fitxer, ja emmascarat pel gestor de pujades, es desa en una carpeta temporal privada del
servidor i el client rep un token. Si l'usuari el valida, la pujada definitiva envia només el
token (no el fitxer): el servidor desa el fitxer emmascarat sense tornar a passar per l'OCR i
l'esborra de la carpeta temporal. Si l'usuari el descarta, s'esborra. Els que ningú no reclama
s'esborren en passar `PREVIEW_TTL_SECONDS` (en cada nova previsualització).
"""
import io
import json
import os
import re
import tempfile
import time
import uuid

from django.core.files.uploadedfile import InMemoryUploadedFile
from rest_framework.exceptions import NotFound, ValidationError

PREVIEW_TTL_SECONDS = 60 * 60
_TOKEN_RE = re.compile(r'^[0-9a-f]{32}$')


def _preview_dir():
    path = os.path.join(tempfile.gettempdir(), 'aqua360-dni-preview')
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def _new_paths(token):
    """Camins d'una previsualització nova (el token el genera el servidor, no ve del client)."""
    directory = _preview_dir()
    return os.path.join(directory, token + '.bin'), os.path.join(directory, token + '.json')


def _paths(token):
    """
    Camins d'una previsualització existent. El token ve del client: no es fa servir mai per
    construir un camí, sinó que es busca entre els fitxers de la carpeta privada i es retorna
    el nom que hi consta (així el camí no depèn del valor rebut).
    """
    if not isinstance(token, str) or not _TOKEN_RE.match(token):
        raise NotFound("La previsualització no existeix o ha caducat.")
    directory = _preview_dir()
    found = {}
    for entry in os.listdir(directory):
        if entry == token + '.bin':
            found['bin'] = os.path.join(directory, entry)
        elif entry == token + '.json':
            found['json'] = os.path.join(directory, entry)
    if len(found) != 2:
        raise NotFound("La previsualització no existeix o ha caducat.")
    return found['bin'], found['json']


def cleanup_expired_previews(now=None):
    """Esborra les previsualitzacions més antigues que `PREVIEW_TTL_SECONDS`."""
    now = now or time.time()
    directory = _preview_dir()
    for entry in os.listdir(directory):
        path = os.path.join(directory, entry)
        try:
            if now - os.path.getmtime(path) > PREVIEW_TTL_SECONDS:
                os.remove(path)
        except OSError:
            pass


def store_preview(user, file):
    """Desa el fitxer (ja emmascarat) i retorna el token de la previsualització."""
    cleanup_expired_previews()
    file.seek(0)
    data = file.read()
    file.seek(0)
    token = uuid.uuid4().hex
    data_path, meta_path = _new_paths(token)
    meta = {
        'user_id': user.pk,
        'name': os.path.basename(getattr(file, 'name', '') or 'document'),
        'content_type': getattr(file, 'content_type', '') or '',
        'masked': bool(getattr(file, '_dni_masked', False)),
        'unverified': bool(getattr(file, '_dni_unverified', False)),
    }
    with open(data_path, 'wb') as handle:
        handle.write(data)
    with open(meta_path, 'w') as handle:
        json.dump(meta, handle)
    return token, meta


def read_preview(user, token):
    """(meta, bytes) de la previsualització d'aquest usuari; NotFound si no existeix o no és seva."""
    data_path, meta_path = _paths(token)
    try:
        with open(meta_path) as handle:
            meta = json.load(handle)
        with open(data_path, 'rb') as handle:
            data = handle.read()
    except (OSError, ValueError):
        raise NotFound("La previsualització no existeix o ha caducat.")
    if meta.get('user_id') != user.pk:
        raise NotFound("La previsualització no existeix o ha caducat.")
    return meta, data


def discard_preview(user, token):
    """Esborra la previsualització (si és de l'usuari). No falla si ja no hi és."""
    try:
        read_preview(user, token)
    except NotFound:
        return
    try:
        paths = _paths(token)
    except NotFound:
        return  # esborrada alhora per una altra petició
    for path in paths:
        try:
            os.remove(path)
        except OSError:
            pass


def preview_as_upload(user, token):
    """
    La previsualització com un fitxer pujat, ja marcat com a revisat (`_dni_checked`) perquè
    `upload_document` no el torni a passar per l'OCR.
    """
    meta, data = read_preview(user, token)
    if not data:
        raise ValidationError("La previsualització és buida.")
    uploaded = InMemoryUploadedFile(
        file=io.BytesIO(data), field_name='file', name=meta['name'],
        content_type=meta.get('content_type') or 'application/octet-stream', size=len(data), charset=None,
    )
    uploaded._dni_checked = True
    return uploaded
