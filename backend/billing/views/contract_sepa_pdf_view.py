from coredata.utils.pdf_utils import stamp_test_document
from datetime import datetime
from io import BytesIO

from django.core.files.base import ContentFile
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from xhtml2pdf import pisa

from billing.models import GeneralPaymentSepaDocument, PersonBank
from contract.models import Contract, ContractRequest
from coredata.models import Address, Person
from coredata.serializers import AddressSerializer, PersonAddressSerializer, PersonSerializer
from coredata.utils.iban_validator_utils import resolve_account_bic
from documentmanager.utils.sign_certificate_service import sign_pdf
from service.serializers.company_serializer import CompanySerializer
from billing.permissions import CanViewSepaDocuments
from coredata.utils.pdf_utils import save_temporary_pdf
from coredata.utils.template_utils import (
    build_template_candidates,
    document_language,
    forced_document_language,
    get_requested_language,
    language_differs,
    pick_translated_text,
    resolve_document_language,
)


def _resolve_person_bank(request_data, default_person_bank):
    bank_id = request_data.get("bank_id") or request_data.get("person_bank_id")
    if not bank_id:
        return default_person_bank
    person_bank = PersonBank.objects.filter(id=bank_id).first()
    return person_bank or default_person_bank


def _resolve_person(request_data):
    person_id = request_data.get("person_id")
    if not person_id:
        return None
    if isinstance(person_id, int):
        return Person.objects.filter(id=person_id).first()
    if isinstance(person_id, dict):
        token = person_id.get("id")
        if token:
            return Person.objects.filter(token=token).first()
    return None


def _contact_info(holder_person, contract):
    """
    Telèfon i correu de contacte a mostrar al mandat SEPA.

    Prioritza els contactes escollits al contracte (correu i SMS) si són de la
    persona que surt al document; si no, el contacte per defecte de la persona
    i, finalment, qualsevol contacte actiu seu amb el valor informat.
    """
    if holder_person is None:
        return "", ""

    def _belongs(contact):
        return contact is not None and contact.is_active and contact.person_id == holder_person.id

    person_contacts = list(
        holder_person.contacts.filter(is_active=True).order_by("-is_default", "id")
    )

    email = ""
    contract_email_contact = getattr(contract, "person_contact_email", None) if contract else None
    if _belongs(contract_email_contact) and (contract_email_contact.email or "").strip():
        email = contract_email_contact.email.strip()
    if not email:
        email = next(((c.email or "").strip() for c in person_contacts if (c.email or "").strip()), "")

    phone = ""
    if contract is not None and contract.pk and hasattr(contract, "person_contact_sms"):
        sms_contacts = contract.person_contact_sms.filter(
            person=holder_person, is_active=True
        ).order_by("-is_default", "id")
        phone = next(((c.phone or "").strip() for c in sms_contacts if (c.phone or "").strip()), "")
    if not phone:
        phone = next(((c.phone or "").strip() for c in person_contacts if (c.phone or "").strip()), "")

    return phone, email


def _billing_address(holder, holder_person, contract, context):
    if not holder or not holder_person:
        return None

    contract_billing_address_id = contract.address_billing.id if contract.address_billing else None
    if contract_billing_address_id:
        billing_address = next(
            (address for address in holder.get("addresses", []) if address.get("id") == contract_billing_address_id),
            None,
        )
        if billing_address:
            return billing_address

    billing_address = next(
        (address for address in holder.get("addresses", []) if address.get("is_billing")),
        None,
    )
    if billing_address:
        return billing_address

    if contract.address_billing:
        return PersonAddressSerializer(contract.address_billing, context=context).data
    return None


def _debtor_address(billing_address):
    # La representació serialitzada de l'adreça només porta els ids de població/província/país:
    # la plantilla necessita el model per mostrar-ne el nom.
    address = billing_address.get("address") if isinstance(billing_address, dict) else None
    address_id = address.get("id") if isinstance(address, dict) else address
    if not address_id:
        return None
    return Address.objects.select_related("city", "province", "country").filter(id=address_id).first()


