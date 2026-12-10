"""Suport per als tests de documents traduïts (sense base de dades)."""
import copy
import datetime
import tempfile
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.utils import translation


@contextmanager
def temporary_templates(files):
    """
    Plantilles de prova temporals ({nom: contingut}) en un directori temporal que
    passa al davant de TEMPLATES["DIRS"]. No depèn de cap plantilla ni dada real.
    """
    from django.test import override_settings

    with tempfile.TemporaryDirectory() as tmp:
        for name, content in files.items():
            (Path(tmp) / name).write_text(content, encoding="utf-8")
        templates = copy.deepcopy(settings.TEMPLATES)
        templates[0]["DIRS"] = [tmp] + list(templates[0].get("DIRS", []))
        with override_settings(TEMPLATES=templates):
            yield tmp


def render_document(template, language, context=None):
    """
    Renderitza una plantilla com ho fan les vistes i els serveis: amb la llista de
    candidates per idioma (build_template_candidates) i amb l'idioma del document
    activat. Si falta la variant, cau a la plantilla base.
    """
    from django.template.loader import render_to_string

    from coredata.utils.template_utils import build_template_candidates

    with translation.override(language):
        return render_to_string(
            build_template_candidates(template, lang=language),
            minimal_document_context() if context is None else context,
        )


def chosen_template_origin(template, language):
    """Nom del fitxer de plantilla que se seleccionaria per a `template` en `language`."""
    from django.template.loader import select_template

    from coredata.utils.template_utils import build_template_candidates

    return Path(select_template(build_template_candidates(template, lang=language)).origin.name).name


def language_marker_templates(*bases):
    """Variants de prova `<base>_<idioma>.html` amb una marca per idioma (sense plantilles d'estoc)."""
    files = {}
    for base in bases:
        stem = base[: -len(".html")]
        for code in ("es", "gl"):
            files[f"{stem}_{code}.html"] = f"<html><body>MARCA-{code.upper()}-{stem}</body></html>"
    return files


def marker(base, code):
    return f"MARCA-{code.upper()}-{base[: -len('.html')]}"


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


def extract_pdf_text(pdf_bytes):
    """Text d'un PDF (espais normalitzats), per comprovar l'idioma d'un document real."""
    import io

    from pypdf import PdfReader

    pages = (page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf_bytes)).pages)
    return " ".join(" ".join(pages).split())


def seed_document_data(language="es", suffix="1", company_name="Empresa Prova"):
    """
    Dades mínimes (fictícies) per generar els documents d'un contracte: empresa amb
    textos legals traduïts, contracte, sol·licitud, sol·licitud de baixa i factura
    sense lectures. Torna un diccionari amb els objectes.
    """
    from billing.models import CommitmentDepositStatus, Invoice
    from contract.models import Contract, ContractRequest, ContractTerminationRequest
    from coredata.models import ConfigProject, Person
    from service.models import (
        Company,
        CompanyDataProtectionLawTextI18n,
        CompanyInvoiceFooterTextI18n,
        Connection,
        Exploitation,
        SupplyPoint,
    )

    # Configuracions que llegeixen els senyals i serialitzadors (la BD de proves no les porta totes)
    for token, value in (
        ("contract_terminated_status", "T-TERM"),
        ("commitment_deposit_status_paid_token", "T-PAID"),
        ("invoice_type_budget_token", "T-BUDGET"),
        ("invoice_type_invoice_token", "T-INVOICE"),
    ):
        ConfigProject.objects.get_or_create(token=token, defaults={"value": value})
    CommitmentDepositStatus.objects.get_or_create(token="T-PAID", defaults={"name": "paid"})

    company = Company.objects.create(
        name=company_name,
        vat="X0000000X",
        invoice_footer_text="PEU-BASE",
        data_protection_law_text="LOPD-BASE",
    )
    CompanyInvoiceFooterTextI18n.objects.create(company=company, language="es", invoice_footer_text="PEU-ES")
    CompanyDataProtectionLawTextI18n.objects.create(company=company, language="es", data_protection_law_text="LOPD-ES")
    exploitation = Exploitation.objects.create(name=f"Expl {suffix}", token=f"EX{suffix}", company=company)
    connection = Connection.objects.create(token=f"CN{suffix}", exploitation=exploitation)
    supply_point = SupplyPoint.objects.create(token=f"SP{suffix}", connection=connection)
    holder = Person.objects.create(token=f"P{suffix}", name="Titular", surname="Prova")
    contract = Contract.objects.create(
        token=f"C{suffix}", holder=holder, language=language, supply_point_default=supply_point
    )
    contract_request = ContractRequest.objects.create(
        token=f"R{suffix}", holder=holder, person=holder, language=language, supply_point_default=supply_point
    )
    # bulk_create: els senyals de desat de baixa i factura necessiten configuracions que no hi són
    termination = ContractTerminationRequest.objects.bulk_create(
        [ContractTerminationRequest(token=f"B{suffix}", contract=contract, person=holder)]
    )[0]
    invoice = Invoice.objects.bulk_create(
        [Invoice(token=f"3296{suffix.zfill(3)}", contract=contract, company=company, exploitation=exploitation, person=holder, type_final="T-INVOICE")]
    )[0]
    return {
        "company": company,
        "contract": contract,
        "contract_request": contract_request,
        "termination": termination,
        "invoice": invoice,
        "holder": holder,
    }
