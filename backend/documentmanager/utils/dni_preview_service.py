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
from rest_framework.exceptions import APIException, NotFound, ValidationError

PREVIEW_TTL_SECONDS = 60 * 60
MAX_PREVIEWS_PER_USER = 5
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


def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _user_previews(user):
    """[(mtime, data_path, meta_path)] de les previsualitzacions de l'usuari, de més antiga a més nova."""
    directory = _preview_dir()
    found = []
    for entry in os.listdir(directory):
        if not entry.endswith('.json'):
            continue
        meta_path = os.path.join(directory, entry)
        try:
            with open(meta_path) as handle:
                owner = json.load(handle).get('user_id')
            if owner == user.pk:
                found.append((os.path.getmtime(meta_path), meta_path[:-len('.json')] + '.bin', meta_path))
        except (OSError, ValueError):
            continue
    return sorted(found)


def sniff_content_type(data):
    """Tipus real del fitxer segons la capçalera (no el que declara el client); octet-stream si no es reconeix."""
    head = data[:16]
    if head.startswith(b'%PDF-'):
        return 'application/pdf'
    if head.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if head.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'image/webp'
    if head.startswith(b'BM'):
        return 'image/bmp'
    return 'application/octet-stream'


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
        'content_type': sniff_content_type(data),
        'masked': bool(getattr(file, '_dni_masked', False)),
        'unverified': bool(getattr(file, '_dni_unverified', False)),
    }
    try:
        with open(data_path, 'wb') as handle:
            handle.write(data)
        with open(meta_path, 'w') as handle:
            json.dump(meta, handle)
    except Exception:
        # Escriptura a mitges: es netegen els fitxers parcials i les previsualitzacions vàlides no es toquen.
        _remove_quietly(data_path)
        _remove_quietly(meta_path)
        raise
    # La quota s'aplica després d'escriure la nova: s'esborren les més antigues de l'usuari que sobrin.
    previews = _user_previews(user)
    for _, old_data_path, old_meta_path in previews[:max(0, len(previews) - MAX_PREVIEWS_PER_USER)]:
        _remove_quietly(old_data_path)
        _remove_quietly(old_meta_path)
    return token, meta


def read_preview(user, token):
    """(meta, bytes) de la previsualització d'aquest usuari; NotFound si no existeix, ha caducat o no és seva."""
    data_path, meta_path = _paths(token)
    try:
        # La caducitat es compleix en llegir, no només en la neteja de la propera previsualització.
        if time.time() - os.path.getmtime(meta_path) > PREVIEW_TTL_SECONDS:
            _remove_quietly(data_path)
            _remove_quietly(meta_path)
            raise NotFound("La previsualització no existeix o ha caducat.")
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
    """
    Esborra la previsualització (si és de l'usuari). No falla si ja no hi és, però sí si no es pot
    esborrar: no es pot donar per esborrada una còpia d'un document d'identitat que continua al disc.
    """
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
        except FileNotFoundError:
            pass
        except OSError:
            raise APIException("No s'ha pogut esborrar la previsualització.")


class PreviewClaim:
    """
    Previsualització reclamada per una confirmació: cap altra petició no la pot fer servir. Si el
    desament acaba bé, `finish()` l'esborra; si falla, `release()` la deixa tal com estava.
    """

    def __init__(self, file, data_path, meta_path, claimed_meta_path):
        self.file = file
        self._data_path = data_path
        self._meta_path = meta_path
        self._claimed_meta_path = claimed_meta_path
        self._closed = False

    def finish(self):
        if not self._closed:
            self._closed = True
            _remove_quietly(self._data_path)
            _remove_quietly(self._claimed_meta_path)

    def release(self):
        if not self._closed:
            self._closed = True
            try:
                os.rename(self._claimed_meta_path, self._meta_path)
            except OSError:
                pass


def claim_preview(user, token):
    """
    Reclama la previsualització per desar-la: l'operació és atòmica (un canvi de nom), així que de dues
    confirmacions alhora només una la pot reclamar; l'altra rep NotFound. Retorna un `PreviewClaim`.
    """
    meta, data = read_preview(user, token)
    if not data:
        raise ValidationError("La previsualització és buida.")
    data_path, meta_path = _paths(token)
    claimed_meta_path = meta_path + '.claimed'
    try:
        os.rename(meta_path, claimed_meta_path)
    except OSError:
        raise NotFound("La previsualització no existeix o ha caducat.")
    uploaded = InMemoryUploadedFile(
        file=io.BytesIO(data), field_name='file', name=meta['name'],
        content_type=meta.get('content_type') or 'application/octet-stream', size=len(data), charset=None,
    )
    uploaded._dni_checked = True
    return PreviewClaim(uploaded, data_path, meta_path, claimed_meta_path)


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