def _supply_point_address(contract, context):
    """Adreça del punt de subministrament per defecte, serialitzada (com a les cartes de
    reclamació), o None si el contracte o la sol·licitud no en té."""
    supply_point = contract.supply_point_default
    if supply_point is None or supply_point.address is None:
        return None
    return AddressSerializer(supply_point.address, context=context).data


def _company_from_contract(contract, context):
    supply_point = contract.supply_point_default
    if (
        supply_point is not None
        and supply_point.connection is not None
        and supply_point.connection.exploitation is not None
        and supply_point.connection.exploitation.company is not None
    ):
        return CompanySerializer(supply_point.connection.exploitation.company, context=context).data
    return None


# AVÍS PERSONALITZACIÓ: el *_personalized.py que es carrega aquí no és en aquest
# repositori, sinó que és una còpia pròpia d'algunes instal·lacions. Si canvies una
# funció que pot substituir, revisa'n també les còpies: el canvi d'aquí no els arriba.
# Permet personalitzar per client: si existeix contract_sepa_pdf_view_personalized,
# s'usa la seva _company_from_contract en lloc de la d'aquest mòdul.
try:
    from billing.views import contract_sepa_pdf_view_personalized
    if hasattr(contract_sepa_pdf_view_personalized, '_company_from_contract'):
        _company_from_contract = contract_sepa_pdf_view_personalized._company_from_contract
except ImportError:
    pass


def _iban_and_swift(person_bank):
    if person_bank and person_bank.iban:
        iban = "IBAN" + person_bank.iban.upper()
        iban = " ".join(iban[i : i + 4] for i in range(0, len(iban), 4))
    else:
        iban = ""

    # El SWIFT del compte mana; si no n'hi ha, el del catàleg o el registre oficial (mai un BIC endevinat)
    swift = ""
    if person_bank:
        swift = resolve_account_bic(
            person_bank.iban, person_bank.swift, person_bank.bank.bic if person_bank.bank else None
        ) or ""
    return iban, swift


def render_contract_sepa_pdf(contract, data, request=None):
    """
    Genera el PDF del mandat SEPA d'un contracte o sol·licitud, signat amb el
    certificat de l'empresa. Retorna els bytes, o None si falla la generació.

    `data` admet els mateixos camps que el cos de la vista: `direct_debit`,
    `mandate_id`, `bank_id`/`person_bank_id` i `person_id`. Es genera en
    l'idioma del contracte/sol·licitud.
    """
    with document_language(getattr(contract, "language", None)):
        return _render_contract_sepa_pdf(contract, data, request=request)


