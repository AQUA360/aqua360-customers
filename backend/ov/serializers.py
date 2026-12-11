from typing import Optional

from django.conf import settings
from rest_framework import serializers
from ov.invoice_visibility import exclude_future_invoices
from ov.invoice_returns import ov_return_info
from ov.blocked_dni import reject_ov_blocked_dni
from contract.models import (
    Contract,
    ContractDataChange,
    ContractLog,
    ContractObservation,
    ContractRequestType,
    ContractStatus,
    ContractTerminationRequest,
    ContractTerminationType,
    PaymentType,
)
from pricing.models import PriceRate
from billing.models import (
    GeneralPayment,
    GeneralPaymentMandateLog,
    GeneralPaymentSepaDocument,
    Invoice,
    InvoiceLineItem,
    InvoiceStatus,
    Payment,
    PaymentStatus,
    Reading,
)
from billing.utils.payment_service import (
    general_payment_reference_count,
    generate_mandate_id,
    get_status_map,
    split_general_payment,
)
from billing.utils.remittance_mark_service import in_pending_remittance
from billing.utils.estimated_reading_value import get_displayed_reading_value
from decouple import config
from coredata.models import (
    ConfigProject,
    Country,
    IdentificationType,
    Person,
    PersonAddress,
    PersonBank,
    PersonContact,
    StreetNumberType,
)
from coredata.utils.iban_validator_utils import resolve_account_bic
from coredata.utils.iban_validator_utils import validate_iban as is_valid_iban
from coredata.utils.person_dni_utils import normalize_person_dni, normalized_dni_expression
from django.utils import timezone
from django.core.exceptions import ImproperlyConfigured, SuspiciousFileOperation
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Count, Value
from django.db.models.functions import Replace, Upper
from django.utils.dateparse import parse_date
from django.utils.text import get_valid_filename
import copy
import logging
import re
from decimal import Decimal
import base64
import binascii
import os

logger = logging.getLogger(__name__)


def supply_point_type_data(contract):
    """Tipus del punt de subministrament per defecte del contracte com a
    `{token, name}`; `None` si no hi ha punt o no té tipus."""
    supply_point = contract.supply_point_default if contract else None
    supply_point_type = supply_point.type if supply_point else None
    if not supply_point_type:
        return None
    return {"token": supply_point_type.token, "name": supply_point_type.name}


class ContractSerializer(serializers.ModelSerializer):
    status_token = serializers.CharField(source="status.token", read_only=True)
    status_name = serializers.CharField(source="status.name", read_only=True)
    holder_token = serializers.CharField(source="holder.token", read_only=True)
    payment_type = serializers.CharField(source="payment.type.token", read_only=True)
    use_type = serializers.CharField(source="use_type.name", read_only=True)
    last_invoice_date = serializers.SerializerMethodField()
    iban = serializers.SerializerMethodField()
    supply_point_address = serializers.SerializerMethodField()
    meter_serial_number = serializers.CharField(
        source="supply_point_default.meter.code", read_only=True
    )
    meter_caliber = serializers.CharField(
        source="supply_point_default.meter.caliber.name", read_only=True
    )
    smart_metering = serializers.SerializerMethodField()
    
    registration_date = serializers.SerializerMethodField()
    termination_date = serializers.SerializerMethodField()

    class Meta:
        model = Contract
        fields = [
            "token",
            "status_token",
            "status_name",
            "holder_token",
            "payment_type",
            "use_type",
            "last_invoice_date",
            "iban",
            "supply_point_address",
            "meter_serial_number",
            "meter_caliber",
            "smart_metering",
            "registration_date",
            "termination_date",
        ]
    
    def get_registration_date(self, obj):
        if obj.registration_date:
            return obj.registration_date.strftime("%d/%m/%Y")
        return obj.created_at.strftime("%d/%m/%Y")
    
    def get_termination_date(self, obj):
        contract_termination_completed_token = _config_value("contract_termination_completed_token")
        contract_terminated_status = _config_value("contract_terminated_status")
        if not contract_termination_completed_token or not contract_terminated_status:
            return None
        termination = ContractTerminationRequest.objects.filter(
            contract=obj,
            status__token=contract_termination_completed_token
        ).first()
        if termination and obj.status.token == contract_terminated_status:
            return termination.approved_at.strftime("%d/%m/%Y") if termination.approved_at else termination.created_at.strftime("%d/%m/%Y")
        return None

    def get_last_invoice_date(self, obj):
        last_invoice = (
            exclude_future_invoices(obj.invoices).order_by("-created_at").first()
        )
        if last_invoice:
            return last_invoice.created_at
        return None

    def get_supply_point_address(self, obj):
        supply_point = obj.supply_point_default
        if supply_point:
            return str(supply_point.address)
        return None

    def get_smart_metering(self, obj):
        return "true" if obj.supply_point_default.meter.has_remote_reading else "false"

    def get_iban(self, obj):
        iban = obj.payment.IBAN.iban if obj.payment and obj.payment.IBAN else None
        if iban:
            first_part = iban[:8]
            last_part = iban[-8:]
            masked_middle = "*" * (len(iban) - 16)
            return f"{first_part}{masked_middle}{last_part}"
        return ""


class BillingDataOVSerializer(serializers.ModelSerializer):
    nif = serializers.CharField(source="holder.token", read_only=True)
    tenant_name = serializers.SerializerMethodField()
    supply_point_address = serializers.SerializerMethodField()
    city = serializers.CharField(
        source="supply_point_default.address.city.name", read_only=True
    )
    postal_code = serializers.CharField(
        source="supply_point_default.address.postal_code", read_only=True
    )
    paper_invoice = serializers.SerializerMethodField()
    email = serializers.SerializerMethodField()
    invoice_language = serializers.SerializerMethodField()
    phone1 = serializers.SerializerMethodField()
    phone2 = serializers.SerializerMethodField()
    payment_type = serializers.CharField(source="payment.type.token", read_only=True)
    iban = serializers.SerializerMethodField()
    holder_name = serializers.SerializerMethodField()
    has_sepa_document = serializers.SerializerMethodField()

    class Meta:
        model = Contract
        fields = [
            "nif",
            "tenant_name",
            "supply_point_address",
            "city",
            "postal_code",
            "paper_invoice",
            "email",
            "invoice_language",
            "phone1",
            "phone2",
            "payment_type",
            "iban",
            "holder_name",
            "has_sepa_document",
        ]

    def get_has_sepa_document(self, obj):
        """`true` si la forma de pagament del contracte té un mandat SEPA
        firmat arxivat (`GeneralPaymentSepaDocument`)."""
        if not obj.payment:
            return False
        return GeneralPaymentSepaDocument.objects.filter(
            general_payment=obj.payment, file__isnull=False
        ).exists()

    def get_tenant_name(self, obj):
        return f"{obj.holder.name} {obj.holder.surname}"

    def get_holder_name(self, obj):
        return f"{obj.holder.name} {obj.holder.surname}"

    def get_supply_point_address(self, obj):
        supply_point = obj.supply_point_default
        if supply_point:
            return str(supply_point.address)
        return None

    def get_email(self, obj):
        contact = obj.person_contact_email
        if contact:
            return contact.email
        return ""

    def get_phone1(self, obj):
        contact = (
            obj.contacts.filter(is_default=True)
            .exclude(phone__isnull=True)
            .exclude(phone__exact="")
            .first()
        )
        if not contact:
            contact = (
                obj.contacts.exclude(phone__isnull=True)
                .exclude(phone__exact="")
                .first()
            )
        return contact.phone if contact else ""

    def get_phone2(self, obj):
        contact = (
            obj.contacts.filter(is_default=False)
            .exclude(phone__isnull=True)
            .exclude(phone__exact="")
            .first()
        )
        if not contact:
            contact = (
                obj.contacts.exclude(phone__isnull=True).exclude(phone__exact="").last()
            )
        return contact.phone if contact else ""

    def get_paper_invoice(self, obj):
        communication_type = obj.communication_type
        return "true" if communication_type != "DIGITAL" else "false"

    def get_invoice_language(self, obj):
        return config("INVOICE_LANGUAGE", default="en")

    def get_iban(self, obj):
        iban = obj.payment.IBAN.iban if obj.payment and obj.payment.IBAN else None
        if iban:
            first_part = iban[:8]
            last_part = iban[-8:]
            masked_middle = "*" * (len(iban) - 16)
            return f"{first_part}{masked_middle}{last_part}"
        return ""


class UpdateBillingDataOVSerializer(serializers.Serializer):
    email = serializers.EmailField(required=False, allow_blank=True, allow_null=True)
    phone1 = serializers.CharField(required=False, allow_blank=True)
    phone2 = serializers.CharField(required=False, allow_blank=True)
    paper_invoice = serializers.BooleanField(required=True)

    def validate(self, data):
        """Validate input data"""
        if not data.get("paper_invoice") in [True, False]:
            raise serializers.ValidationError({"error": "paper invoice is required."})

        # Validate that phone1 and phone2 are different if both provided
        phone1 = data.get("phone1", "").strip()
        phone2 = data.get("phone2", "").strip()

        return data

    def _get_or_create_contact(self, holder, email=None, phone=None, is_default=True):
        filters = {"person": holder}
        if email:
            filters["email"] = email
        if phone:
            filters["phone"] = phone

        # Try to find existing contact
        existing_contact = PersonContact.objects.filter(**filters).first()

        if existing_contact:
            # Update existing contact
            existing_contact.is_default = is_default
            existing_contact.is_active = True
            existing_contact.save()
            return existing_contact, False
        else:
            # Create new contact
            contact = PersonContact.objects.create(
                person=holder,
                email=email,
                phone=phone,
                is_default=is_default,
                is_active=True,
                token=f"{holder.token}_CONTACT_{PersonContact.objects.filter(person=holder).count() + 1}",
            )
            return contact, True

    def update(self, instance: Contract, validated_data):

        try:
            holder = instance.holder
            if not holder:
                raise serializers.ValidationError({"error": "Contract has no holder"})

            with transaction.atomic():
                # Only update email if provided
                if email := validated_data.get("email"):
                    current_person_contact: PersonContact = (
                        instance.person_contact_email
                    )

                    email_contact, email_created = self._get_or_create_contact(
                        holder=holder, email=email, is_default=True
                    )

                    instance.person_contact_email = email_contact
                    instance.save()

                    if email_created and current_person_contact:
                        if instance.contacts.filter(
                            id=current_person_contact.id
                        ).exists():
                            instance.contacts.remove(current_person_contact)

                    if not instance.contacts.filter(id=email_contact.id).exists():
                        instance.contacts.add(email_contact)

                    # Log email change
                    ContractDataChange.objects.create(
                        token=f"CDC_{instance.token}_{ContractDataChange.objects.filter(contract=instance).count() + 1}",
                        requested_at=timezone.now(),
                        approved_at=timezone.now(),
                        contract=instance,
                        previous_person_contact_email=current_person_contact,
                        new_person_contact_email=email_contact,
                    )
                    ContractLog.objects.create(
                        contract=instance,
                        field_name="person_contact_email",
                        old_value=(
                            current_person_contact.email
                            if current_person_contact
                            else "None"
                        ),
                        new_value=email_contact.email,
                        operation_token=f"LOG_{instance.token}_{ContractLog.objects.filter(contract=instance).count() + 1}",
                        user=(
                            self.context["request"].user
                            if self.context.get("request")
                            else None
                        ),
                    )

                phone_1_contact = None
                if phone1 := validated_data.get("phone1"):
                    phone_1_contact, phone1_created = self._get_or_create_contact(
                        holder=holder, phone=phone1, is_default=True
                    )

                    PersonContact.objects.filter(person=holder).filter(
                        phone__isnull=False
                    ).exclude(id=phone_1_contact.id).update(is_default=False)

                    existing_default = (
                        instance.contacts.filter(is_default=True)
                        .exclude(id=phone_1_contact.id)
                        .filter(phone__isnull=False)
                        .first()
                    )
                    if (
                        existing_default
                        and instance.contacts.filter(id=existing_default.id).exists()
                    ):
                        instance.contacts.remove(existing_default)

                    if not instance.contacts.filter(id=phone_1_contact.id).exists():
                        instance.contacts.add(phone_1_contact)

                if phone2 := validated_data.get("phone2"):
                    phone_2_contact, phone2_created = self._get_or_create_contact(
                        holder=holder, phone=phone2, is_default=False
                    )

                    existing_non_defaults: list = (
                        instance.contacts.filter(is_default=False)
                        .exclude(id=phone_2_contact.id)
                        .filter(phone__isnull=False)
                    )

                    if existing_non_defaults:
                        # Remove all existing non-default phone contacts from the contract (if any)
                        for contact in existing_non_defaults:
                            if instance.contacts.filter(id=contact.id).exists():
                                instance.contacts.remove(contact)

                    if not instance.contacts.filter(id=phone_2_contact.id).exists():
                        instance.contacts.add(phone_2_contact)

                    if phone_1_contact:
                        PersonContact.objects.filter(
                            person=holder, phone__isnull=False
                        ).exclude(id=phone_1_contact.id).update(is_default=False)

                # Log observation only if there are changes
                observation_parts = []
                if validated_data.get("email"):
                    observation_parts.append(f"email = {validated_data.get('email')}")
                if validated_data.get("phone1"):
                    observation_parts.append(f"phone1 = {validated_data.get('phone1')}")
                if validated_data.get("phone2"):
                    observation_parts.append(f"phone2 = {validated_data.get('phone2')}")

                if observation_parts:
                    observation_text = "Added by Oficina Virtual:\n " + "\n ".join(
                        observation_parts
                    )

                    ContractObservation.objects.create(
                        user=(
                            self.context["request"].user
                            if self.context.get("request")
                            else None
                        ),
                        contract=instance,
                        observation=observation_text,
                    )

                current_communication_type = instance.communication_type
                new_communication_type = (
                    "PAPER" if validated_data["paper_invoice"] else "DIGITAL"
                )
                instance.communication_type = new_communication_type
                instance.save()

                # log communication_type change
                ContractLog.objects.create(
                    contract=instance,
                    field_name="communication_type",
                    old_value=current_communication_type,
                    new_value=new_communication_type,
                    operation_token=f"LOG_{instance.token}_{ContractLog.objects.filter(contract=instance).count() + 1}",
                    user=(
                        self.context["request"].user
                        if self.context.get("request")
                        else None
                    ),
                )

            return instance

        except Exception as e:
            logger.exception("Error inesperat")
            raise serializers.ValidationError(
                {"error": "Failed to update billing data."}
            )


