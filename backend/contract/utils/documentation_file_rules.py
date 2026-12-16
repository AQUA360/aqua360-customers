"""Regles dels fitxers de documentació de sol·licituds i contractes."""
import os

from rest_framework.exceptions import ValidationError

from documentmanager.utils.dni_masking_service import _looks_reviewable, mentions_identity_document

# Formats que el servei d'emmascarament del DNI sap llegir: PDF i imatges.
DNI_ALLOWED_EXTENSIONS = ('pdf', 'jpg', 'jpeg', 'png', 'webp', 'bmp')

DNI_FILE_FORMAT_ERROR = "Els documents d'identitat només es poden pujar en PDF o imatge ({}).".format(
    ', '.join(DNI_ALLOWED_EXTENSIONS)
)


def is_dni_documentation_type(documentation_type):
    """
    Un tipus de documentació és d'identitat (DNI, NIF o NIE) si el seu token o el seu nom
    ho diuen (sense distingir majúscules). Els tipus de cada instal·lació tenen tokens i noms diferents.
    """
    if documentation_type is None:
        return False
    return (mentions_identity_document(getattr(documentation_type, 'token', None))
            or mentions_identity_document(getattr(documentation_type, 'name', None)))


def validate_dni_file(file):
    """
    Llença un ValidationError si el fitxer no és un PDF ni una imatge, tant per l'extensió com
    pel contingut (no n'hi ha prou amb canviar el nom d'un fitxer).
    """
    extension = os.path.splitext(getattr(file, 'name', '') or '')[1].lstrip('.').lower()
    if extension not in DNI_ALLOWED_EXTENSIONS:
        raise ValidationError(DNI_FILE_FORMAT_ERROR)
    file.seek(0)
    head = file.read(16)
    file.seek(0)
    if not _looks_reviewable(head):
        raise ValidationError(DNI_FILE_FORMAT_ERROR)
