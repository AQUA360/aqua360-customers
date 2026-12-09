"""Suport per als tests de documents traduïts (sense base de dades)."""
import datetime
import subprocess
from pathlib import Path

from django.conf import settings
from django.utils.translation import trans_real


def compile_locale_catalogs():
    """
    Compila els .po de backend/locale a .mo (que no són al repositori), perquè
    els tests no depenguin d'haver executat `compilemessages` abans, i buida la
    memòria cau de catàlegs de Django per recollir-los.
    """
    for lang, _ in settings.LANGUAGES:
        po_file = Path(settings.BASE_DIR) / "locale" / lang / "LC_MESSAGES" / "django.po"
        subprocess.run(
            ["msgfmt", "-o", str(po_file.with_suffix(".mo")), str(po_file)],
            check=True,
            capture_output=True,
        )
    trans_real._translations = {}
    trans_real._default = None


class LenientDict(dict):
    """Diccionari que dóna cadena buida per a les claus que no hi són (com un context mínim de plantilla)."""

    def __missing__(self, key):
        return ""


def minimal_document_context(**extra):
    """Context mínim, sense dades reals, per renderitzar les plantilles de document."""
    company = LenientDict(
        name="Empresa Prova",
        phone="900000000",
        phone2="900000001",
        alias="Prova",
        vat="X0000000X",
        address=LenientDict(city=LenientDict(name="Ciutat"), province=LenientDict(name="Provincia")),
    )
    today = datetime.datetime(2026, 3, 9)
    context = {
        "company": company,
        "holder": LenientDict(full_name="Titular Prova", token="X0000000X"),
        "person": LenientDict(full_name="Persona Prova", token="X0000000X"),
        "request": LenientDict(token="REQ-1", created_at=today, contract=LenientDict(token="CT-1")),
        "contract": LenientDict(token="CT-1", use_type=LenientDict(name="Domèstic")),
        "use_type": LenientDict(name="Industrial"),
        "invoice": LenientDict(
            created_at=today,
            due_date=today,
            payment_type_token_final="BANK_TRANSFER",
        ),
        "is_invoice": True,
        "no_sepa": True,
        "today": today,
        "now_date": today,
        "city": "Ciutat",
        "tax_data": LenientDict(tax_base=1),
    }
    context.update(extra)
    return context