# Format mínim d'un IBAN (de qualsevol país): país, dos dígits i fins a 30
# caràcters alfanumèrics. No es valida el dígit de control: n'hi ha d'estrangers
# que no sabríem validar, i d'això s'ocupa l'Oficina Virtual.
IBAN_BASIC_FORMAT = re.compile(r"^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$")


class UpdateBillingDataOVIBANSerializer(serializers.Serializer):
    iban = serializers.CharField(required=True, max_length=64)
    nif = serializers.CharField(
        required=True, max_length=50, validators=[reject_ov_blocked_dni]
    )
    iban_holder_name = serializers.CharField(required=True, max_length=255)
    iban_holder_dni = serializers.CharField(
        required=True, max_length=50, validators=[reject_ov_blocked_dni]
    )

    def validate(self, data):
        """Validate input data"""
        if not data.get("iban"):
            raise serializers.ValidationError({"iban": "IBAN is required."})
        if not data.get("nif"):
            raise serializers.ValidationError({"nif": "NIF is required."})
        if not data.get("iban_holder_name"):
            raise serializers.ValidationError(
                {"iban_holder_name": "IBAN holder name is required."}
            )
        if not data.get("iban_holder_dni"):
            raise serializers.ValidationError(
                {"iban_holder_dni": "IBAN holder DNI is required."}
            )

        # Clean IBAN format
        data["iban"] = data["iban"].replace(" ", "").upper()

        # Clean NIF format
        data["nif"] = data["nif"].strip().upper()
        data["iban_holder_dni"] = data["iban_holder_dni"].strip().upper()
        if not IBAN_BASIC_FORMAT.match(data["iban"]):
            raise serializers.ValidationError({"iban": "Invalid IBAN format."})
        return data

    def update(self, instance: Contract, validated_data):
        """Posa el compte nou a la forma de pagament del contracte i la passa a
        domiciliació (`ConfigProject` `direct_debit_token`).

        - Si la forma de pagament és compartida amb altres contractes o
          sol·licituds, se'n fa una còpia per a aquest contracte (com la
          pantalla interna) i el compte vell no es desactiva.
        - Si l'IBAN canvia, es genera un mandat nou i es retira el mandat SEPA
          signat de l'IBAN vell (el document queda arxivat).
        - Si l'IBAN és el mateix i ja és domiciliada, no es canvia res.
        - Les factures ja emeses mantenen la forma de pagament que tenien.
        """
        holder: Person = instance.holder
        if not holder:
            raise serializers.ValidationError({"error": "Contract has no holder"})

        # Validate NIF matches contract holder
        if holder.token != validated_data["nif"]:
            raise serializers.ValidationError(
                {"error": "NIF does not match the contract holder's NIF"}
            )

        direct_debit = _ov_direct_debit_payment_type()
        user = (
            self.context["request"].user if self.context.get("request") else None
        )
        new_iban = validated_data["iban"]

        with transaction.atomic():
            general_payment = None
            if instance.payment_id:
                general_payment = GeneralPayment.objects.select_for_update().get(
                    pk=instance.payment_id
                )
            person_bank_current = general_payment.IBAN if general_payment else None
            previous_type = general_payment.type if general_payment else None
            same_iban = bool(
                person_bank_current
                and (person_bank_current.iban or "").replace(" ", "").upper()
                == new_iban
            )
            type_changed = previous_type != direct_debit
            if same_iban and not type_changed:
                # Ja domiciliada amb aquest IBAN: res a fer
                instance.payment = general_payment
                return instance

            created_payment = None
            if general_payment is None:
                created_payment = general_payment = GeneralPayment.objects.create(
                    token=instance.token, type=direct_debit
                )
            elif general_payment_reference_count(general_payment) > 1:
                # Compartida: el canvi només ha d'afectar aquest contracte
                created_payment = general_payment = split_general_payment(
                    general_payment
                )
            instance.payment = general_payment

            if same_iban:
                person_bank_new = person_bank_current
            else:
                if (
                    person_bank_current
                    and not GeneralPayment.objects.filter(IBAN=person_bank_current)
                    .exclude(pk=general_payment.pk)
                    .exists()
                ):
                    person_bank_current.is_active = False
                    person_bank_current.is_default = False
                    person_bank_current.deactivated_at = timezone.now()
                    person_bank_current.save()

                person_bank_new = PersonBank.objects.create(
                    person=holder,
                    iban=new_iban,
                    account_number=new_iban,
                    name=validated_data["iban_holder_name"],
                    dni=validated_data["iban_holder_dni"],
                    is_active=True,
                    is_default=True,
                    origin=PersonBank.ORIGIN_OV,
                    country=Country.objects.filter(iso_code=new_iban[:2]).first(),
                    token=f"{holder.token}_BANK_{PersonBank.objects.filter(person=holder).count() + 1}",
                )
                general_payment.IBAN = person_bank_new
                # El mandat signat era de l'IBAN vell: deixa de ser vigent,
                # però el document queda al gestor documental.
                GeneralPaymentSepaDocument.objects.filter(
                    general_payment=general_payment
                ).delete()

            general_payment.type = direct_debit
            if not same_iban or not general_payment.mandate_id:
                new_mandate_id = generate_mandate_id(general_payment, instance.token)
                if new_mandate_id and new_mandate_id != general_payment.mandate_id:
                    GeneralPaymentMandateLog.objects.create(
                        general_payment=general_payment,
                        previous_mandate_id=general_payment.mandate_id,
                        new_mandate_id=new_mandate_id,
                        user=user,
                        is_manual=False,
                    )
                    general_payment.mandate_id = new_mandate_id
            general_payment.save()
            instance.save()

            # Log the change in ContractDataChange
            ContractDataChange.objects.create(
                token=f"CDC_{instance.token}_{ContractDataChange.objects.filter(contract=instance).count() + 1}",
                requested_at=timezone.now(),
                approved_at=timezone.now(),
                contract=instance,
                new_payment=person_bank_new,
                previous_payment=person_bank_current,
                new_payment_type=direct_debit,
                previous_payment_type=previous_type,
                new_general_payment=created_payment,
                user=user,
            )
            if not same_iban:
                ContractLog.objects.create(
                    contract=instance,
                    field_name="payment_IBAN",
                    old_value=(
                        person_bank_current.iban if person_bank_current else "None"
                    ),
                    new_value=person_bank_new.iban,
                    operation_token=f"LOG_{instance.token}_{ContractLog.objects.filter(contract=instance).count() + 1}",
                    user=user,
                )
            if type_changed:
                ContractLog.objects.create(
                    contract=instance,
                    field_name="payment_type",
                    old_value=previous_type.token if previous_type else "None",
                    new_value=direct_debit.token,
                    operation_token=f"LOG_{instance.token}_{ContractLog.objects.filter(contract=instance).count() + 1}",
                    user=user,
                )

        return instance


def _ov_direct_debit_payment_type():
    """`PaymentType` de domiciliació (`ConfigProject` `direct_debit_token`).
    `ImproperlyConfigured` (500) si no està configurat o no existeix."""
    token = (
        ConfigProject.objects.filter(token="direct_debit_token")
        .values_list("value", flat=True)
        .first()
    )
    payment_type = PaymentType.objects.filter(token=token).first() if token else None
    if not payment_type:
        raise ImproperlyConfigured("direct_debit_token is not a valid PaymentType")
    return payment_type


def ov_pdf_from_date():
    """Data a partir de la qual l'OV ofereix el PDF de les factures
    (`ConfigProject` `ov_pdf_from`). `None` si no està configurada o no és una
    data vàlida: llavors tots els PDF es consideren disponibles."""
    from coredata.models import ConfigProject

    value = (
        ConfigProject.objects.filter(token="ov_pdf_from")
        .values_list("value", flat=True)
        .first()
    )
    if not value:
        return None
    try:
        return parse_date(value)
    except ValueError:
        return None


class OVPdfAvailableMixin:
    """`pdf_available` amb una sola consulta a `ConfigProject` per petició: la
    data es desa al context del serialitzador arrel, que comparteixen tots
    els elements d'un `many=True`."""

    def _ov_pdf_from(self):
        context = self.context
        if "ov_pdf_from" not in context:
            context["ov_pdf_from"] = ov_pdf_from_date()
        return context["ov_pdf_from"]

    def get_pdf_available(self, obj) -> bool:
        pdf_from_date = self._ov_pdf_from()
        if pdf_from_date and obj.issue_date and obj.issue_date < pdf_from_date:
            return False
        return True


class OVPaymentTypeMixin:
    """`payment_type`: token de la forma de pagament de la factura
    (`payment_type_token_final`), el mateix que torna
    `/ov/dictionary/payment-types/`. Torna `None` si el token no correspon a cap
    `PaymentType` (buit, «-», «Sense pagament configurat»...). Els tokens
    vàlids es carreguen una sola vegada per petició: es desen al context del
    serialitzador arrel, que comparteixen tots els elements d'un `many=True`."""

    def _ov_payment_type_tokens(self):
        context = self.context
        if "ov_payment_type_tokens" not in context:
            context["ov_payment_type_tokens"] = set(
                PaymentType.objects.values_list("token", flat=True)
            )
        return context["ov_payment_type_tokens"]

    def get_payment_type(self, obj) -> Optional[str]:
        token = obj.payment_type_token_final
        if token and token in self._ov_payment_type_tokens():
            return token
        return None


class OVInvoiceReturnMixin:
    """`is_returned` i `last_return`: retorn bancari dels rebuts de la factura
    (vegeu `ov.invoice_returns`). La vista ha d'anotar la consulta amb
    `annotate_ov_returns`; si no ho fa, es llegeix factura a factura."""

    def _ov_return(self, obj):
        cache = self.context.setdefault("ov_invoice_returns", {})
        if obj.pk not in cache:
            is_returned, last_return = ov_return_info(obj)
            if last_return and last_return["date"]:
                last_return["date"] = last_return["date"].isoformat()
            cache[obj.pk] = (is_returned, last_return)
        return cache[obj.pk]

    def get_is_returned(self, obj) -> bool:
        return self._ov_return(obj)[0]

    def get_last_return(self, obj):
        return self._ov_return(obj)[1]


class BillingContractInvoicesOVSerializer(
    OVPaymentTypeMixin, OVInvoiceReturnMixin, OVPdfAvailableMixin, serializers.Serializer
):

    contract_number = serializers.CharField(source="contract.token", read_only=True)
    invoice_number = serializers.CharField(source="serie_final", read_only=True)
    invoice_token = serializers.CharField(source="token", read_only=True)
    invoice_date = serializers.DateField(source="issue_date", read_only=True)
    invoice_amount = serializers.FloatField(source="left_to_pay", read_only=True)
    # invoice_amount = serializers.FloatField(source="left_to_pay", read_only=True)
    # only using invoice_amount in ov, no need for total_final (currently)
    # invoice_left_to_pay = serializers.FloatField(source="left_to_pay", read_only=True)

    invoice_status = serializers.CharField(source="status.name", read_only=True)
    status = serializers.SerializerMethodField()
    payment_type = serializers.SerializerMethodField()
    pdf_available = serializers.SerializerMethodField()
    is_returned = serializers.SerializerMethodField()
    last_return = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = [
            "contract_number",
            "invoice_number",
            "invoice_date",
            "invoice_amount",
            "invoice_status",
            "invoice_token",
            "pdf_available",
            "status",
            "payment_type",
            "is_returned",
            "last_return",
        ]

    def get_status(self, obj):
        """Estat de la factura com a objecte `{token, name}`; `null` si la
        factura no té estat. S'afegeix al costat de `invoice_status`, que es
        manté per compatibilitat."""
        if not obj.status:
            return None
        return {"token": obj.status.token, "name": obj.status.name}
class BillingContractInvoicesTotalFinalOVSerializer(
    OVPaymentTypeMixin, OVInvoiceReturnMixin, OVPdfAvailableMixin, serializers.Serializer
):

    contract_number = serializers.CharField(source="contract.token", read_only=True)
    invoice_number = serializers.CharField(source="serie_final", read_only=True)
    invoice_token = serializers.CharField(source="token", read_only=True)
    invoice_date = serializers.DateField(source="issue_date", read_only=True)
    invoice_amount = serializers.FloatField(source="total_final", read_only=True)
    # invoice_amount = serializers.FloatField(source="left_to_pay", read_only=True)
    # only using invoice_amount in ov, no need for total_final (currently)
    # invoice_left_to_pay = serializers.FloatField(source="left_to_pay", read_only=True)

    invoice_status = serializers.CharField(source="status.name", read_only=True)
    status = serializers.SerializerMethodField()
    payment_type = serializers.SerializerMethodField()
    pdf_available = serializers.SerializerMethodField()
    is_returned = serializers.SerializerMethodField()
    last_return = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = [
            "contract_number",
            "invoice_number",
            "invoice_date",
            "invoice_amount",
            "invoice_status",
            "invoice_token",
            "pdf_available",
            "status",
            "payment_type",
            "is_returned",
            "last_return",
        ]

    def get_status(self, obj):
        """Estat de la factura com a objecte `{token, name}`; `null` si la
        factura no té estat. S'afegeix al costat de `invoice_status`, que es
        manté per compatibilitat."""
        if not obj.status:
            return None
        return {"token": obj.status.token, "name": obj.status.name}


class PersonInvoiceOVSerializer(
    OVPaymentTypeMixin, OVInvoiceReturnMixin, OVPdfAvailableMixin, serializers.Serializer
):
    """Una factura de `GET /ov/person-invoices/`. A diferència de
    `/ov/invoices/`, `invoice_amount` és el total i el pendent va a
    `pending_amount`. `is_holder`/`is_payer` es calculen amb el DNI ja
    normalitzat del context (`dni`) contra les dades congelades a la factura;
    si la factura no té pagador, el pagador és el titular."""

    invoice_number = serializers.CharField(source="serie_final", read_only=True)
    invoice_token = serializers.CharField(source="token", read_only=True)
    invoice_date = serializers.DateField(source="issue_date", read_only=True)
    invoice_amount = serializers.FloatField(source="total_final", read_only=True)
    pending_amount = serializers.FloatField(source="left_to_pay", read_only=True)
    invoice_status = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    payment_type = serializers.SerializerMethodField()
    pdf_available = serializers.SerializerMethodField()
    is_returned = serializers.SerializerMethodField()
    last_return = serializers.SerializerMethodField()
    is_holder = serializers.SerializerMethodField()
    is_payer = serializers.SerializerMethodField()

    def get_invoice_status(self, obj):
        return obj.status.name if obj.status else None

    def get_status(self, obj):
        if not obj.status:
            return None
        return {"token": obj.status.token, "name": obj.status.name}

    def get_is_holder(self, obj):
        return bool(obj.customer_token_final) and (
            obj.customer_token_final == self.context.get("dni")
        )

    def get_is_payer(self, obj):
        payer = obj.payer_token_final or obj.customer_token_final
        return bool(payer) and payer == self.context.get("dni")