def _render_contract_sepa_pdf(contract, data, request=None):
    general_payment = contract.payment
    # Per defecte és el document «no domiciliat»; amb direct_debit és el mandat de
    # domiciliació (p. ex. l'alta, abans que el pagament de la sol·licitud estigui desat).
    direct_debit = str(data.get("direct_debit", "")).lower() == "true"
    mandate_reference = None
    if direct_debit:
        mandate_reference = data.get("mandate_id") or (
            general_payment.mandate_id if general_payment else None
        )

    default_person_bank = general_payment.IBAN if general_payment and general_payment.IBAN else None
    person_bank = _resolve_person_bank(data, default_person_bank)
    context = {"request": request}
    company = _company_from_contract(contract, context)
    holder_person = _resolve_person(data) or contract.holder
    holder = PersonSerializer(holder_person, context=context).data if holder_person else None
    if holder and holder_person:
        holder["addresses"] = PersonAddressSerializer(
            holder_person.addresses.all(), many=True, context=context
        ).data

    billing_address = _billing_address(holder, holder_person, contract, context)
    iban, swift = _iban_and_swift(person_bank)
    contact_phone, contact_email = _contact_info(holder_person, contract)
    person_fullname = (
        person_bank.name if person_bank and person_bank.name else holder.get("full_name") if holder else ""
    )
    person_token = (
        person_bank.dni if person_bank and person_bank.dni else holder.get("token") if holder else ""
    )

    html_content = render_to_string(
        build_template_candidates(
            "sepa_template.html",
            lang=resolve_document_language(getattr(contract, "language", None)),
        ),
        {
            "iban": iban,
            "swift": swift,
            "now_date": datetime.now().date(),
            "company": company or "",
            "city": (
                contract.supply_point_default.address.city.name
                if contract.supply_point_default
                and contract.supply_point_default.address
                and contract.supply_point_default.address.city
                else ""
            ),
            "holder": holder or "",
            "holder_address": billing_address or "",
            "sp_address": _supply_point_address(contract, context),
            "debtor_address": _debtor_address(billing_address),
            "person_fullname": person_fullname or "",
            "person_token": person_token or "",
            "contact_phone": contact_phone,
            "contact_email": contact_email,
            "contract": contract,
            "no_sepa": not direct_debit,
            "mandate_reference": mandate_reference,
            "data_protection_law_text": pick_translated_text(
                company.get("data_protection_law_text"),
                company.get("data_protection_law_text_translations"),
            )
            if company
            else None,
        },
    )

    pdf_buffer = BytesIO()
    pisa_status = pisa.CreatePDF(html_content, dest=pdf_buffer)
    if pisa_status.err:
        return None

    return sign_pdf(stamp_test_document(pdf_buffer), company, "SEPA DIRECT DEBIT", "SEPA").getvalue()


class ContractSepaPDFView(APIView):
    """
    Generate a SEPA mandate PDF for a contract.

    By default the document is marked as "no direct debit"; with ``direct_debit``
    in the body it is a regular mandate (reference: ``mandate_id`` or the token).

    If the contract has a GeneralPayment, the document is stored on it and its
    URL is returned. If the contract has no payment configured, the contract
    holder is used as the person and the generated PDF is returned directly
    (there is no GeneralPayment to persist it on).
    """

    permission_classes = [IsAuthenticated, CanViewSepaDocuments]

    def post(self, request, contract_id, *args, **kwargs):
        is_request = str(request.query_params.get("is_request", "")).lower() == "true"
        if is_request:
            # contract_id is treated as a ContractRequest id.
            contract = get_object_or_404(ContractRequest, id=contract_id)
        else:
            contract = get_object_or_404(Contract, id=contract_id)
        general_payment = contract.payment
        # `?lang=` imposa l'idioma del mandat (400 si no és vàlid)
        requested_language = get_requested_language(request)
        with forced_document_language(requested_language):
            pdf_bytes = render_contract_sepa_pdf(contract, request.data, request=request)
        if pdf_bytes is None:
            return JsonResponse({"error": "PDF generation failed"}, status=500)

        pdf_filename = f"SEPA_{contract.token}.pdf"

        if language_differs(requested_language, contract):
            # Idioma diferent del del contracte: no es desa res al GeneralPayment
            # (hi queda el mandat anterior); només es retorna un fitxer temporal.
            file_url = save_temporary_pdf(request, pdf_bytes, pdf_filename)
            response = JsonResponse({"pdf_url": file_url, "sepa_document_id": None})
            response["Content-Language"] = requested_language
            return response

        if general_payment:
            # Persist the document on the contract's GeneralPayment (reused per payment).
            sepa, _ = GeneralPaymentSepaDocument.objects.get_or_create(general_payment=general_payment)
        else:
            # No payment to attach to: store a standalone document (built from the
            # contract holder). Can't get_or_create on a null OneToOne, so create one.
            sepa = GeneralPaymentSepaDocument.objects.create()
        sepa.template.save(pdf_filename, ContentFile(pdf_bytes))

        file_url = request.build_absolute_uri(sepa.template.url)
        return JsonResponse({"pdf_url": file_url, "sepa_document_id": sepa.id})