def _displayed_values_cache(serializer):
    """Memòria dels valors mostrats de les lectures, compartida per tota la
    resposta (el context és el del serializer arrel)."""
    return serializer.context.setdefault("_displayed_reading_values", {})


class InvoiceConsumptionSerializer(serializers.ModelSerializer):
    meter = serializers.CharField(source="contract.supply_point_default.meter.code")
    reading = serializers.SerializerMethodField()
    is_estimated = serializers.SerializerMethodField()
    origin = serializers.CharField(default="")
    contract_number = serializers.CharField(source="contract.token")

    class Meta:
        model = Invoice
        fields = [
            "meter",
            "reading",
            "consumption",
            "origin",
            "contract_number",
            "is_estimated",
        ]

    def get_reading(self, obj):
        # Get the latest reading for this invoice, or '' if none exist
        reading = obj.readings.order_by("-reading_date").first()
        if not reading:
            return ""
        return get_displayed_reading_value(reading, _displayed_values_cache(self))

    def get_is_estimated(self, obj):
        reading = obj.readings.order_by("-reading_date").first()
        return reading.is_estimated if reading else False


class BilledConsumptionsOVSerializer(serializers.Serializer):
    timestamp = serializers.DateField(source="issue_date")
    consumptions = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = ["timestamp", "consumptions"]

    def get_consumptions(self, obj):
        # For each invoice, return its consumption data
        serializer = InvoiceConsumptionSerializer(obj, context=self.context)
        return [serializer.data]


INVOICE_IN_PENDING_REMITTANCE_ERROR = (
    "Invoice has a receipt in a pending remittance and will be collected by direct debit."
)


class InvoiceInPendingRemittance(Exception):
    """La factura té algun rebut no cobrat en una remesa pendent d'enviar."""


class InvoicePaidSerializer(serializers.Serializer):
    contract_token = serializers.CharField(required=True)
    invoice_token = serializers.CharField(required=True)
    # Opcionals: si l'OV els envia, l'import es contrasta amb els rebuts que es
    # marquen com a pagats i la referència del TPV queda al registre.
    amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, min_value=Decimal("0")
    )
    transaction_reference = serializers.CharField(
        required=False, allow_blank=True, max_length=100
    )

    # Després d'`update`: si la factura ja estava pagada abans de la crida
    already_paid = False

    def validate(self, data):
        contract_token = data.get("contract_token")
        invoice_token = data.get("invoice_token")

        if not contract_token:
            raise serializers.ValidationError(
                {"contract_token": "Contract token is required."}
            )
        if not invoice_token:
            raise serializers.ValidationError(
                {"invoice_token": "Invoice token is required."}
            )

        return data

    def update(self, validated_data):
        #invoice type invoice to avoid getting budgets
        invoice_type_invoice_token = _config_value("invoice_type_invoice_token")
        if not invoice_type_invoice_token:
            logger.error("ConfigProject invoice_type_invoice_token is not configured")
            raise serializers.ValidationError(
                {"error": "Payment confirmation is not available."}
            )
        invoice: Invoice = exclude_future_invoices(Invoice.objects).filter(
            token=validated_data["invoice_token"],
            contract__token=validated_data["contract_token"],
            type_final=invoice_type_invoice_token
        ).first()
        if not invoice:
            raise serializers.ValidationError(
                {"error": "Invoice not found for the given contract."}
            )

        try:
            payment_status_map = get_status_map()
            paid_status = payment_status_map["payment_status_paid_token"]
            
            #TODO: Review payment type assignment Hardcoded for TPV_ONLINE
            payment_type_by_token = PaymentType.objects.filter(token="TPV_ONLINE").first()
            
            
            with transaction.atomic():
                # Bloqueja els rebuts: una remesa o un altre pagament no els pot canviar alhora
                payments = list(
                    Payment.objects.select_for_update().filter(invoice=invoice)
                )
                if not payments:
                    raise serializers.ValidationError(
                        {"error": "No payments found for this invoice."}
                    )

                unpaid = [p for p in payments if p.status != paid_status]
                # Només compten els rebuts actius: un d'inactiu no es cobra ni per remesa ni per TPV
                active_unpaid_ids = [p.id for p in unpaid if p.is_active]
                # Un rebut en una remesa pendent d'enviar el cobrarà el banc: no es marca pagat
                if active_unpaid_ids and in_pending_remittance(
                    Payment.objects.filter(id__in=active_unpaid_ids)
                ).exists():
                    raise InvoiceInPendingRemittance()
                self.already_paid = not active_unpaid_ids

                amount = validated_data.get("amount")
                if amount is not None and active_unpaid_ids:
                    pending_total = sum(
                        (p.amount or Decimal("0"))
                        for p in unpaid
                        if p.is_active
                    )
                    if pending_total.quantize(Decimal("0.01")) != amount.quantize(Decimal("0.01")):
                        raise serializers.ValidationError(
                            {"amount": "Amount does not match the pending amount of the invoice."}
                        )

                for payment in unpaid:
                    if not payment.is_active:
                        continue
                    payment.status = paid_status
                    payment.payment_type = "TPV ONLINE"

                    if payment_type_by_token:
                        payment.payment_type_token = payment_type_by_token.token

                    payment.payment_date = timezone.now().date()
                    payment.save()

            invoice.refresh_from_db()

            return invoice

        except (InvoiceInPendingRemittance, serializers.ValidationError):
            raise
        except Exception as e:
            logger.exception("Error inesperat")
            raise serializers.ValidationError(
                {"error": "Failed to mark invoice as paid."}
            )


class InvoicePDFSerializer(serializers.ModelSerializer):
    contract_number = serializers.CharField(source="contract.token", read_only=True)
    status_name = serializers.CharField(source="status.name", read_only=True)
    customer_full_address = serializers.SerializerMethodField()
    issue_date_formatted = serializers.SerializerMethodField()
    due_date_formatted = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = [
            "token",
            "number",
            "contract_number",
            "issue_date_formatted",
            "due_date_formatted",
            "status_name",
            "customer_final",
            "customer_full_address",
            "customer_email_final",
            "customer_tlf_final",
            "subtotal_final",
            "total_final",
            "left_to_pay",
            "payment_iban_final",
            "title_final",
            "serie_final",
            "type_final",
        ]

    def get_customer_full_address(self, obj):
        address_parts = [
            obj.address_final,
            obj.postal_code_final,
            obj.city_final,
            obj.province_final,
            obj.country_final,
        ]
        return ", ".join(filter(None, address_parts))

    def get_issue_date_formatted(self, obj):
        return obj.issue_date.strftime("%d/%m/%Y") if obj.issue_date else ""

    def get_due_date_formatted(self, obj):
        return obj.due_date.strftime("%d/%m/%Y") if obj.due_date else ""


def _validated_procedure_iban(value):
    """Normalitza l'IBAN d'un tràmit (sense espais, en majúscules) i, si no és
    buit, en valida el format i el dígit de control (mòdul 97 i, per a `ES`,
    els dígits de control interns) amb el validador comú del PA. Un IBAN buit
    es deixa passar: l'obligatorietat per a domiciliació es comprova a part."""
    iban = (value or "").replace(" ", "").upper()
    if iban and not is_valid_iban(iban):
        raise serializers.ValidationError("Invalid IBAN.")
    return iban


def mask_iban(iban):
    """
    Mask an IBAN keeping only the first and last 8 characters, following the
    convention documented for the OV API (8 primeros + asteriscos + 8 últimos).

    Returns "" for a missing value so the field always serialises as a string.
    Values of 16 characters or fewer are masked entirely: there is no room to
    keep both ends without disclosing the whole account.
    """
    if not iban:
        return ""
    iban = str(iban)
    if len(iban) <= 16:
        return "*" * len(iban)
    return f"{iban[:8]}{'*' * (len(iban) - 16)}{iban[-8:]}"


def mask_dni(dni):
    """
    Emmascara un NIF/DNI seguint el criteri de l'AEPD: es deixen visibles les
    4 xifres centrals i la resta es substitueix per asteriscos, mantenint la
    llargada original (p. ex. 9 caràcters -> 3 asteriscos, 4 visibles, 2
    asteriscos).

    Retorna "" si no hi ha valor. Els valors de menys de 9 caràcters
    s'emmascaren sencers: no tenen prou llargada per mostrar-ne el centre
    sense revelar-ne massa.
    """
    if not dni:
        return ""
    dni = str(dni)
    if len(dni) < 9:
        return "*" * len(dni)
    return f"{'*' * 3}{dni[3:7]}{'*' * (len(dni) - 7)}"


def normalize_iban(iban):
    """IBAN sense espais i en majúscules (`""` si no hi ha valor)."""
    return "".join(str(iban or "").split()).upper()


class ContractHolderOVSerializer(serializers.Serializer):
    """
    `contract_holder` — the contract holder (``Contract.holder``, a
    ``coredata.Person``).
    """

    dni = serializers.SerializerMethodField()
    nombre = serializers.SerializerMethodField()

    def get_dni(self, obj):
        return obj.token

    def get_nombre(self, obj):
        parts = [part for part in (obj.name, obj.surname) if part]
        return " ".join(parts) if parts else None


class ContractDebitHolderOVSerializer(serializers.Serializer):
    """
    `direct_debit_holder` — the holder of the direct-debit account
    (``Contract.payment.IBAN``, a ``coredata.PersonBank``).
    """

    dni = serializers.SerializerMethodField()
    nombre = serializers.SerializerMethodField()
    iban = serializers.SerializerMethodField()

    def get_dni(self, obj):
        if obj.dni:
            return obj.dni
        return obj.person.token if obj.person else None

    def get_nombre(self, obj):
        if obj.name:
            return obj.name
        if obj.person:
            parts = [part for part in (obj.person.name, obj.person.surname) if part]
            return " ".join(parts) if parts else None
        return None

    def get_iban(self, obj):
        return mask_iban(obj.iban)


class ContractListItemOVSerializer(serializers.Serializer):
    """
    One element of `GET /ov/contracts/` — see `ContractListItem` in
    `docs/ov/openapi.yaml`.

    Every field is a `SerializerMethodField` on purpose: DRF's nested
    ``source=`` traversal drops the key entirely when it walks into a null FK,
    which would break the always-present contract this endpoint documents.
    """

    token = serializers.SerializerMethodField()
    status_token = serializers.SerializerMethodField()
    status_name = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    payment_type = serializers.SerializerMethodField()
    contract_holder = serializers.SerializerMethodField()
    direct_debit_holder = serializers.SerializerMethodField()
    allowed_actions = serializers.SerializerMethodField()
    is_account_holder = serializers.SerializerMethodField()
    supply_point_type = serializers.SerializerMethodField()

    def _request_dni(self):
        """DNI passat per query, normalitzat (`None` si no n'hi ha)."""
        request = self.context.get("request")
        if request is None:
            return None
        dni = (request.query_params.get("dni") or "").strip().upper()
        return dni or None

    @staticmethod
    def _iban(obj):
        return obj.payment.IBAN if obj.payment else None

    @staticmethod
    def _iban_holder_dni(iban):
        if not iban:
            return None
        dni = iban.dni or (iban.person.token if iban.person else None)
        if not dni:
            return None
        return str(dni).strip().upper()

    def get_token(self, obj):
        return obj.token

    def get_status_token(self, obj):
        return obj.status.token if obj.status else None

    def get_status_name(self, obj):
        return obj.status.name if obj.status else None

    def get_status(self, obj):
        if not obj.status:
            return None
        return {"token": obj.status.token, "name": obj.status.name}

    def get_payment_type(self, obj):
        return obj.payment.type.token if obj.payment and obj.payment.type else None

    def get_contract_holder(self, obj):
        if not obj.holder:
            return None
        return ContractHolderOVSerializer(obj.holder).data

    def get_direct_debit_holder(self, obj):
        person_bank = obj.payment.IBAN if obj.payment else None
        if not person_bank:
            return None
        return ContractDebitHolderOVSerializer(person_bank).data

    def get_supply_point_type(self, obj):
        return supply_point_type_data(obj)

    def get_allowed_actions(self, obj):
        # TODO: the per-contract allow-list of actions is not defined yet, so no
        # action is advertised for any contract.
        return []

    def get_is_account_holder(self, obj):
        """`true` si el `dni` de la query coincide amb el titular del compte
        de domiciliació; `false` si el `dni` no hi és o no coincideix (la clau
        s'elimina del resultat quan no hi ha `dni`)."""
        dni = self._request_dni()
        if not dni:
            return False
        iban_dni = self._iban_holder_dni(self._iban(obj))
        if not iban_dni:
            return False
        return dni == iban_dni

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not self._request_dni():
            data.pop("is_account_holder", None)
        return data


class ContractFullDetailSerializer(serializers.ModelSerializer):
    """Detalle completo de un contrato (contrato + facturación + datos de la
    cuenta de domiciliación). Corresponde al esquema `ContractFullDetail`."""

    status_token = serializers.CharField(source="status.token", read_only=True)
    status_name = serializers.CharField(source="status.name", read_only=True)
    holder_token = serializers.CharField(source="holder.token", read_only=True)
    payment_type = serializers.CharField(source="payment.type.token", read_only=True)
    use_type = serializers.CharField(source="use_type.name", read_only=True)
    last_invoice_date = serializers.SerializerMethodField()
    supply_point_address = serializers.SerializerMethodField()
    meter_serial_number = serializers.CharField(
        source="supply_point_default.meter.code", read_only=True
    )
    meter_caliber = serializers.CharField(
        source="supply_point_default.meter.caliber.name", read_only=True
    )
    smart_metering = serializers.SerializerMethodField()
    registration_date = serializers.SerializerMethodField()
    termination_date = serializers.SerializerMethodField()

    nif = serializers.CharField(source="holder.token", read_only=True)
    tenant_name = serializers.SerializerMethodField()
    holder_name = serializers.SerializerMethodField()
    city = serializers.CharField(
        source="supply_point_default.address.city.name", read_only=True
    )
    postal_code = serializers.CharField(
        source="supply_point_default.address.postal_code", read_only=True
    )
    paper_invoice = serializers.SerializerMethodField()
    email = serializers.SerializerMethodField()
    invoice_language = serializers.SerializerMethodField()
    phone1 = serializers.SerializerMethodField()
    phone2 = serializers.SerializerMethodField()

    supply_point_type = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    account_holder_dni = serializers.SerializerMethodField()
    is_account_holder = serializers.SerializerMethodField()
    is_holder = serializers.SerializerMethodField()
    is_payer = serializers.SerializerMethodField()
    holder_address = serializers.SerializerMethodField()
    iban = serializers.SerializerMethodField()
    has_sepa_document = serializers.SerializerMethodField()

    class Meta:
        model = Contract
        fields = [
            "token",
            "status_token",
            "status_name",
            "holder_token",
            "payment_type",
            "use_type",
            "last_invoice_date",
            "supply_point_address",
            "meter_serial_number",
            "meter_caliber",
            "smart_metering",
            "registration_date",
            "termination_date",
            "nif",
            "tenant_name",
            "holder_name",
            "city",
            "postal_code",
            "paper_invoice",
            "email",
            "invoice_language",
            "phone1",
            "phone2",
            "account_holder_dni",
            "is_account_holder",
            "holder_address",
            "iban",
            "status",
            "is_holder",
            "is_payer",
            "has_sepa_document",
            "supply_point_type",
        ]

    def get_supply_point_type(self, obj):
        return supply_point_type_data(obj)

    def _iban(self, obj):
        return obj.payment.IBAN if obj.payment and obj.payment.IBAN else None

    def get_registration_date(self, obj):
        if obj.registration_date:
            return obj.registration_date.strftime("%d/%m/%Y")
        return obj.created_at.strftime("%d/%m/%Y")

    def get_termination_date(self, obj):
        contract_termination_completed_token = _config_value("contract_termination_completed_token")
        contract_terminated_status = _config_value("contract_terminated_status")
        if not contract_termination_completed_token or not contract_terminated_status:
            return None
        termination = ContractTerminationRequest.objects.filter(
            contract=obj,
            status__token=contract_termination_completed_token
        ).first()
        if termination and obj.status.token == contract_terminated_status:
            return termination.approved_at.strftime("%d/%m/%Y") if termination.approved_at else termination.created_at.strftime("%d/%m/%Y")
        return None

    def get_last_invoice_date(self, obj):
        last_invoice = (
            exclude_future_invoices(obj.invoices).order_by("-created_at").first()
        )
        if last_invoice:
            return last_invoice.created_at
        return None

    def get_supply_point_address(self, obj):
        supply_point = obj.supply_point_default
        if supply_point:
            return str(supply_point.address)
        return None

    def get_smart_metering(self, obj):
        supply_point = obj.supply_point_default
        if not supply_point or not supply_point.meter:
            return "false"
        return "true" if supply_point.meter.has_remote_reading else "false"

    def get_tenant_name(self, obj):
        if not obj.holder:
            return ""
        return f"{obj.holder.name} {obj.holder.surname}"

    def get_holder_name(self, obj):
        if not obj.holder:
            return ""
        return f"{obj.holder.name} {obj.holder.surname}"

    def get_email(self, obj):
        contact = obj.person_contact_email
        if contact:
            return contact.email
        return ""

    def get_phone1(self, obj):
        contact = (
            obj.contacts.filter(is_default=True)
            .exclude(phone__isnull=True)
            .exclude(phone__exact="")
            .first()
        )
        if not contact:
            contact = (
                obj.contacts.exclude(phone__isnull=True)
                .exclude(phone__exact="")
                .first()
            )
        return contact.phone if contact else ""

    def get_phone2(self, obj):
        contact = (
            obj.contacts.filter(is_default=False)
            .exclude(phone__isnull=True)
            .exclude(phone__exact="")
            .first()
        )
        if not contact:
            contact = (
                obj.contacts.exclude(phone__isnull=True).exclude(phone__exact="").last()
            )
        return contact.phone if contact else ""

    def get_paper_invoice(self, obj):
        communication_type = obj.communication_type
        return "true" if communication_type != "DIGITAL" else "false"

    def get_invoice_language(self, obj):
        return config("INVOICE_LANGUAGE", default="en")

    def get_account_holder_dni(self, obj):
        iban = self._iban(obj)
        if not iban:
            return None
        return iban.dni or (
            iban.person.token if iban.person and iban.person.token else None
        )

    def _request_dni(self):
        """DNI passat per query, normalitzat (`None` si no n'hi ha)."""
        request = self.context.get("request")
        if request is None:
            return None
        dni = (request.query_params.get("dni") or "").strip().upper()
        return dni or None

    @staticmethod
    def _iban_holder_dni(iban):
        if not iban:
            return None
        dni = iban.dni or (iban.person.token if iban.person else None)
        if not dni:
            return None
        return str(dni).strip().upper()

    def get_is_account_holder(self, obj):
        """`true` només si la query passa un `dni` que coincideix amb el
        titular del compte de domiciliació (normalitzat). Sense `dni` a la
        query la clau s'elimina del resultat."""
        dni = self._request_dni()
        if not dni:
            return False
        iban_dni = self._iban_holder_dni(self._iban(obj))
        if not iban_dni:
            return False
        return dni == iban_dni

    def get_status(self, obj):
        """Estat del contracte com a objecte `{token, name}`; `null` si el
        contracte no té estat. Substitució estructural de `status_token` /
        `status_name`, que es mantenen per compatibilitat."""
        if not obj.status:
            return None
        return {"token": obj.status.token, "name": obj.status.name}

    def get_has_sepa_document(self, obj):
        """`true` si la forma de pagament del contracte té un mandat SEPA
        firmat arxivat (`GeneralPaymentSepaDocument`)."""
        if not obj.payment:
            return False
        return GeneralPaymentSepaDocument.objects.filter(
            general_payment=obj.payment, file__isnull=False
        ).exists()

    @staticmethod
    def _holder_dni(obj):
        if not obj.holder:
            return None
        dni = obj.holder.token
        if not dni:
            return None
        return str(dni).strip().upper()

    def get_is_holder(self, obj):
        """`true` si el `dni` de la query coincideix amb el titular del
        contracte (normalitzat). Sense `dni` a la query la clau s'elimina del
        resultat."""
        dni = self._request_dni()
        if not dni:
            return False
        holder_dni = self._holder_dni(obj)
        if not holder_dni:
            return False
        return dni == holder_dni

    def get_is_payer(self, obj):
        """`true` si el `dni` de la query coincideix amb el titular del compte
        de domiciliació (normalitzat). Sense `dni` a la query la clau
        s'elimina del resultat."""
        dni = self._request_dni()
        if not dni:
            return False
        iban_dni = self._iban_holder_dni(self._iban(obj))
        if not iban_dni:
            return False
        return dni == iban_dni

    def get_holder_address(self, obj):
        holder = obj.holder
        if not holder:
            return None
        billing_address = (
            PersonAddress.objects.filter(person=holder, is_billing=True)
            .select_related("address")
            .first()
        )
        if billing_address and billing_address.address:
            return str(billing_address.address)
        return None

    def get_iban(self, obj):
        iban = self._iban(obj)
        iban_number = iban.iban if iban else None
        if not iban_number:
            return ""
        if self.get_is_account_holder(obj):
            return iban_number
        first_part = iban_number[:8]
        last_part = iban_number[-8:]
        masked_middle = "*" * (len(iban_number) - 16)
        return f"{first_part}{masked_middle}{last_part}"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not self._request_dni():
            data.pop("is_account_holder", None)
            data.pop("is_holder", None)
            data.pop("is_payer", None)
        return data


class ContractByNicSerializer(ContractFullDetailSerializer):
    """Detalle del contrato localizado por NIC: `ContractFullDetail` + la clave
    explícita `contract_token`, el identificador que la frontend necesita para
    el resto de flujos (`?contract_token=`). Corresponde al esquema `ContractByNic`."""

    contract_token = serializers.CharField(source="token", read_only=True)

    class Meta(ContractFullDetailSerializer.Meta):
        fields = ContractFullDetailSerializer.Meta.fields + ["contract_token"]


class InvoiceFullDetailSerializer(
    OVPaymentTypeMixin, OVInvoiceReturnMixin, serializers.ModelSerializer
):
    """Detalle completo de una factura definitiva. Corresponde al esquema
    `InvoiceFullDetail` del documento OpenAPI (`GET /ov/invoice/{token}/detail/`)."""

    contract_number = serializers.CharField(source="contract.token", read_only=True)
    invoice_token = serializers.CharField(source="token", read_only=True)
    invoice_number = serializers.CharField(source="serie_final", read_only=True)
    invoice_date = serializers.DateField(source="issue_date", read_only=True)
    invoice_status = serializers.CharField(source="status.name", read_only=True)
    status = serializers.SerializerMethodField()
    due_date = serializers.DateField(read_only=True, allow_null=True)
    invoice_amount = serializers.FloatField(source="left_to_pay", read_only=True)
    total_amount = serializers.FloatField(source="total_final", read_only=True)
    subtotal_amount = serializers.FloatField(source="subtotal_final", read_only=True)
    payment_method = serializers.CharField(source="payment_type_final", read_only=True, allow_null=True)
    payment_type = serializers.SerializerMethodField()
    pdf_available = serializers.SerializerMethodField()
    is_returned = serializers.SerializerMethodField()
    last_return = serializers.SerializerMethodField()
    billing_period = serializers.SerializerMethodField()
    dwelling_code = serializers.SerializerMethodField()
    tax_address = serializers.SerializerMethodField()
    direct_debit_account = serializers.SerializerMethodField()
    tariffs = serializers.SerializerMethodField()
    fiscal_breakdown = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = [
            "contract_number",
            "invoice_token",
            "invoice_number",
            "invoice_date",
            "invoice_status",
            "due_date",
            "invoice_amount",
            "total_amount",
            "subtotal_amount",
            "payment_method",
            "payment_type",
            "pdf_available",
            "billing_period",
            "dwelling_code",
            "tax_address",
            "direct_debit_account",
            "tariffs",
            "fiscal_breakdown",
            "status",
            "is_returned",
            "last_return",
        ]

    def get_status(self, obj):
        """Estat de la factura com a objecte `{token, name}`; `null` si la
        factura no té estat. S'afegeix al costat de `invoice_status`, que es
        manté per compatibilitat."""
        if not obj.status:
            return None
        return {"token": obj.status.token, "name": obj.status.name}

    def _direct_debit_token(self):
        cfg = ConfigProject.objects.filter(token="direct_debit_token").first()
        return cfg.value if cfg and cfg.value else "DIRECT_DEBIT"

    def get_pdf_available(self, obj):
        date_str = ConfigProject.objects.filter(token="ov_pdf_from").first()
        if not date_str or not date_str.value:
            return True
        pdf_from_date = parse_date(date_str.value)
        if obj.issue_date and pdf_from_date and obj.issue_date < pdf_from_date:
            return False
        return True

    @staticmethod
    def _billed_days(obj):
        """Dies naturals facturats: suma, per cada lectura de la factura, dels
        dies entre la lectura anterior i la lectura (un canvi de comptador
        parteix el període en trams consecutius). `None` si la factura no té
        lectures amb lectura anterior (quotes fixes, càrrecs puntuals)."""
        total = None
        for reading in obj.readings.all():
            previous = reading.previous_reading
            if (
                reading.is_control
                or reading.reading_date is None
                or previous is None
                or previous.reading_date is None
            ):
                continue
            days = (reading.reading_date - previous.reading_date).days
            if days > 0:
                total = (total or 0) + days
        return total

    def get_billing_period(self, obj):
        """`year`/`month` corresponen a la data d'emissió (`issue_date`);
        `days` són els dies facturats entre lectures (`null` sense lectures)."""
        issue_date = obj.issue_date
        return {
            "year": issue_date.year if issue_date else None,
            "month": issue_date.month if issue_date else None,
            "days": self._billed_days(obj),
        }

    def get_dwelling_code(self, obj):
        return None

    def get_tax_address(self, obj):
        if obj.payment_type_token_final != self._direct_debit_token():
            return None
        is_anonymized = bool(
            obj.payer_token_final
            and obj.customer_token_final
            and obj.payer_token_final != obj.customer_token_final
        )
        payload = {
            "is_anonymized": is_anonymized,
            "postal_code": obj.postal_code_final or "",
            "city": obj.city_final or "",
            "province": obj.province_final,
            "country": obj.country_final,
        }
        if not is_anonymized:
            payload["address"] = obj.address_final
        return payload

    @staticmethod
    def _holder_nif(person_bank):
        """NIF normalitzat del titular d'un `PersonBank` (el propi `dni` o, si
        no n'hi ha, el de la persona vinculada); `""` si no se'n coneix cap."""
        nif = person_bank.dni or (person_bank.person.token if person_bank.person else None)
        return str(nif or "").strip().upper()

    def _resolve_account_holder(self, obj, iban):
        """`PersonBank` titular de l'IBAN de la factura, o `None` si no es pot
        determinar sense ambigüitat. Una sola consulta (com a molt)."""
        payment = obj.contract.payment if obj.contract else None
        current = payment.IBAN if payment else None
        # 1) El compte actual del contracte, si encara és el de la factura.
        if current and normalize_iban(current.iban) == iban:
            return current
        # 2) Comptes amb el mateix IBAN (ignorant espais i majúscules).
        candidates = list(
            PersonBank.objects.annotate(
                iban_normalized=Upper(Replace("iban", Value(" "), Value("")))
            )
            .filter(iban_normalized=iban)
            .select_related("person")
            .order_by("id")
        )
        if not candidates:
            return None
        # 3) IBAN compartit per diversos NIF: el del titular del contracte o el
        # de la persona/client de la factura.
        wanted = {
            str(nif).strip().upper()
            for nif in (
                obj.contract.holder.token if obj.contract and obj.contract.holder else None,
                obj.customer_token_final,
            )
            if nif
        }
        for candidate in candidates:
            if self._holder_nif(candidate) in wanted:
                return candidate
        # 4) Sense coincidència: només es resol si tots els candidats són d'un
        # mateix NIF.
        if len({self._holder_nif(c) for c in candidates}) == 1:
            return candidates[0]
        return None

    def get_direct_debit_account(self, obj):
        """Compte de cobrament de AQUESTA factura (no l'actual del contracte):
        `{iban, nombre, dni}`. `null` si la factura no és domiciliada o no té
        IBAN. El titular surt del pagador de la factura o, si no n'hi ha (factures
        migrades), del `PersonBank` amb el mateix IBAN. El NIF s'emmascara quan és
        diferent del de la persona de la factura."""
        if obj.payment_type_token_final != self._direct_debit_token():
            return None
        iban = normalize_iban(obj.payment_bank_final)
        if not iban:
            return None

        nombre = None
        nif = None
        if obj.payer_final or obj.payer_token_final:
            nombre = obj.payer_final or None
            nif = (obj.payer_token_final or "").strip().upper() or None
        else:
            holder = self._resolve_account_holder(obj, iban)
            if holder is not None:
                data = ContractDebitHolderOVSerializer(holder).data
                nombre = data["nombre"]
                nif = str(data["dni"] or "").strip().upper() or None

        if nif and nif != (obj.customer_token_final or "").strip().upper():
            nif = mask_dni(nif)
        return {"iban": mask_iban(iban), "nombre": nombre, "dni": nif}

    def get_tariffs(self, obj):
        tariffs = []
        line_items = obj.line_items.select_related(
            "price_rate__billing_range_active__publication", "company"
        ).order_by("custom_order", "id")
        for line in line_items:
            publication = None
            price_rate = line.price_rate
            if price_rate and price_rate.billing_range_active:
                publication = price_rate.billing_range_active.publication
            normativa = None
            if publication:
                normativa = {
                    "reference": publication.reference or "",
                    "name": publication.name,
                }
            tariffs.append(
                {
                    "name": line.price_rate_name or line.name,
                    "description": line.description,
                    "units": line.units,
                    "unit_price": line.price,
                    "tax_percent": line.tax_percent,
                    "total": float(line.total),
                    "normativa": normativa,
                }
            )
        return tariffs

    def get_fiscal_breakdown(self, obj):
        totals = {}
        line_items = obj.line_items.select_related(
            "company", "price_rate__product__company"
        ).all()
        for line in line_items:
            company = None
            if line.company and line.company.name:
                company = line.company.name
            elif (
                line.price_rate
                and line.price_rate.product
                and line.price_rate.product.company
                and line.price_rate.product.company.name
            ):
                company = line.price_rate.product.company.name
            if not company:
                continue
            totals[company] = totals.get(company, 0.0) + float(line.total)
        return [
            {"organization": org, "amount": round(amount, 2)}
            for org, amount in sorted(totals.items())
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if data.get("tax_address") is None:
            data.pop("tax_address", None)
        return data


class MeterDetailSerializer(serializers.ModelSerializer):
    """Detalle del contador de un contrato. Corresponde al esquema `MeterDetail`
    del documento OpenAPI (`GET /ov/meter/{token}/`). El `token` de la ruta es el
    del contrato; los cinco campos se resuelven desde `supply_point_default.meter`
    y devuelven `None` si no hay punto de suministro por defecto ni contador."""

    meter_serial_number = serializers.SerializerMethodField()
    meter_caliber = serializers.SerializerMethodField()
    digits = serializers.SerializerMethodField()
    manufacture_year = serializers.SerializerMethodField()
    installation_date = serializers.SerializerMethodField()

    class Meta:
        model = Contract
        fields = [
            "meter_serial_number",
            "meter_caliber",
            "digits",
            "manufacture_year",
            "installation_date",
        ]

    @staticmethod
    def _meter(obj):
        supply_point = obj.supply_point_default
        return supply_point.meter if supply_point else None

    def get_meter_serial_number(self, obj):
        meter = self._meter(obj)
        return meter.code if meter else None

    def get_meter_caliber(self, obj):
        meter = self._meter(obj)
        if not meter or not meter.caliber:
            return None
        return meter.caliber.name

    def get_digits(self, obj):
        meter = self._meter(obj)
        return meter.digits if meter else None

    def get_manufacture_year(self, obj):
        meter = self._meter(obj)
        return meter.manufacturing_year if meter else None

    def get_installation_date(self, obj):
        meter = self._meter(obj)
        return meter.installation_at if meter else None


def _hf_quarter(month):
    """T1=gen-mar, T2=abr-jun, T3=jul-set, T4=oct-des."""
    if not month:
        return None
    return min(4, max(1, (int(month) - 1) // 3 + 1))


class ConsumptionHistoryItemSerializer(serializers.ModelSerializer):
    """Correspon a l'esquema `ConsumptionHistoryItem` de l'OpenAPI
    (`GET /ov/consumptions/`). El `period` s'obté del `billing_period` de la
    factura vinculada quan n'hi ha i, si no, del trimestre natural de la
    `reading_date` (nomenclatura HF `{any}-{q}T`)."""

    period = serializers.SerializerMethodField()
    reading = serializers.SerializerMethodField()
    consumption = serializers.FloatField(source="real_consumption", read_only=True, allow_null=True)
    reading_date = serializers.DateField(read_only=True, allow_null=True)
    is_estimated = serializers.BooleanField(read_only=True)
    previous_reading = serializers.SerializerMethodField()

    class Meta:
        model = Reading
        fields = [
            "id",
            "period",
            "reading",
            "previous_reading",
            "consumption",
            "reading_date",
            "is_estimated",
        ]

    def get_period(self, obj):
        # 1) invocada: invoice billing_period_year/month -> "{year}-{q}T"
        for inv in obj.invoices.all():
            if inv.billing_period_year and inv.billing_period_month:
                q = _hf_quarter(inv.billing_period_month)
                if q:
                    return f"{inv.billing_period_year}-{q}T"
        # 2) fallback: reading_date -> "{year}-{q}T"
        if obj.reading_date:
            q = _hf_quarter(obj.reading_date.month)
            if q:
                return f"{obj.reading_date.year}-{q}T"
        return None

    def get_reading(self, obj):
        value = get_displayed_reading_value(obj, _displayed_values_cache(self))
        return float(value) if value is not None else None

    def get_previous_reading(self, obj):
        if not obj.previous_reading or obj.previous_reading.reading_value is None:
            return None
        value = get_displayed_reading_value(
            obj.previous_reading, _displayed_values_cache(self)
        )
        return float(value) if value is not None else None


class ConsumptionDownloadRequestSerializer(serializers.Serializer):
    """Cuerpo JSON de `POST /ov/consumptions/download/`. Corresponde al esquema
    `ConsumptionDownloadRequest` del documento OpenAPI."""

    contract_token = serializers.CharField(required=True)
    # Opcional: només les lectures facturades a aquesta persona (titular o
    # pagadora). Buit o nul, com si no hi fos.
    dni = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        validators=[reject_ov_blocked_dni],
    )
    reading_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True
    )
    date_from = serializers.DateField(required=False, allow_null=True)
    date_to = serializers.DateField(required=False, allow_null=True)
    format = serializers.ChoiceField(
        choices=[("pdf", "pdf"), ("csv", "csv"), ("zip", "zip")],
        required=False,
        default="pdf",
    )

    def validate(self, data):
        date_from = data.get("date_from")
        date_to = data.get("date_to")
        if date_from and date_to and date_from > date_to:
            raise serializers.ValidationError(
                {"date_from": "La fecha de inicio no puede ser posterior a la final"}
            )
        return data


class BillingPeriodItemSerializer(serializers.Serializer):
    """Elemento del listado de periodos de facturación disponibles para el
    contrato (`GET /ov/billing-periods/`). Los ciclos de facturación los define
    el facturador del contrato (`period_type` + `initial_month`) y el frontal
    no puede hardcodearlos. Corresponde al esquema `BillingPeriodItem` del
    documento OpenAPI."""

    year = serializers.IntegerField()
    period_code = serializers.CharField()
    months_label = serializers.CharField()
    month_from = serializers.IntegerField()
    year_from = serializers.IntegerField()
    month_to = serializers.IntegerField()
    year_to = serializers.IntegerField()
    is_current = serializers.BooleanField()


class SignedContractUploadSerializer(serializers.Serializer):
    """Valida la pujada del contracte signat d'una sol·licitud d'alta
    (multipart/form-data, camp `file`): només PDF (extensió i capçalera
    `%PDF-`) i fins a `OV_SIGNED_CONTRACT_MAX_BYTES`."""

    file = serializers.FileField(required=True, allow_empty_file=False)

    def validate_file(self, value):
        max_bytes = settings.OV_SIGNED_CONTRACT_MAX_BYTES
        if value.size > max_bytes:
            raise serializers.ValidationError(
                f"File too large. Maximum size is {max_bytes // (1024 * 1024)} MB."
            )
        name = str(value.name or "").lower()
        value.seek(0)
        header = value.read(5)
        value.seek(0)
        if not name.endswith(".pdf") or header != b"%PDF-":
            raise serializers.ValidationError(
                "Invalid file type. Only PDF files are allowed."
            )
        return value


SEPA_MAX_BYTES = 5 * 1024 * 1024


def _config_value(token):
    """Valor d'un ConfigProject, o None si no existeix (no ha de provocar un 500)."""
    return ConfigProject.objects.filter(token=token).values_list("value", flat=True).first()

# extensió -> inicis possibles del contingut (magic bytes)
_SEPA_SIGNATURES = {
    ".pdf": (b"%PDF-",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".gif": (b"GIF87a", b"GIF89a"),
    ".bmp": (b"BM",),
    ".tif": (b"II*\x00", b"MM\x00*"),
    ".tiff": (b"II*\x00", b"MM\x00*"),
    ".webp": (b"RIFF",),
}


def _sepa_content_matches(name, head):
    """El contingut ha de ser el que diu l'extensió (no només el nom del fitxer)."""
    extension = "." + name.rsplit(".", 1)[-1] if "." in name else ""
    if extension == ".heic":
        return head[4:8] == b"ftyp"
    if extension == ".webp" and head[8:12] != b"WEBP":
        return False
    signatures = _SEPA_SIGNATURES.get(extension)
    return bool(signatures) and any(head.startswith(signature) for signature in signatures)


class SepaDocumentUploadSerializer(serializers.Serializer):
    """Valida el upload del mandato SEPA firmado (multipart/form-data):
    el documento (`sepa`) y el IBAN de la cuenta de domiciliación (`iban`)."""

    sepa = serializers.FileField(required=True)
    iban = serializers.CharField(required=True)
    holder_dni = serializers.CharField(required=False, allow_blank=True, max_length=50)

    def validate_iban(self, value):
        # Limpia espacios (en blanco por agrupación) y normaliza a mayúsculas
        return "".join(value.split()).upper()

    def validate_sepa(self, value):
        if not value:
            raise serializers.ValidationError("File is required")
        name = str(value.name or "").lower()
        if not (
            name.endswith(".pdf")
            or name.endswith((".jpg", ".jpeg", ".png", ".gif", ".tif", ".tiff", ".bmp", ".webp", ".heic"))
        ):
            raise serializers.ValidationError(
                "Invalid file type. Only PDF or image files are allowed."
            )
        if value.size > SEPA_MAX_BYTES:
            raise serializers.ValidationError(
                f"The file is too large (maximum {SEPA_MAX_BYTES // (1024 * 1024)} MB)."
            )
        head = value.read(16)
        value.seek(0)
        if not _sepa_content_matches(name, head):
            raise serializers.ValidationError(
                "The file content does not match its extension."
            )
        return value


class CancelDirectDebitSerializer(serializers.Serializer):
    """Valida la sol·licitud de cancel·lació de domiciliació (revocació
    del mandat SEPA i canvi de la forma de pagament del contracte).

    - `period`: període de facturació des del qual s'aplica la cancel·lació
      (p. ex. "2026-3T").
    - `role`: rol de qui sol·licita (p. ex. "TITULAR", "PAGADOR").
    - `new_payment_type`: token del nou tipus de pagament demanat; opcional.
      Si falta, es fa servir el tipus per defecte `BANK_TRANSFER`.
    """

    period = serializers.CharField(required=True)
    role = serializers.CharField(required=True)
    new_payment_type = serializers.CharField(required=False)
    holder_dni = serializers.CharField(required=False, allow_blank=True, max_length=50)


class ContactDataOVSerializer(BillingDataOVSerializer):
    """Extén `BillingDataOVSerializer` (configuración del perfil) amb
    l'adreça postal del titular del contracte (`holder_address`)."""

    holder_address = serializers.SerializerMethodField()

    class Meta:
        model = Contract
        fields = BillingDataOVSerializer.Meta.fields + ["holder_address"]

    def get_holder_address(self, obj):
        holder = obj.holder
        if not holder:
            return None
        billing_address = (
            PersonAddress.objects.filter(person=holder, is_billing=True)
            .select_related("address")
            .first()
        )
        if billing_address and billing_address.address:
            return str(billing_address.address)
        return None


class BatchInvoiceDownloadSerializer(serializers.Serializer):
    """Tokens de les factures a descarregar en el ZIP. Els buits es rebutgen
    (`allow_empty=False`) i es desduplicen preservant l'ordre de la petició
    per no generar noms d'entrada duplicats dins de l'arxiu."""

    invoice_tokens = serializers.ListField(
        child=serializers.CharField(), allow_empty=False
    )

    def validate_invoice_tokens(self, value):
        seen = set()
        deduped = []
        for token in value:
            if token not in seen:
                seen.add(token)
                deduped.append(token)
        return deduped


class ContractStatusDictionarySerializer(serializers.ModelSerializer):
    """Entrada del diccionari d'estats de contracte.

    Només `token` i `name`: l'ordre el fixa la vista per `position` i el
    consumidor mapeja els estils pel `token`, sense camps d'UI.
    """

    class Meta:
        model = ContractStatus
        fields = ("token", "name")


class PaymentTypeDictionarySerializer(serializers.ModelSerializer):
    """Entrada del diccionari de formes de pagament (`token`, `name`)."""

    class Meta:
        model = PaymentType
        fields = ("token", "name")


class InvoiceStatusDictionarySerializer(serializers.ModelSerializer):
    """Entrada del diccionari d'estats de factura (`token`, `name`)."""

    class Meta:
        model = InvoiceStatus
        fields = ("token", "name")


class ContractTerminationTypeDictionarySerializer(serializers.ModelSerializer):
    """Entrada del diccionari de tipus de baixa (`token`, `name`,
    `is_default`).

    `is_default` no és el camp del model: només és cert per al tipus que
    aplica la baixa quan no s'envia `reason_token` (la vista el passa a
    `context["default_pk"]`).
    """

    is_default = serializers.SerializerMethodField()

    class Meta:
        model = ContractTerminationType
        fields = ("token", "name", "is_default")

    def get_is_default(self, instance):
        """Return whether this is the type used when reason_token is omitted."""
        default_pk = self.context.get("default_pk")
        return default_pk is not None and instance.pk == default_pk


class PriceRateDictionarySerializer(serializers.ModelSerializer):
    """Entrada de tarifa dins el diccionari de tipus de sol·licitud
    (`token`, `name`).

    `name` es resol igual que als tràmits: si el de la tarifa és genèric
    ("GENERAL") o buit, s'usa el del producte associat. La vista ha de fer
    `select_related("product")` per evitar consultes per tarifa.
    """

    name = serializers.SerializerMethodField()

    def get_name(self, instance):
        """Return the tariff name, falling back to its product name for blank or
        case-insensitive "GENERAL" names; retain the original if no product exists."""
        return ProcedureTariffDictionarySerializer._resolved_name(instance)

    class Meta:
        model = PriceRate
        fields = ("token", "name")


class PricedPriceRateDictionarySerializer(PriceRateDictionarySerializer):
    """Tarifa del diccionari de tipus de sol·licitud amb el seu cost
    (`token`, `name`, `type_price`, `price`).

    `type_price` i `price` es calculen igual que a
    `/ov/dictionary/procedure-tariffs/` (suma dels components fixos, sense
    impostos). La vista ha de precarregar el període actiu i els seus
    conceptes per no fer consultes per tarifa.
    """

    def to_representation(self, instance):
        data = super().to_representation(instance)
        cost = ProcedureTariffDictionarySerializer(instance).data
        data["type_price"] = cost["type_price"]
        data["price"] = cost["price"]
        return data


def _tariffs_total_price(tariffs):
    """Suma dels preus d'un grup de tarifes ja serialitzades.

    `0` si el grup és buit; `None` si alguna tarifa no té preu fix (va per
    trams o no té cap concepte fix), perquè el total no es pot saber sense
    les dades del punt de subministrament.
    """
    total = 0
    for tariff in tariffs:
        if tariff["type_price"] != "fixed" or tariff["price"] is None:
            return None
        total += tariff["price"]
    return round(total, 2)


class ContractRequestTypeDictionarySerializer(serializers.ModelSerializer):
    """Entrada del diccionari de tipus de sol·licitud de contracte.

    Les llistes de tarifes llegeixen els atributs `active_*` que la vista
    precarrega amb `Prefetch(to_attr=...)` (només tarifes actives), de manera
    que no hi ha consultes addicionals per tipus. Les tarifes de contractació
    i de canvi de nom porten el seu cost i el paquet en suma el total
    (`registration_price`, `change_of_name_price`); les d'aigua són
    periòdiques i no en porten.
    """

    registration_tariffs = PricedPriceRateDictionarySerializer(
        source="active_registration_tariffs", many=True, read_only=True
    )
    water_tariffs = PriceRateDictionarySerializer(
        source="active_water_tariffs", many=True, read_only=True
    )
    change_of_name_tariffs = PricedPriceRateDictionarySerializer(
        source="active_change_of_name_tariffs", many=True, read_only=True
    )

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["registration_price"] = _tariffs_total_price(
            data["registration_tariffs"]
        )
        data["change_of_name_price"] = _tariffs_total_price(
            data["change_of_name_tariffs"]
        )
        return data

    class Meta:
        model = ContractRequestType
        fields = (
            "token",
            "name",
            "has_persons",
            "registration_tariffs",
            "water_tariffs",
            "change_of_name_tariffs",
        )


class PackagePriceRateSerializer(PricedPriceRateDictionarySerializer):
    """Tarifa d'un paquet de `/ov/addresses/`: com la del diccionari, però el
    `name` és el que mostra la pantalla de paquets del frontend: producte,
    " - " i nom de la tarifa tal com està desat (sense substituir "GENERAL").
    Sense producte, només el nom de la tarifa. Usa el `select_related` del
    producte que ja fa la precàrrega de la vista."""

    def get_name(self, instance):
        product_name = instance.product.name if instance.product else None
        if product_name:
            return f"{product_name} - {instance.name or ''}"
        return instance.name or ""


class ProcedurePackageSerializer(ContractRequestTypeDictionarySerializer):
    """Paquet d'alta d'un punt a `/ov/addresses/`: només `token`, `name`,
    `has_persons` i les tarifes i el preu d'alta; sense les de canvi de nom
    (`change_of_name_*`) ni `water_tariffs`, que ja són a `current_tariffs`."""

    registration_tariffs = PackagePriceRateSerializer(
        source="active_registration_tariffs", many=True, read_only=True
    )

    class Meta(ContractRequestTypeDictionarySerializer.Meta):
        fields = (
            "token",
            "name",
            "has_persons",
            "registration_tariffs",
        )

    def to_representation(self, instance):
        # Sense `change_of_name_*`: es salta el càlcul del pare, que els espera
        data = serializers.ModelSerializer.to_representation(self, instance)
        data["registration_price"] = _tariffs_total_price(
            data["registration_tariffs"]
        )
        return data


class ProcedureChangeOfNamePackageSerializer(ContractRequestTypeDictionarySerializer):
    """Paquet de canvi de titular d'un punt a `/ov/addresses/`: només
    `token`, `name`, `has_persons` i les tarifes i el preu de canvi de nom;
    sense les d'alta (`registration_*`) ni `water_tariffs`."""

    change_of_name_tariffs = PackagePriceRateSerializer(
        source="active_change_of_name_tariffs", many=True, read_only=True
    )

    class Meta(ContractRequestTypeDictionarySerializer.Meta):
        fields = (
            "token",
            "name",
            "has_persons",
            "change_of_name_tariffs",
        )

    def to_representation(self, instance):
        # Sense `registration_*`: es salta el càlcul del pare, que els espera
        data = serializers.ModelSerializer.to_representation(self, instance)
        data["change_of_name_price"] = _tariffs_total_price(
            data["change_of_name_tariffs"]
        )
        return data


class ProcedureTariffDictionarySerializer(serializers.Serializer):
    """Tarifa de tràmit amb el seu cost (fix o variable per calibre).

    `type_price` és `variable` si algun component de la tarifa es tarifa per
    trams (`price_interval` o `price_variable`); `price` és la suma dels
    components fixos i `price_table` la taula del primer component variable
    (es prioritza `price_interval`). `components` exposa el desglossament
    complet de les línies de la tarifa. Els imports són unitaris i sense
    impostos, igual que a la facturació.
    """

    token = serializers.CharField()
    name = serializers.CharField(allow_null=True)
    type_price = serializers.CharField()
    price = serializers.FloatField(allow_null=True)
    price_table = serializers.DictField(allow_null=True)
    components = serializers.ListField(child=serializers.DictField())

    def to_representation(self, instance):
        billing_range = instance.billing_range_active
        if not billing_range:
            # Períodes actius precarregats per la vista (més recent primer);
            # si no hi són, es consulten.
            prefetched = getattr(instance, "active_billing_ranges", None)
            if prefetched is not None:
                billing_range = prefetched[0] if prefetched else None
            else:
                billing_range = (
                    instance.billing_ranges.filter(is_active=True)
                    .order_by("-start")
                    .first()
                )

        components = []
        if billing_range:
            line_item_types = [
                line_item_type
                for line_item_type in billing_range.line_item_types.all()
                if line_item_type.is_active
            ]
            components = [
                _procedure_tariff_component(line_item_type)
                for line_item_type in line_item_types
            ]

        variable_components = [
            component
            for component in components
            if component["type_price"] == "variable"
        ]
        fixed_prices = [
            component["price"]
            for component in components
            if component["type_price"] == "fixed"
            and component["price"] is not None
        ]

        price_table = None
        if variable_components:
            price_table = next(
                (
                    component["price_table"]
                    for component in variable_components
                    if component["price_table"]["source"] == "price_interval"
                ),
                variable_components[0]["price_table"],
            )["data"]

        return {
            "token": instance.token,
            "name": self._resolved_name(instance),
            "type_price": "variable" if variable_components else "fixed",
            "price": round(sum(fixed_prices), 2) if fixed_prices else None,
            "price_table": price_table,
            "components": [
                {
                    "token": component["token"],
                    "name": component["name"],
                    "type_price": component["type_price"],
                    "price": component["price"],
                    "price_table": component["price_table"]["data"]
                    if component["price_table"]
                    else None,
                }
                for component in components
            ],
        }

    @staticmethod
    def _resolved_name(instance):
        """`name` del tràmit: si el de la tarifa és genènic ("GENERAL"),
        buit o només espais, es resol el del producte associat (p. ex.
        "DCHOS.ACOMETIDA...", "CONTADOR - ALTA PUNTO SUMINISTRO"); si no, es
        manté el de la tarifa."""
        name = instance.name
        if name and name.strip() and name.strip().upper() != "GENERAL":
            return name
        product = instance.product
        return product.name if product else name


def _procedure_tariff_stretches(interval, related_name):
    stretches = sorted(
        getattr(interval, related_name).all(),
        key=lambda stretch: stretch.stretch if stretch.stretch is not None else 0,
    )
    return {
        "units": interval.units,
        "stretches": [
            {
                "name": stretch.name_stretch,
                "min": stretch.stretch,
                "max": stretch.end_stretch,
                "price": stretch.price,
                "proportional_price": stretch.proportional_price,
            }
            for stretch in stretches
        ],
    }


def _procedure_tariff_component(line_item_type):
    price_table = None
    if line_item_type.price_interval:
        price_table = {
            "source": "price_interval",
            "data": _procedure_tariff_stretches(
                line_item_type.price_interval, "price_interval_stretches"
            ),
        }
    elif line_item_type.price_variable:
        price_table = {
            "source": "price_variable",
            "data": _procedure_tariff_stretches(
                line_item_type.price_variable,
                "price_variable_interval_stretches",
            ),
        }

    price = line_item_type.price
    if price is None:
        price = line_item_type.proportional_price

    return {
        "token": line_item_type.token,
        "name": line_item_type.name,
        "type_price": "variable" if price_table else "fixed",
        "price": price if price_table is None else None,
        "price_table": price_table,
    }


class PropertyItemSerializer(serializers.Serializer):
    """Adreça d'una propietat per a l'autocompletat del frontal OV.

    Retorna el `token` de la propietat i l'adreça completa ja formatada
    (`carrer, número, codi postal ciutat`), juntament amb els seus camps
    atòmics.
    """

    token = serializers.CharField()
    address = serializers.SerializerMethodField()
    street_type = serializers.SerializerMethodField()
    street_name = serializers.SerializerMethodField()
    street_number = serializers.SerializerMethodField()
    postal_code = serializers.SerializerMethodField()
    city = serializers.SerializerMethodField()

    def get_address(self, obj):
        return _property_address(obj)

    def get_street_type(self, obj):
        return (
            obj.address_street.type.abbreviation
            if obj.address_street and obj.address_street.type
            else None
        )

    def get_street_name(self, obj):
        return obj.address_street.name if obj.address_street else None

    def get_street_number(self, obj):
        return (
            obj.address_street_number.number
            if obj.address_street_number
            else None
        )

    def get_postal_code(self, obj):
        return (
            obj.address_postal_code.code
            if obj.address_postal_code
            else None
        )

    def get_city(self, obj):
        return obj.address_city.name if obj.address_city else None


def _supply_point_address_text(address):
    """Adreça formatada (`Address.__str__`) sense perdre el sufix del número.

    Els números de tipus «N» (o sense tipus) i «S/N» no mostren el sufix, i
    llavors «21» i «21A» (o els portals i escales guardats com a sufix) es
    veuen iguals. Aquí es formaten com els de tipus «S» (`21-A`, `S/N-A`)
    sobre una còpia en memòria, sense tocar ni desar l'adreça.
    """
    number = address.street_number
    number_type = number.number_type.type if number and number.number_type else None
    if not number or not number.number_suffix or number_type not in (None, "N", "SN"):
        return str(address)
    number_copy = copy.copy(number)
    number_copy.number_type = StreetNumberType(type="S")
    if number_type == "SN":
        # El tipus «S» sense número mostra només el sufix
        number_copy.number = None
        number_copy.number_suffix = f"S/N-{number.number_suffix}"
    address_copy = copy.copy(address)
    address_copy.street_number = number_copy
    return str(address_copy)


_NO_PROCEDURE_INFO = {
    "current_tariffs": [],
    "change_of_name_procedure_types": [],
    "reconnection_procedure_type": None,
    "registration_procedure_type": None,
}


class SupplyPointAddressItemSerializer(serializers.Serializer):
    """Adreça d'un punt de subministrament per a l'autocompletat de l'OV.

    Retorna l'adreça completa formatada (amb el sufix del número, escala, pis
    i porta), els seus camps atòmics i els punts que la fan servir, amb el
    token del punt i el de la seva finca (els que demanen els tràmits). La
    vista hi deixa els punts a `grouped_supply_points`.
    """

    address = serializers.SerializerMethodField()
    street_type = serializers.SerializerMethodField()
    street_name = serializers.SerializerMethodField()
    street_number = serializers.SerializerMethodField()
    street_number_suffix = serializers.SerializerMethodField()
    stair = serializers.CharField(allow_null=True)
    building = serializers.CharField(allow_null=True)
    floor = serializers.CharField(allow_null=True)
    door = serializers.CharField(allow_null=True)
    address_extra = serializers.CharField(allow_null=True)
    postal_code = serializers.CharField(allow_null=True)
    city = serializers.SerializerMethodField()
    supply_points = serializers.SerializerMethodField()

    def get_address(self, obj):
        return _supply_point_address_text(obj)

    def get_street_type(self, obj):
        return (
            obj.street.type.abbreviation
            if obj.street and obj.street.type
            else None
        )

    def get_street_name(self, obj):
        return obj.street.name if obj.street else None

    def get_street_number(self, obj):
        number = obj.street_number
        if not number:
            return None
        # Un S/N no mostra el número (i l'agrupació no el té en compte)
        if number.number_type and number.number_type.type == "SN":
            return None
        return number.number

    def get_street_number_suffix(self, obj):
        return (obj.street_number.number_suffix or None) if obj.street_number else None

    def get_city(self, obj):
        return obj.city.name if obj.city else obj.city_name

    def get_supply_points(self, obj):
        return [
            {
                "token": supply_point.token,
                "property_token": (
                    supply_point.property.token
                    if supply_point.property
                    else None
                ),
                "type": (
                    {
                        "token": supply_point.type.token,
                        "name": supply_point.type.name,
                    }
                    if supply_point.type
                    else None
                ),
                **getattr(supply_point, "procedure_info", _NO_PROCEDURE_INFO),
            }
            for supply_point in getattr(obj, "grouped_supply_points", [])
        ]


def _property_address(property):
    parts = []
    if property.address_street:
        parts.append(str(property.address_street))
    if property.address_street_number:
        parts.append(str(property.address_street_number))

    location = " ".join(
        part
        for part in (
            str(property.address_postal_code)
            if property.address_postal_code
            else "",
            str(property.address_city) if property.address_city else "",
        )
        if part
    )
    if location:
        parts.append(location)
    return ", ".join(parts)


class PersonSummarySerializer(serializers.ModelSerializer):
    """Dades bàsiques de la persona identificada pel DNI."""

    class Meta:
        model = Person
        fields = ["token", "name", "surname", "is_juridic"]


class PersonPhoneSerializer(serializers.ModelSerializer):
    """Telèfon d'un `PersonContact` (pot incloure's també a la llista d'emails
    si la mateixa fila té els dos valors)."""

    class Meta:
        model = PersonContact
        fields = ["token", "phone", "role", "is_default", "is_active"]


class PersonEmailSerializer(serializers.ModelSerializer):
    """Correu electrònic d'un `PersonContact`."""

    class Meta:
        model = PersonContact
        fields = ["token", "email", "role", "is_default", "is_active"]


class PersonAddressItemSerializer(serializers.ModelSerializer):
    """Adreça d'una persona amb la línia ja formatada i els camps clau per
    emplenar formularis; `address` és `null` si la fila no té adreça."""

    address = serializers.SerializerMethodField()
    street = serializers.SerializerMethodField()
    street_number = serializers.SerializerMethodField()
    postal_code = serializers.SerializerMethodField()
    city = serializers.SerializerMethodField()
    floor = serializers.SerializerMethodField()
    door = serializers.SerializerMethodField()
    stair = serializers.SerializerMethodField()
    building = serializers.SerializerMethodField()

    class Meta:
        model = PersonAddress
        fields = [
            "token",
            "address",
            "street",
            "street_number",
            "postal_code",
            "city",
            "floor",
            "door",
            "stair",
            "building",
            "attention_to",
            "is_billing",
            "is_active",
        ]

    def get_address(self, obj):
        return str(obj.address) if obj.address else None

    def get_street(self, obj):
        if not obj.address or not obj.address.street:
            return None
        return str(obj.address.street)

    def get_street_number(self, obj):
        if not obj.address or not obj.address.street_number:
            return None
        return str(obj.address.street_number)

    def get_postal_code(self, obj):
        return obj.address.postal_code if obj.address else None

    def get_city(self, obj):
        if not obj.address:
            return None
        if obj.address.city:
            return str(obj.address.city)
        return obj.address.city_name

    def get_floor(self, obj):
        return obj.address.floor if obj.address else None

    def get_door(self, obj):
        return obj.address.door if obj.address else None

    def get_stair(self, obj):
        return obj.address.stair if obj.address else None

    def get_building(self, obj):
        return obj.address.building if obj.address else None


class PersonDataSerializer(serializers.Serializer):
    """Dades de contacte d'una persona: telèfons, correus i adreces.

    Els telèfons i els correus surten de les mateixes files `PersonContact`
    (una fila amb tots dos valors apareix a les dues llistes amb el mateix
    `token`); les files sense cap valor s'ometen. S'inclouen les files
    inactives perquè el consumidor pugui mostrar l'historial.
    """

    person = PersonSummarySerializer(source="*", read_only=True)
    phones = serializers.SerializerMethodField()
    emails = serializers.SerializerMethodField()
    addresses = serializers.SerializerMethodField()

    def get_phones(self, obj):
        contacts = [
            contact
            for contact in obj.contacts.all()
            if (contact.phone or "").strip()
        ]
        return PersonPhoneSerializer(contacts, many=True).data

    def get_emails(self, obj):
        contacts = [
            contact
            for contact in obj.contacts.all()
            if (contact.email or "").strip()
        ]
        return PersonEmailSerializer(contacts, many=True).data

    def get_addresses(self, obj):
        return PersonAddressItemSerializer(obj.addresses.all(), many=True).data


class QuickPayRequestSerializer(serializers.Serializer):
    """Identificació d'una factura per al pagament ràpid de l'OV: número de
    contracte, número de factura (`serie_final`) i import exacte imprès
    (`total_final`)."""

    contract_number = serializers.CharField(max_length=255)
    invoice_number = serializers.CharField(max_length=255)
    amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0.01")
    )

    def validate_contract_number(self, value):
        return value.strip()

    def validate_invoice_number(self, value):
        return value.strip()


class QuickPayResponseSerializer(serializers.Serializer):
    """Factura resolta pel pagament ràpid, amb els tokens que el frontal
    necessita per continuar el flux TPV i confirmar amb `/ov/invoice/paid/`."""

    contract_token = serializers.CharField()
    invoice_token = serializers.CharField()
    invoice_number = serializers.CharField()
    issue_date = serializers.DateField(allow_null=True)
    due_date = serializers.DateField(allow_null=True)
    invoice_amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, allow_null=True, coerce_to_string=False
    )
    left_to_pay = serializers.DecimalField(
        max_digits=10, decimal_places=2, allow_null=True, coerce_to_string=False
    )
    status = serializers.DictField(allow_null=True)
    payable = serializers.BooleanField()


class ReturnRequestSerializer(serializers.Serializer):
    """Petició de devolució d'una factura des de l'OV: factura, contracte al
    qual ha de pertànyer i motiu indicat per l'abonat."""

    invoice_token = serializers.CharField(max_length=255)
    contract_token = serializers.CharField(max_length=255)
    reason = serializers.CharField(max_length=500)

    def validate_invoice_token(self, value):
        return value.strip()

    def validate_contract_token(self, value):
        return value.strip()


class ReturnRequestResponseSerializer(serializers.Serializer):
    """Incidència automàtica creada per la sol·licitud de devolució."""

    incident_token = serializers.CharField()
    invoice_token = serializers.CharField()
    contract_token = serializers.CharField()
    status = serializers.DictField()
    type = serializers.DictField()
    created_at = serializers.DateTimeField()


_normalize_person_dni = normalize_person_dni
_normalized_dni_expression = normalized_dni_expression


def _resolve_contract_procedure_person(dni):
    """Resol una persona a partir del DNI normalitzat.

    Replica la resolució de `PersonDataOVView`: primer `Person.token` i, si no
    hi ha coincidència, el DNI de la compte bancària (`PersonBank.dni`), que és
    com s'identifiquen els pagadors. El token de la persona també ha de coincidir
    amb el DNI. Així l'OV rep el mateix resultat que en el preomplert de
    `GET /ov/person-data/`.
    """
    person_id = (
        Person.objects.annotate(
            normalized_token=_normalized_dni_expression("token"),
            contact_count=Count("contacts"),
        )
        .filter(normalized_token=dni)
        .order_by("-contact_count", "id")
        .values_list("id", flat=True)
        .first()
    )

    if person_id is None:
        person_id = (
            PersonBank.objects.annotate(
                normalized_dni=_normalized_dni_expression("dni"),
                normalized_token=_normalized_dni_expression("person__token"),
                contact_count=Count("person__contacts"),
            )
            .filter(normalized_dni=dni, normalized_token=dni, person__isnull=False)
            .order_by("-contact_count", "id")
            .values_list("person_id", flat=True)
            .first()
        )

    if person_id is None:
        return None
    return Person.objects.filter(pk=person_id).first()


NEW_HOLDER_REQUIRED_MESSAGE = "This field is required when the holder does not exist."
NEW_HOLDER_FIELD_MAX_LENGTHS = {
    "holder_name": 255,
    "holder_surname": 255,
    "holder_phone": 20,
    "holder_email": 255,
    "holder_identification_type_token": 255,
}
NEW_HOLDER_TEXT_FIELDS = tuple(NEW_HOLDER_FIELD_MAX_LENGTHS)


class ProcedureNewHolderSerializer(serializers.Serializer):
    """Camps per donar d'alta el titular d'un tràmit quan el `holder_dni` no
    correspon a cap `Person` existent.

    Si el DNI ja existeix, els camps `holder_*` són opcionals i s'ignoren (no
    modifiquen la persona existent). Si no existeix, nom, cognoms, telèfon i
    correu són obligatoris (els cognoms no ho són per a persones jurídiques) i
    el tipus d'identificació, si s'omet, és el marcat per defecte.

    `_validate_holder` deixa a `attrs` la persona resolta (`holder`, o `None`
    si s'ha de crear) i, per a titulars nous, `identification_type`.
    """

    # Sense `max_length` ni `EmailField`: el format i la llargada només es
    # validen per a titulars nous (a `_validate_holder`), perquè per a un
    # titular existent aquests camps s'ignoren.
    holder_name = serializers.CharField(
        required=False, allow_blank=True, allow_null=True
    )
    holder_surname = serializers.CharField(
        required=False, allow_blank=True, allow_null=True
    )
    holder_phone = serializers.CharField(
        required=False, allow_blank=True, allow_null=True
    )
    holder_email = serializers.CharField(
        required=False, allow_blank=True, allow_null=True
    )
    holder_is_juridic = serializers.BooleanField(required=False, default=False)
    holder_identification_type_token = serializers.CharField(
        required=False, allow_blank=True, allow_null=True
    )

    def _validate_holder(self, attrs):
        """Resolve the holder and return field errors for a new holder.

        Set attrs["holder"] to the existing Person, or None when it does not
        exist (or the normalized DNI is blank, which the views reject). For a
        new holder, require name, surname (unless juridic), phone and email,
        and set attrs["identification_type"] from the token or the default.
        Length and email format are only checked for a new holder.
        """
        for field in NEW_HOLDER_TEXT_FIELDS:
            if attrs.get(field) is not None:
                attrs[field] = attrs[field].strip()

        dni = _normalize_person_dni(attrs.get("holder_dni"))
        holder = _resolve_contract_procedure_person(dni) if dni else None
        attrs["holder"] = holder
        if holder is not None or not dni:
            return {}

        errors = {}
        required = ["holder_name", "holder_phone", "holder_email"]
        if not attrs.get("holder_is_juridic"):
            required.insert(1, "holder_surname")
        for field in required:
            if not attrs.get(field):
                errors[field] = [NEW_HOLDER_REQUIRED_MESSAGE]
        for field, max_length in NEW_HOLDER_FIELD_MAX_LENGTHS.items():
            if len(attrs.get(field) or "") > max_length:
                errors[field] = [
                    f"Ensure this field has no more than {max_length} characters."
                ]
        if attrs.get("holder_email") and "holder_email" not in errors:
            try:
                validate_email(attrs["holder_email"])
            except DjangoValidationError:
                errors["holder_email"] = ["Enter a valid email address."]

        type_token = attrs.get("holder_identification_type_token")
        if type_token and "holder_identification_type_token" not in errors:
            identification_type = (
                IdentificationType.objects.filter(token=type_token)
                .order_by("id")
                .first()
            )
            if identification_type is None:
                errors["holder_identification_type_token"] = [
                    "Unknown identification type."
                ]
        elif type_token:
            identification_type = None
        else:
            identification_type = (
                IdentificationType.objects.filter(is_default=True)
                .order_by("position", "id")
                .first()
            )
        attrs["identification_type"] = identification_type
        return errors


# Codi d'error dels camps en base64 que passen de la mida màxima: la vista el
# tradueix a 413 en lloc de 400.
BASE64_TOO_LARGE_CODE = "too_large"
SEPA_SIGNED_DEFAULT_FILENAME = "mandat_sepa_signat.pdf"


def base64_max_length(max_bytes):
    """Longitud màxima del text en base64 (amb farciment) d'un fitxer de
    `max_bytes`."""
    return 4 * ((max_bytes + 2) // 3)


def decode_base64_pdf(value, max_bytes):
    """Descodifica un PDF enviat en base64 i torna'n els bytes.

    Ignora els salts de línia i espais (codificadors MIME). La mida es mira
    sobre el text abans de descodificar-lo i després sobre els bytes; si la
    passa, l'error porta el codi `BASE64_TOO_LARGE_CODE`. Només admet PDF
    (capçalera `%PDF-`).
    """
    encoded = "".join(str(value).split())
    too_large = serializers.ValidationError(
        f"File too large. Maximum size is {max_bytes // (1024 * 1024)} MB.",
        code=BASE64_TOO_LARGE_CODE,
    )
    if len(encoded) > base64_max_length(max_bytes):
        raise too_large
    try:
        content = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise serializers.ValidationError("Invalid base64 content.")
    if not content:
        raise serializers.ValidationError("The file is empty.")
    if len(content) > max_bytes:
        raise too_large
    if not content.startswith(b"%PDF-"):
        raise serializers.ValidationError(
            "Invalid file type. Only PDF files are allowed."
        )
    return content


def sepa_signed_filename(value):
    """Nom de fitxer segur per al mandat: sense camins, només caràcters
    vàlids i acabat en `.pdf`. Si queda buit, el nom per defecte."""
    try:
        name = get_valid_filename(os.path.basename(str(value or "")))
    except SuspiciousFileOperation:
        # Buit, "." o "..": no és cap nom de fitxer.
        return SEPA_SIGNED_DEFAULT_FILENAME
    if not name.lower().endswith(".pdf"):
        name = f"{name}.pdf"
    return name


# Màxim de paquets per contractació: evita llistes desmesurades.
PROCEDURE_TYPE_TOKENS_MAX = 20


class ProcedureTypeTokensField(serializers.Field):
    """Llista de tokens de tipus de sol·licitud (paquets).

    Accepta una llista de tokens o, per compatibilitat amb les integracions
    que enviaven un sol paquet, un token sol. Torna la llista sense blancs ni
    repetits, en l'ordre rebut: el primer és el tipus de la sol·licitud.
    """

    default_error_messages = {
        "invalid": "Must be a procedure type token or a list of them.",
        "empty": "At least one procedure type is required.",
        "too_many": "No more than {max} procedure types are allowed.",
    }

    def to_internal_value(self, data):
        values = [data] if isinstance(data, str) else data
        # Els caràcters nuls fallarien a la consulta (500): es rebutgen aquí,
        # com feia el CharField d'abans.
        if not isinstance(values, list) or not all(
            isinstance(value, str) and len(value) <= 255 and "\x00" not in value
            for value in values
        ):
            self.fail("invalid")
        # El límit compta la llista rebuda, abans de treure'n els repetits.
        if len(values) > PROCEDURE_TYPE_TOKENS_MAX:
            self.fail("too_many", max=PROCEDURE_TYPE_TOKENS_MAX)
        tokens = list(
            dict.fromkeys(value.strip() for value in values if value.strip())
        )
        if not tokens:
            self.fail("empty")
        return tokens

    def to_representation(self, value):
        return value


class ContractProcedureRequestSerializer(ProcedureNewHolderSerializer):
    """Sol·licitud d'alta de contracte enviada per l'OV.

    `procedure_type_token` és la llista de paquets de la contractació (o un
    sol token); el primer és el tipus de la sol·licitud. Les tarifes
    periòdiques surten dels paquets: no hi ha camp de tarifa, i si l'OV encara
    envia `tariff_token` s'ignora com qualsevol camp desconegut.

    Si `holder_dni` no existeix, els camps `holder_*` permeten crear el
    titular (vegeu `ProcedureNewHolderSerializer`).
    """

    holder_dni = serializers.CharField(
        max_length=255, validators=[reject_ov_blocked_dni]
    )
    property_token = serializers.CharField(max_length=255)
    supply_point_token = serializers.CharField(
        max_length=255, required=False, allow_blank=True, allow_null=True
    )
    procedure_type_token = ProcedureTypeTokensField()
    payment_type_token = serializers.CharField(max_length=255)
    iban = serializers.CharField(
        max_length=34, required=False, allow_blank=True, allow_null=True
    )
    iban_holder_name = serializers.CharField(
        max_length=255, required=False, allow_blank=True, allow_null=True
    )
    iban_holder_dni = serializers.CharField(
        max_length=255,
        required=False,
        allow_blank=True,
        allow_null=True,
        validators=[reject_ov_blocked_dni],
    )
    iban_holder_swift = serializers.CharField(
        max_length=11, required=False, allow_blank=True, allow_null=True
    )
    language = serializers.CharField(
        max_length=2, required=False, allow_blank=True, allow_null=True
    )
    observation = serializers.CharField(
        max_length=1000, required=False, allow_blank=True, allow_null=True
    )
    # Mandat SEPA signat (PDF en base64), opcional. Es valida aquí, abans de
    # crear res, perquè un document incorrecte no deixi la sol·licitud a mitges.
    sepa_signed = serializers.CharField(
        required=False, allow_blank=True, allow_null=True, trim_whitespace=False
    )
    # Curt: el camí sencer del fitxer al gestor documental (`Document.location`)
    # no pot passar de 255 caràcters.
    sepa_signed_filename = serializers.CharField(
        max_length=100, required=False, allow_blank=True, allow_null=True
    )

    def validate_language(self, value):
        if value and value not in dict(settings.LANGUAGES):
            raise serializers.ValidationError("Unsupported language.")
        return value

    def validate_sepa_signed(self, value):
        """Torna el PDF descodificat (bytes) o `None` si no s'ha enviat."""
        if not value:
            return None
        return decode_base64_pdf(value, settings.OV_SIGNED_CONTRACT_MAX_BYTES)

    def validate_sepa_signed_filename(self, value):
        return sepa_signed_filename(value)

    def validate_iban(self, value):
        return _validated_procedure_iban(value)

    def validate_iban_holder_dni(self, value):
        return (value or "").upper()

    def validate(self, attrs):
        """Return attrs with the holder resolved; raise new-holder errors."""
        errors = self._validate_holder(attrs)
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class ContractProcedureResponseSerializer(serializers.Serializer):
    """Sol·licitud d'alta de contracte creada (estat esborrany/pendent)."""

    contract_request_token = serializers.CharField()
    status = serializers.DictField()
    type = serializers.DictField()
    person = serializers.DictField()
    supply_point = serializers.DictField()
    payment = serializers.DictField()
    created_at = serializers.DateTimeField()


class ContractTerminationProcedureRequestSerializer(serializers.Serializer):
    """Petició de baixa de contracte des de l'OV.

    Camps: `contract_token`, `holder_dni`, `observation` (text lliure, es
    desa com a observació de la baixa) i `reason_token` opcional (token del
    `ContractTerminationType`, el "Motiu" del PA; si falta s'usa el tipus per
    defecte). No s'accepten lectures, fotos, dates ni dades de contacte (la
    lectura de tall la registra el personal de camp i la data de sol·licitud
    és la de recepció). Qualsevol altra clau s'ignora.

    El tipus triat es resol sense restringir per `is_change_of_name` i es
    deixa a `validated_data["termination_type"]` (o `None` si no s'ha indicat).
    """

    contract_token = serializers.CharField(max_length=255)
    holder_dni = serializers.CharField(
        max_length=255, validators=[reject_ov_blocked_dni]
    )
    observation = serializers.CharField(max_length=1000, required=False, allow_blank=True, allow_null=True)
    # Opcional: si s'omet, és nul o buit, la vista usa el tipus per defecte.
    reason_token = serializers.CharField(
        max_length=255, required=False, allow_blank=True, allow_null=True
    )

    def validate(self, attrs):
        """Add the resolved termination type to attrs and return it.

        Missing, null, or blank tokens yield None for the view's fallback.
        Raise ValidationError on reason_token if a nonblank token is unknown.
        """
        reason_token = (attrs.get("reason_token") or "").strip()
        termination_type = None
        if reason_token:
            termination_type = (
                ContractTerminationType.objects.filter(token=reason_token)
                .order_by("id")
                .first()
            )
            if termination_type is None:
                raise serializers.ValidationError(
                    {"reason_token": ["Unknown termination reason."]}
                )
        attrs["termination_type"] = termination_type
        return attrs


class ContractTerminationProcedureResponseSerializer(serializers.Serializer):
    """Sol·licitud de baixa de contracte creada (estat per defecte)."""

    contract_termination_token = serializers.CharField()
    contract_token = serializers.CharField()
    status = serializers.DictField()
    type = serializers.DictField()
    created_at = serializers.DateTimeField()


# Dades bancàries que es desen al compte d'un tràmit d'alta o de canvi de nom.
PROCEDURE_BANK_FIELDS = (
    "iban",
    "iban_holder_name",
    "iban_holder_dni",
    "iban_holder_swift",
)
# Obligatòries per a domiciliació. El SWIFT/BIC no ho és: si no s'envia, es
# dedueix de l'IBAN (registre oficial per als IBAN espanyols).
PROCEDURE_DIRECT_DEBIT_REQUIRED_FIELDS = (
    "iban",
    "iban_holder_name",
    "iban_holder_dni",
)
PROCEDURE_DIRECT_DEBIT_REQUIRED_MESSAGE = "This field is required for direct debit."
PROCEDURE_SWIFT_NOT_DEDUCIBLE_MESSAGE = (
    "This field is required for direct debit when the BIC cannot be "
    "deduced from the IBAN."
)


def procedure_direct_debit_errors(data):
    """Errors de les dades bancàries d'un tràmit domiciliat, `{camp: missatge}`.

    Demana l'IBAN i el nom i el DNI del titular. El SWIFT/BIC només es demana
    si no s'envia i no es pot deduir de l'IBAN: sense BIC, la sol·licitud no es
    podria finalitzar al back office."""
    errors = {
        field: PROCEDURE_DIRECT_DEBIT_REQUIRED_MESSAGE
        for field in PROCEDURE_DIRECT_DEBIT_REQUIRED_FIELDS
        if not data.get(field)
    }
    iban = data.get("iban")
    if (
        iban
        and not data.get("iban_holder_swift")
        and resolve_account_bic(iban) is None
    ):
        errors["iban_holder_swift"] = PROCEDURE_SWIFT_NOT_DEDUCIBLE_MESSAGE
    return errors


class ContractChangeOutgoingSerializer(serializers.Serializer):
    """Bloc `outgoing` del canvi de nom: contracte actual i el seu titular.

    `reason_token` és opcional: si s'indica, és el `ContractTerminationType`
    de la baixa (qualsevol tipus existent, sense restringir per
    `is_change_of_name`) i es deixa a `validated_data["termination_type"]`.
    Si s'omet, és nul o buit, `termination_type` és `None` i la vista usa el
    tipus de baixa de canvi de nom.
    """

    contract_token = serializers.CharField(max_length=255)
    holder_dni = serializers.CharField(
        max_length=255, validators=[reject_ov_blocked_dni]
    )
    reason_token = serializers.CharField(
        max_length=255, required=False, allow_blank=True, allow_null=True
    )
    observation = serializers.CharField(
        max_length=1000, required=False, allow_blank=True, allow_null=True
    )

    def validate(self, attrs):
        """Return attrs with termination_type resolved from reason_token.

        Missing, null, or blank tokens yield None for the view's fallback.
        Any existing termination type is accepted, including change-of-name
        types. Raise ValidationError on reason_token for an unknown token.
        """
        reason_token = (attrs.get("reason_token") or "").strip()
        termination_type = None
        if reason_token:
            termination_type = (
                ContractTerminationType.objects.filter(token=reason_token)
                .order_by("id")
                .first()
            )
            if termination_type is None:
                raise serializers.ValidationError(
                    {"reason_token": ["Unknown termination reason."]}
                )
        attrs["termination_type"] = termination_type
        return attrs


class ContractChangeIncomingSerializer(ProcedureNewHolderSerializer):
    """Bloc `incoming` del canvi de nom: nou titular, tipus de tràmit i forma
    de pagament. Les dades bancàries només són obligatòries per a
    domiciliació. No hi ha camps de tarifa: s'hereten del contracte actual.

    Si `holder_dni` no existeix, els camps `holder_*` permeten crear el nou
    titular (vegeu `ProcedureNewHolderSerializer`).

    Deixa resolts a `validated_data` `procedure_type`, `payment_type` i
    `holder` (o `None` si s'ha de crear).
    """

    holder_dni = serializers.CharField(
        max_length=255, validators=[reject_ov_blocked_dni]
    )
    procedure_type_token = serializers.CharField(max_length=255)
    payment_type_token = serializers.CharField(max_length=255)
    iban = serializers.CharField(
        max_length=34, required=False, allow_blank=True, allow_null=True
    )
    iban_holder_name = serializers.CharField(
        max_length=255, required=False, allow_blank=True, allow_null=True
    )
    iban_holder_dni = serializers.CharField(
        max_length=255,
        required=False,
        allow_blank=True,
        allow_null=True,
        validators=[reject_ov_blocked_dni],
    )
    iban_holder_swift = serializers.CharField(
        max_length=11, required=False, allow_blank=True, allow_null=True
    )
    language = serializers.CharField(
        max_length=2, required=False, allow_blank=True, allow_null=True
    )
    observation = serializers.CharField(
        max_length=1000, required=False, allow_blank=True, allow_null=True
    )

    def validate_language(self, value):
        """Return the language unchanged, allowing blank or null values.

        Raise ValidationError for a nonempty code absent from settings.LANGUAGES.
        """
        if value and value not in dict(settings.LANGUAGES):
            raise serializers.ValidationError("Unsupported language.")
        return value

    def validate_iban(self, value):
        """Remove ASCII spaces and uppercase the IBAN; return "" for null values.

        Raise ValidationError if a nonempty IBAN fails the format/checksum check.
        """
        return _validated_procedure_iban(value)

    def validate_iban_holder_dni(self, value):
        """Uppercase the bank account holder's DNI; return "" for null values."""
        return (value or "").upper()

    def validate(self, attrs):
        """Return attrs with the procedure type, payment type and holder resolved.

        Require the bank fields for DIRECT_DEBIT (the SWIFT/BIC only when it
        cannot be deduced from the IBAN), and the personal fields
        when the holder does not exist. Raise ValidationError with
        field-specific errors for unknown types or missing fields.
        """
        errors = self._validate_holder(attrs)
        procedure_type = ContractRequestType.objects.filter(
            token=attrs["procedure_type_token"], is_active=True
        ).first()
        if procedure_type is None:
            errors["procedure_type_token"] = ["Procedure type not found."]
        payment_type = PaymentType.objects.filter(
            token=attrs["payment_type_token"]
        ).first()
        if payment_type is None:
            errors["payment_type_token"] = ["Payment type not found."]
        elif payment_type.token == "DIRECT_DEBIT":
            for field, message in procedure_direct_debit_errors(attrs).items():
                errors[field] = [message]
        if errors:
            raise serializers.ValidationError(errors)
        attrs["procedure_type"] = procedure_type
        attrs["payment_type"] = payment_type
        return attrs


class ContractChangeProcedureRequestSerializer(serializers.Serializer):
    """Petició de canvi de nom des de l'OV, en dos blocs: `outgoing`
    (contracte i titular actuals, motiu de la baixa) i `incoming` (nou
    titular). Els errors de validació surten niats per bloc (p. ex.
    `{"incoming": {"iban": [...]}}`)."""

    outgoing = ContractChangeOutgoingSerializer()
    incoming = ContractChangeIncomingSerializer()


class ContractChangeProcedureResponseSerializer(serializers.Serializer):
    """Sol·licituds creades per un canvi de nom: la baixa del contracte actual
    i l'alta (canvi de nom) del nou titular, enllaçades entre si."""

    contract_request_token = serializers.CharField()
    contract_termination_token = serializers.CharField()
    contract_token = serializers.CharField()
    contract_request_status = serializers.DictField()
    contract_termination_status = serializers.DictField()
    procedure_type = serializers.DictField()
    termination_type = serializers.DictField()
    created_at = serializers.DateTimeField()


class ContractRequestStatusSerializer(serializers.Serializer):
    """Estat d'una sol·licitud d'alta de contracte
    (`GET /ov/procedures/contract/<contract_request_token>/`)."""

    contract_request_token = serializers.CharField()
    status = serializers.DictField(allow_null=True)
    type = serializers.DictField(allow_null=True)
    contract_token = serializers.CharField(allow_null=True)
    created_at = serializers.DateTimeField()
    supply_point = serializers.DictField(allow_null=True)
    person = serializers.DictField(allow_null=True)
