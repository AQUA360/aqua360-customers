import base64
import csv
import os
import shutil
import tempfile
import time
import zipfile
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO, StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import Group, Permission, User
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.cache import cache, caches
from django.db import connection
from django.template import TemplateDoesNotExist
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse
from django.utils import timezone, translation
from rest_framework.exceptions import ParseError
from rest_framework.test import APIClient

from billing.models import (
    Biller,
    GeneralPayment,
    GeneralPaymentMandateLog,
    GeneralPaymentSepaDocument,
    Invoice,
    InvoiceStatus,
    JoinedPayment,
    JoinedPaymentStatus,
    Payment,
    PaymentMovement,
    PaymentRemittance,
    PaymentRemittanceReturn,
    PaymentStatus,
    Reading,
)
from coredata.models import (
    Address,
    City,
    ConfigProject,
    Country,
    IdentificationType,
    Person,
    PersonAddress,
    PersonBank,
    PersonContact,
    PersonPiggyBank,
    PostalCode,
    Street,
    StreetNumber,
    StreetNumberType,
    StreetType,
)
from contract.models import (
    ContractDataChange,
    Contract,
    ContractObservation,
    ContractPriceRate,
    ContractRequest,
    ContractRequestStatus,
    ContractRequestType,
    ContractStatus,
    ContractTerminationRequest,
    ContractTerminationRequestObservation,
    ContractTerminationStatus,
    ContractTerminationType,
    PaymentType,
    Variable,
)
from contract.utils.contract_pdf_service import ContractPdfGenerationError
from documentmanager.models import Document
from logger.models import (
    LogContractRequestStatus,
    LogIncidentStatusChange,
    LogInvoiceDataChange,
    LogJoinedPaymentStatusChange,
)
from notification.models import Incident, IncidentStatus, IncidentType
from order.models import OrderType
from pricing.models import (
    BillingRange,
    LineItemType,
    PriceInterval,
    PriceIntervalStretch,
    PriceRate,
    PriceVariableInterval,
    PriceVariableIntervalStretch,
    Product,
    ProductOrigin,
)
from service.models import (
    Company,
    Exploitation,
    Meter,
    MeterCaliber,
    Property,
    Route,
    RoutePosition,
    SupplyCut,
    SupplyCutCause,
    SupplyCutStatus,
    SupplyPoint,
    SupplyPointStatus,
    SupplyPointType,
)
from ov.parsers import LimitedJSONParser, RequestBodyTooLarge
from ov.signature import compute_signature, normalize_path
from ov.throttles import (
    ContractChangeProcedureThrottle,
    ContractProcedureThrottle,
    ContractTerminationProcedureThrottle,
    PaymentReceiptThrottle,
    PersonContractsThrottle,
    PersonDataThrottle,
    PersonInvoicesThrottle,
    QuickPayThrottle,
    ReturnRequestThrottle,
)
from ov.views import (
    ContractChangeProcedureOVView,
    ContractProcedureOVView,
    ContractTerminationProcedureOVView,
    InvoiceReturnRequestOVView,
    PaymentReceiptOVView,
    PersonContractsOVView,
    PersonDataOVView,
    PersonInvoicesOVView,
    QuickPayOVView,
)

SLASH_TOKEN = "12345678/001"
PLAIN_TOKEN = "12345678"
HOLDER_TOKEN = "12345678Z"
PAYER_DNI = "87654321Y"
NIC = "123456000001"


def _ov_user(user):
    """Les vistes de l'OV només les poden fer servir usuaris del grup «ov» (o superusuaris)."""
    user.groups.add(Group.objects.get_or_create(name="ov")[0])
    return user


# Secret fictici de proves per a la signatura de les peticions (OV_SECURITY_MODE)
SIGNING_SECRET = "secret-de-proves-fictici"
SIGNING_CLIENT = "203.0.113.7"


def _signature_headers(method, path, client=SIGNING_CLIENT, secret=SIGNING_SECRET, ts=None):
    """Capçaleres X-OV-Client i X-OV-Signature (ruta sense query string ni prefix /api)."""
    ts = int(time.time()) if ts is None else ts
    path = path.split("?", 1)[0]
    if path.startswith("/api/"):
        path = path[len("/api"):]
    signature = compute_signature(secret, method, path, client, ts)
    return {"HTTP_X_OV_CLIENT": client, "HTTP_X_OV_SIGNATURE": f"{ts}.{signature}"}


class SignedAPIClient(APIClient):
    """APIClient que signa cada petició com ho faria l'OV."""

    def generic(self, method, path, *args, **extra):
        for key, value in _signature_headers(method, path).items():
            extra.setdefault(key, value)
        return super().generic(method, path, *args, **extra)


class SignedOVMixin:
    """Fa que una classe de proves existent s'executi amb OV_SECURITY_MODE=true i un client
    que signa, per comprovar que amb signatura correcta els resultats no canvien."""

    def setUp(self):
        super().setUp()
        # El límit per abonat és més baix que el del compte; les classes amb usuari de classe
        # no netegen els comptadors entre proves.
        cache.clear()
        self.client = SignedAPIClient()
        self.client.force_authenticate(_ov_user(self.user))


class ContractOVViewTests(TestCase):
    """`GET /ov/contract-detail/` responde directamente (200), sense redirect.

    El token pot contenir barra (`/`), que una ruta `<str:token>` no pot
    resoldre: abans del fix això provocava `NoReverseMatch` (500).
    """

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-contract-detail-test", password="not-used"
        )
        # `ContractFullDetailSerializer.get_termination_date` i el signal
        # `terminate_contract_update_bail` fan servir aquests paràmetres.
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
        ):
            if not ConfigProject.objects.filter(token=token).exists():
                ConfigProject.objects.create(token=token, value=value)

        cls.status = ContractStatus.objects.create(token="1", name="Active")
        cls.holder = Person.objects.create(
            token=HOLDER_TOKEN, name="Test", surname="Holder"
        )
        cls.slash_contract = Contract.objects.create(
            token=SLASH_TOKEN, status=cls.status, holder=cls.holder
        )
        cls.plain_contract = Contract.objects.create(
            token=PLAIN_TOKEN, status=cls.status, holder=cls.holder
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def test_slash_token_returns_200_with_contract_data(self):
        response = self.client.get(
            reverse("contract-ov"), {"contract_token": SLASH_TOKEN}
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.get("Location"))
        self.assertEqual(response.data["token"], SLASH_TOKEN)
        self.assertEqual(response.data["status_token"], "1")
        self.assertEqual(response.data["holder_token"], HOLDER_TOKEN)

    def test_plain_token_returns_200(self):
        response = self.client.get(
            reverse("contract-ov"), {"contract_token": PLAIN_TOKEN}
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.get("Location"))
        self.assertEqual(response.data["token"], PLAIN_TOKEN)

    def test_unknown_token_returns_404_without_redirect(self):
        response = self.client.get(
            reverse("contract-ov"), {"contract_token": "99999999/999"}
        )

        self.assertEqual(response.status_code, 404)
        self.assertIsNone(response.get("Location"))
        self.assertEqual(response.data["error"], "Contract not found")

    def test_missing_contract_token_returns_400(self):
        response = self.client.get(reverse("contract-ov"))

        self.assertEqual(response.status_code, 400)
        self.assertIsNone(response.get("Location"))
        self.assertEqual(
            response.data["error"], "Contract token is required"
        )

    def test_extra_query_params_are_processed_in_the_same_response(self):
        """El `dni` arriba al serialitzador (mateixa resposta, sense 302)."""
        response = self.client.get(
            reverse("contract-ov"),
            {"contract_token": SLASH_TOKEN, "dni": HOLDER_TOKEN},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.get("Location"))
        self.assertIn("is_account_holder", response.data)
        self.assertFalse(response.data["is_account_holder"])


class MeterSerialNumberSerializationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-meter-serial-test", password="test-password"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_status_cancelled_token", "-1"),
        ):
            if not ConfigProject.objects.filter(token=token).exists():
                ConfigProject.objects.create(token=token, value=value)

        cls.status = ContractStatus.objects.create(token="1", name="Active")
        cls.holder = Person.objects.create(
            token="METER-SERIAL-HOLDER", name="Test", surname="Holder"
        )
        cls.meter = Meter.objects.create(code="METER-CODE")
        cls.supply_point = SupplyPoint.objects.create(
            token="METER-SERIAL-NIC", meter=cls.meter
        )
        cls.contract = Contract.objects.create(
            token="METER-SERIAL-CONTRACT",
            status=cls.status,
            holder=cls.holder,
            supply_point_default=cls.supply_point,
        )
        cls.null_code_meter = Meter.objects.create(code=None)
        cls.null_code_supply_point = SupplyPoint.objects.create(
            token="NULL-CODE-NIC", meter=cls.null_code_meter
        )
        cls.null_code_contract = Contract.objects.create(
            token="NULL-CODE-CONTRACT",
            status=cls.status,
            holder=cls.holder,
            supply_point_default=cls.null_code_supply_point,
        )
        cls.no_meter_supply_point = SupplyPoint.objects.create(
            token="NO-METER-NIC", meter=None
        )
        cls.no_meter_contract = Contract.objects.create(
            token="NO-METER-CONTRACT",
            status=cls.status,
            holder=cls.holder,
            supply_point_default=cls.no_meter_supply_point,
        )

        cls.invoice = Invoice.objects.create(
            token="METER-SERIAL-INVOICE",
            contract=cls.contract,
            issue_date=date(2026, 1, 15),
            billing_period_year=2026,
            billing_period_month=1,
        )
        cls.reading = Reading.objects.create(
            meter=cls.meter,
            contract=cls.contract,
            reading_date=date(2026, 1, 10),
            reading_value=1250.5,
            real_consumption=12.0,
        )
        cls.invoice.readings.add(cls.reading)

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def test_contract_serializer_endpoint_uses_meter_code(self):
        # `contract-ov` amb token és la vista interna de contractes
        # (/contract/contract-ov/<token>/), que demana permís de lectura.
        self.user.user_permissions.add(
            Permission.objects.get(content_type__app_label="contract", codename="view_contract")
        )
        response = self.client.get(
            reverse(
                "contract-ov",
                kwargs={"contract_token": self.contract.token},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["meter_serial_number"], "METER-CODE")

    def test_contract_detail_endpoint_uses_meter_code(self):
        response = self.client.get(
            reverse(
                "contract-detail-by-token-ov",
                kwargs={"token": self.contract.token},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["meter_serial_number"], "METER-CODE")

    def test_meter_detail_returns_code_and_null_for_missing_values(self):
        response = self.client.get(
            reverse(
                "meter-detail-by-token-ov",
                kwargs={"token": self.contract.token},
            )
        )
        null_code_response = self.client.get(
            reverse(
                "meter-detail-by-token-ov",
                kwargs={"token": self.null_code_contract.token},
            )
        )
        no_meter_response = self.client.get(
            reverse(
                "meter-detail-by-token-ov",
                kwargs={"token": self.no_meter_contract.token},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["meter_serial_number"], "METER-CODE")
        self.assertEqual(null_code_response.status_code, 200)
        self.assertIsNone(null_code_response.data["meter_serial_number"])
        self.assertEqual(no_meter_response.status_code, 200)
        self.assertIsNone(no_meter_response.data["meter_serial_number"])

    def test_billed_consumption_uses_meter_code(self):
        response = self.client.get(
            reverse("billed-consumptions-ov"),
            {"contract_token": self.contract.token},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data[0]["consumptions"][0]["meter"], "METER-CODE")


class CreateReadingOVTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="ov-create-reading-test")
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
        ):
            ConfigProject.objects.get_or_create(token=token, defaults={"value": value})
        cls.meter = Meter.objects.create(token="METER-TOKEN", code="METER-CODE")
        cls.other_meter = Meter.objects.create(token="OTHER-TOKEN", code="OTHER-CODE")
        cls.supply_point = SupplyPoint.objects.create(token="SP-READING", meter=cls.meter)
        cls.contract = Contract.objects.create(
            token="CONTRACT-READING", supply_point_default=cls.supply_point
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))
        self.data = {
            "reading_at": "2026-01-15",
            "contract": self.contract.token,
            "meter": self.meter.code,
            "reading": 1250.5,
        }

    @patch("ov.serializers_refactor.create_reading_serializer.check_billing_period", return_value=True)
    def test_create_reading_resolves_meter_by_code(self, check_billing_period):
        response = self.client.post(reverse("create-reading-ov"), self.data, format="json")

        self.assertEqual(response.status_code, 201)
        reading = Reading.objects.get(token=response.data["reading_token"])
        self.assertEqual(reading.meter, self.meter)
        self.assertEqual(reading.contract, self.contract)
        self.assertEqual(reading.supply_point, self.supply_point)
        self.assertEqual(response.data["meter_token"], self.meter.token)
        check_billing_period.assert_called_once()

    @patch("ov.serializers_refactor.create_reading_serializer.check_billing_period", return_value=True)
    def test_duplicate_code_resolves_to_contract_meter(self, check_billing_period):
        self.other_meter.code = self.meter.code
        self.other_meter.save(update_fields=["code"])

        response = self.client.post(reverse("create-reading-ov"), self.data, format="json")

        self.assertEqual(response.status_code, 201)
        reading = Reading.objects.get(token=response.data["reading_token"])
        self.assertEqual(reading.meter, self.meter)
        self.assertEqual(response.data["meter_token"], self.meter.token)
        check_billing_period.assert_called_once()

    def test_rejects_unknown_meter_code(self):
        self.data["meter"] = "UNKNOWN-CODE"
        response = self.client.post(reverse("create-reading-ov"), self.data, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertIn("meter", response.data)
        self.assertFalse(Reading.objects.exists())

    def test_rejects_contract_without_default_supply_point(self):
        self.contract.supply_point_default = None
        self.contract.save(update_fields=["supply_point_default"])

        response = self.client.post(reverse("create-reading-ov"), self.data, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertIn("contract", response.data)
        self.assertFalse(Reading.objects.exists())

    def test_rejects_code_of_meter_on_another_supply_point(self):
        self.data["meter"] = self.other_meter.code
        response = self.client.post(reverse("create-reading-ov"), self.data, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertIn("meter", response.data)
        self.assertFalse(Reading.objects.exists())


class ContractDetailRoleFlagsTests(TestCase):
    """Phase 2: `status` objectiu i banderes `is_holder` / `is_payer` als tres
    endpoints de detall de contracte, sense alterar `status_token`,
    `status_name` ni `is_account_holder`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-contract-detail-flags-test", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            # El NIC el comparteixen dos contractes: by-nic tria el d'alta.
            ("contract_active_token", "1"),
        ):
            if not ConfigProject.objects.filter(token=token).exists():
                ConfigProject.objects.create(token=token, value=value)

        cls.status = ContractStatus.objects.create(token="1", name="Activo")
        cls.holder = Person.objects.create(
            token=HOLDER_TOKEN, name="Test", surname="Holder"
        )
        cls.payer = Person.objects.create(
            token=PAYER_DNI, name="Test", surname="Payer"
        )
        cls.person_bank = PersonBank.objects.create(
            person=cls.payer, dni=PAYER_DNI, iban="ES12345678901234567890"
        )
        cls.payment_type = PaymentType.objects.create(token="DIRECT_DEBIT")
        cls.payment = GeneralPayment.objects.create(
            type=cls.payment_type, IBAN=cls.person_bank, mandate_id=NIC
        )
        cls.supply_point = SupplyPoint.objects.create(token=NIC)
        cls.contract = Contract.objects.create(
            token=PLAIN_TOKEN,
            status=cls.status,
            holder=cls.holder,
            payment=cls.payment,
            supply_point_default=cls.supply_point,
        )
        cls.no_status_contract = Contract.objects.create(
            token="87654321", holder=cls.holder, payment=cls.payment
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _contract_detail(self, token, **params):
        return self.client.get(reverse("contract-ov"), {"contract_token": token, **params})

    def test_status_object_is_added_alongside_legacy_fields(self):
        response = self._contract_detail(PLAIN_TOKEN)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status_token"], "1")
        self.assertEqual(response.data["status_name"], "Activo")
        self.assertEqual(response.data["status"], {"token": "1", "name": "Activo"})

    def test_status_object_is_null_without_status(self):
        response = self._contract_detail(self.no_status_contract.token)

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["status"])

    def test_role_flags_are_absent_without_dni(self):
        response = self._contract_detail(PLAIN_TOKEN)

        self.assertEqual(response.status_code, 200)
        for key in ("is_account_holder", "is_holder", "is_payer"):
            self.assertNotIn(key, response.data)

    def test_is_holder_true_when_dni_matches_contract_holder(self):
        # El `dni` es normalitza (espais i minúscules).
        response = self._contract_detail(PLAIN_TOKEN, dni=f"  {HOLDER_TOKEN.lower()} ")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["is_holder"])
        self.assertFalse(response.data["is_account_holder"])
        self.assertFalse(response.data["is_payer"])

    def test_is_payer_true_when_dni_matches_direct_debit_account_holder(self):
        response = self._contract_detail(PLAIN_TOKEN, dni=PAYER_DNI)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["is_payer"])
        self.assertTrue(response.data["is_account_holder"])
        self.assertFalse(response.data["is_holder"])

    def test_flags_are_present_on_contract_by_token_endpoint(self):
        response = self.client.get(
            reverse("contract-detail-by-token-ov", kwargs={"token": PLAIN_TOKEN}),
            {"dni": HOLDER_TOKEN},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], {"token": "1", "name": "Activo"})
        self.assertTrue(response.data["is_holder"])
        self.assertFalse(response.data["is_payer"])

    def test_iban_is_always_masked_even_for_the_account_holder(self):
        full = self.person_bank.iban
        urls = (
            (reverse("contract-ov"), {"contract_token": PLAIN_TOKEN}),
            (reverse("contract-detail-by-token-ov", kwargs={"token": PLAIN_TOKEN}), {}),
            (reverse("contract-by-nic-ov", kwargs={"nic": NIC}), {}),
        )
        for url, params in urls:
            for dni in (None, PAYER_DNI):
                with self.subTest(url=url, dni=dni):
                    query = dict(params)
                    if dni:
                        query["dni"] = dni
                    response = self.client.get(url, query)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.data["iban"], "******7890")
                    self.assertNotIn(full, response.content.decode())

    def test_contract_list_never_returns_the_full_iban(self):
        response = self.client.get(reverse("contracts-ov"), {"dni": PAYER_DNI})

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.person_bank.iban, response.content.decode())

    def test_contract_list_adds_status_object(self):
        response = self.client.get(
            reverse("contracts-ov"),
            {"dni": HOLDER_TOKEN},
        )

        self.assertEqual(response.status_code, 200)
        item = next(
            result
            for result in response.data["results"]
            if result["token"] == PLAIN_TOKEN
        )
        self.assertEqual(item["status"], {"token": "1", "name": "Activo"})
        self.assertIn("is_account_holder", item)

    def test_flags_are_present_on_contract_by_nic_endpoint(self):
        response = self.client.get(
            reverse("contract-by-nic-ov", kwargs={"nic": NIC}),
            {"dni": PAYER_DNI},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], {"token": "1", "name": "Activo"})
        self.assertTrue(response.data["is_payer"])
        self.assertFalse(response.data["is_holder"])


class ContractByNicOVTests(TestCase):
    """GET /ov/contract/by-nic/<nic>/: el NIC és la referència de mandat de 12
    xifres de la forma de pagament; el NIC antic es troba per l'historial de
    mandats i, si el comparteixen diversos contractes, mana el d'alta."""

    ACTIVE = "1"
    TERMINATED = "-1"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-contract-by-nic-test", password="not-used"
        )
        for token, value in (
            ("contract_active_token", cls.ACTIVE),
            ("contract_terminated_status", cls.TERMINATED),
            ("contract_termination_completed_token", "3"),
        ):
            ConfigProject.objects.update_or_create(
                token=token, defaults={"value": value}
            )
        cls.active = ContractStatus.objects.create(token=cls.ACTIVE, name="Alta")
        cls.terminated = ContractStatus.objects.create(
            token=cls.TERMINATED, name="Baja"
        )
        cls.holder = Person.objects.create(token=HOLDER_TOKEN, name="Test")
        cls.payment = GeneralPayment.objects.create(mandate_id=NIC)

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _get(self, nic):
        return self.client.get(reverse("contract-by-nic-ov", kwargs={"nic": nic}))

    def _contract(self, token, status, payment=None):
        contract = Contract.objects.create(
            token=token, holder=self.holder, payment=payment or self.payment
        )
        # update() evita el senyal de baixa (fiances), aliè a aquesta cerca.
        Contract.objects.filter(pk=contract.pk).update(status=status)
        return contract

    def test_finds_contract_by_mandate_reference(self):
        self._contract("C-NIC-1", self.active)

        response = self._get(NIC)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["contract_token"], "C-NIC-1")

    def test_prefers_active_contract_over_newer_terminated_one(self):
        # El contracte de baixa és més recent, però el NIC és del d'alta.
        self._contract("C-NIC-ACTIVE", self.active)
        self._contract("C-NIC-TERMINATED", self.terminated)

        response = self._get(NIC)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["contract_token"], "C-NIC-ACTIVE")

    def test_without_active_contract_returns_most_recent(self):
        self._contract("C-NIC-OLD", self.terminated)
        self._contract("C-NIC-NEW", self.terminated)

        response = self._get(NIC)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["contract_token"], "C-NIC-NEW")

    def test_finds_contract_by_previous_mandate_after_iban_change(self):
        payment = GeneralPayment.objects.create(mandate_id="CTR-NEW-MANDATE")
        GeneralPaymentMandateLog.objects.create(
            general_payment=payment,
            previous_mandate_id="654321000002",
            new_mandate_id="CTR-NEW-MANDATE",
        )
        self._contract("C-NIC-CHANGED", self.active, payment=payment)

        response = self._get("654321000002")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["contract_token"], "C-NIC-CHANGED")

    def test_current_mandate_wins_over_history(self):
        # Un altre pagament havia tingut aquest NIC abans: mana el vigent.
        old_payment = GeneralPayment.objects.create(mandate_id="OTHER-MANDATE")
        GeneralPaymentMandateLog.objects.create(
            general_payment=old_payment,
            previous_mandate_id=NIC,
            new_mandate_id="OTHER-MANDATE",
        )
        self._contract("C-NIC-HISTORY", self.active, payment=old_payment)
        self._contract("C-NIC-CURRENT", self.active)

        response = self._get(NIC)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["contract_token"], "C-NIC-CURRENT")

    def test_active_contract_in_history_wins_over_terminated_with_current_nic(self):
        # Canvi d'IBAN des de l'OV d'un contracte que compartia la forma de
        # pagament amb un de baixa: el d'alta passa a una forma de pagament nova
        # (el NIC queda a l'historial) i el de baixa es queda la referència.
        self._contract("C-NIC-TERMINATED", self.terminated)
        new_payment = GeneralPayment.objects.create(mandate_id="CTR-SPLIT-MANDATE")
        GeneralPaymentMandateLog.objects.create(
            general_payment=new_payment,
            previous_mandate_id=NIC,
            new_mandate_id="CTR-SPLIT-MANDATE",
        )
        self._contract("C-NIC-SPLIT-ACTIVE", self.active, payment=new_payment)

        response = self._get(NIC)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["contract_token"], "C-NIC-SPLIT-ACTIVE")

    def test_unknown_nic_returns_404(self):
        response = self._get("999999999999")

        self.assertEqual(response.status_code, 404)

    def test_invalid_formats_return_400(self):
        for nic in ("12345/1234", "012345/654321/12345678", "12345678901", "1234567890123", "12345678901A"):
            with self.subTest(nic=nic):
                response = self._get(nic)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data, {"error": "Invalid NIC format"})


class BillingContractInvoicesDateFilterOVTests(TestCase):
    """`GET /ov/invoices/` amb `date_from`/`date_to`: filtre per `issue_date`
    (límits inclosos) i la mateixa validació que `/ov/person-invoices/`."""

    CONTRACT_TOKEN = "CTR-DATE-FILTER"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-invoices-date-filter-test", password="not-used"
        )
        # Configuració mínima que llegeixen els senyals del contracte i la factura.
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-1"),
        ):
            if not ConfigProject.objects.filter(token=token).exists():
                ConfigProject.objects.create(token=token, value=value)

        holder = Person.objects.create(
            token="HOLDER-DATE-FILTER", name="Test", surname="Holder"
        )
        contract = Contract.objects.create(token=cls.CONTRACT_TOKEN, holder=holder)
        sent = InvoiceStatus.objects.create(token="3", name="Enviada")
        preinvoice = InvoiceStatus.objects.create(token="1", name="Prefactura")
        for token, issue_date, invoice_status in (
            ("DF-JAN", date(2026, 1, 15), sent),
            ("DF-FEB", date(2026, 2, 15), sent),
            ("DF-MAR", date(2026, 3, 15), sent),
            ("DF-PRE", date(2026, 2, 20), preinvoice),
        ):
            Invoice.objects.create(
                token=token,
                contract=contract,
                status=invoice_status,
                issue_date=issue_date,
            )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _get(self, **params):
        return self.client.get(
            reverse("invoices-ov"), {"contract_token": self.CONTRACT_TOKEN, **params}
        )

    def _tokens(self, response):
        self.assertEqual(response.status_code, 200)
        return {item["invoice_token"] for item in response.data}

    def test_without_dates_returns_whole_history(self):
        self.assertEqual(self._tokens(self._get()), {"DF-JAN", "DF-FEB", "DF-MAR"})

    def test_range_includes_both_limits(self):
        response = self._get(date_from="2026-02-15", date_to="2026-03-15")

        self.assertEqual(self._tokens(response), {"DF-FEB", "DF-MAR"})

    def test_only_date_from(self):
        self.assertEqual(
            self._tokens(self._get(date_from="2026-02-01")), {"DF-FEB", "DF-MAR"}
        )

    def test_only_date_to(self):
        self.assertEqual(
            self._tokens(self._get(date_to="2026-02-14")), {"DF-JAN"}
        )

    def test_range_still_excludes_preinvoices(self):
        response = self._get(date_from="2026-02-01", date_to="2026-02-28")

        self.assertEqual(self._tokens(response), {"DF-FEB"})

    def test_invalid_dates_return_400(self):
        for params in (
            {"date_from": "15/02/2026"},
            {"date_to": "2026-2-1"},
            {"date_from": "2026-02-30"},
            {"date_to": "not-a-date"},
        ):
            with self.subTest(params=params):
                response = self._get(**params)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.data,
                    {"error": "Invalid date format (expected YYYY-MM-DD)"},
                )

    def test_inverted_range_returns_400(self):
        response = self._get(date_from="2026-03-01", date_to="2026-02-01")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data, {"error": "date_from must be before or equal to date_to"}
        )

    def test_unknown_contract_with_valid_dates_returns_404(self):
        response = self.client.get(
            reverse("invoices-ov"),
            {"contract_token": "UNKNOWN", "date_from": "2026-01-01"},
        )

        self.assertEqual(response.status_code, 404)


class InvoiceStatusObjectTests(TestCase):
    """Phase 2: objecte `status` als endpoints de factures, sense alterar
    `invoice_status`."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-invoice-status-test", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-1"),
        ):
            if not ConfigProject.objects.filter(token=token).exists():
                ConfigProject.objects.create(token=token, value=value)

        cls.holder = Person.objects.create(
            token=HOLDER_TOKEN, name="Test", surname="Holder"
        )
        cls.contract = Contract.objects.create(token=PLAIN_TOKEN, holder=cls.holder)

        cls.status = InvoiceStatus.objects.create(token="3", name="Enviada")
        cls.preinvoice_status = InvoiceStatus.objects.create(
            token="1", name="Prefactura"
        )

        cls.invoice = Invoice.objects.create(
            token="INV-001",
            contract=cls.contract,
            status=cls.status,
            issue_date=date(2026, 1, 15),
        )
        cls.invoice_without_status = Invoice.objects.create(
            token="INV-002",
            contract=cls.contract,
            status=None,
            issue_date=date(2026, 1, 16),
        )
        cls.preinvoice = Invoice.objects.create(
            token="INV-003",
            contract=cls.contract,
            status=cls.preinvoice_status,
            issue_date=date(2026, 1, 17),
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _as_dict(self, data):
        return {item["invoice_token"]: item for item in data}

    def test_list_adds_status_object_alongside_invoice_status(self):
        response = self.client.get(
            reverse("invoices-ov"), {"contract_token": PLAIN_TOKEN}
        )

        self.assertEqual(response.status_code, 200)
        item = self._as_dict(response.data)["INV-001"]
        self.assertEqual(item["invoice_status"], "Enviada")
        self.assertEqual(item["status"], {"token": "3", "name": "Enviada"})

    def test_list_still_excludes_preinvoices(self):
        response = self.client.get(
            reverse("invoices-ov"), {"contract_token": PLAIN_TOKEN}
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("INV-003", self._as_dict(response.data))

    def test_list_status_is_null_without_status(self):
        response = self.client.get(
            reverse("invoices-ov"), {"contract_token": PLAIN_TOKEN}
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self._as_dict(response.data)["INV-002"]["status"])

    def test_detail_adds_status_object(self):
        response = self.client.get(
            reverse("invoice-ov"),
            {"contract_token": PLAIN_TOKEN, "invoice_token": "INV-001"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["invoice_status"], "Enviada")
        self.assertEqual(response.data["status"], {"token": "3", "name": "Enviada"})

    def test_unpayed_invoices_add_status_object(self):
        response = self.client.get(
            reverse("unpayed-invoices-ov"),
            {"contract_token": PLAIN_TOKEN, "statuses": "3"},
        )

        self.assertEqual(response.status_code, 200)
        item = self._as_dict(response.data)["INV-001"]
        self.assertEqual(item["status"], {"token": "3", "name": "Enviada"})

    def test_full_detail_adds_status_object(self):
        response = self.client.get(
            reverse("invoice-detail-by-token-ov", kwargs={"token": "INV-001"})
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["invoice_status"], "Enviada")
        self.assertEqual(response.data["status"], {"token": "3", "name": "Enviada"})

    def _billing_period(self, token):
        response = self.client.get(
            reverse("invoice-detail-by-token-ov", kwargs={"token": token})
        )
        self.assertEqual(response.status_code, 200)
        return response.data["billing_period"]

    def test_billing_period_uses_issue_date_and_null_days_without_readings(self):
        Invoice.objects.filter(pk=self.invoice.pk).update(
            billing_period_year=2025, billing_period_month=10, billing_period_days=90
        )

        self.assertEqual(
            self._billing_period("INV-001"),
            {"year": 2026, "month": 1, "days": None},
        )

    def test_billing_period_days_sum_reading_segments(self):
        first = Reading.objects.create(
            contract=self.contract, reading_date=date(2025, 10, 1)
        )
        second = Reading.objects.create(
            contract=self.contract,
            reading_date=date(2025, 11, 1),
            previous_reading=first,
        )
        third = Reading.objects.create(
            contract=self.contract,
            reading_date=date(2025, 12, 1),
            previous_reading=second,
        )
        control = Reading.objects.create(
            contract=self.contract,
            reading_date=date(2025, 12, 15),
            previous_reading=third,
            is_control=True,
        )
        self.invoice.readings.add(second, third, control)

        self.assertEqual(
            self._billing_period("INV-001"),
            {"year": 2026, "month": 1, "days": 31 + 30},
        )

    def test_billing_period_days_null_when_reading_has_no_previous(self):
        reading = Reading.objects.create(
            contract=self.contract, reading_date=date(2025, 12, 1)
        )
        self.invoice.readings.add(reading)

        self.assertIsNone(self._billing_period("INV-001")["days"])


class InvoicePaymentTypeTokenOVTests(TestCase):
    """`payment_type`: token de la forma de pagament (`payment_type_token_final`)
    al llistat, al detall, a les impagades i a les factures d'una persona.
    Torna `null` si el token no és de cap `PaymentType`, i els tokens vàlids es
    consulten una sola vegada per petició."""

    DNI = "11111111H"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-invoice-payment-type-test", password="not-used"
        )
        cls.user.groups.add(Group.objects.get_or_create(name="ov")[0])
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-1"),
        ):
            if not ConfigProject.objects.filter(token=token).exists():
                ConfigProject.objects.create(token=token, value=value)
        for token in ("DIRECT_DEBIT", "CASH", "BANK_TRANSFER"):
            PaymentType.objects.get_or_create(token=token)

        cls.holder = Person.objects.create(
            token=HOLDER_TOKEN, name="Test", surname="Holder"
        )
        cls.contract = Contract.objects.create(
            token=PLAIN_TOKEN,
            holder=cls.holder,
            status=ContractStatus.objects.create(token="1", name="Alta"),
        )
        cls.status = InvoiceStatus.objects.create(token="3", name="Enviada")

        tokens = {
            "PT-DD": "DIRECT_DEBIT",
            "PT-CASH": "CASH",
            "PT-BT": "BANK_TRANSFER",
            "PT-DASH": "-",
            "PT-TEXT": "Sense pagament configurat",
            "PT-EMPTY": "",
            "PT-NONE": None,
        }
        for index, (invoice_token, payment_token) in enumerate(tokens.items()):
            Invoice.objects.create(
                token=invoice_token,
                serie_final=f"F-{invoice_token}",
                contract=cls.contract,
                status=cls.status,
                issue_date=date(2026, 1, 1) + timedelta(days=index),
                customer_token_final=cls.DNI,
                payment_type_token_final=payment_token,
                payment_type_final="Nom de la forma de pagament",
                total_final=Decimal("100.00"),
                left_to_pay=Decimal("40.00"),
            )
        cls.expected = {
            "PT-DD": "DIRECT_DEBIT",
            "PT-CASH": "CASH",
            "PT-BT": "BANK_TRANSFER",
            "PT-DASH": None,
            "PT-TEXT": None,
            "PT-EMPTY": None,
            "PT-NONE": None,
        }

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    @staticmethod
    def _by_token(items):
        return {item["invoice_token"]: item for item in items}

    @staticmethod
    def _payment_type_queries(queries):
        return [
            q
            for q in queries.captured_queries
            if 'FROM "contract_paymenttype"' in q["sql"]
        ]

    def test_list_returns_payment_type_token_or_null(self):
        response = self.client.get(
            reverse("invoices-ov"), {"contract_token": PLAIN_TOKEN}
        )

        self.assertEqual(response.status_code, 200)
        items = self._by_token(response.data)
        for token, expected in self.expected.items():
            self.assertEqual(items[token]["payment_type"], expected, token)

    def test_list_loads_payment_types_once_per_request(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(
                reverse("invoices-ov"), {"contract_token": PLAIN_TOKEN}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), len(self.expected))
        self.assertEqual(len(self._payment_type_queries(queries)), 1)

    def test_single_invoice_returns_payment_type(self):
        for token, expected in (("PT-CASH", "CASH"), ("PT-DASH", None)):
            response = self.client.get(
                reverse("invoice-ov"),
                {"contract_token": PLAIN_TOKEN, "invoice_token": token},
            )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["payment_type"], expected, token)

    def test_unpaid_invoices_return_payment_type(self):
        response = self.client.get(
            reverse("unpayed-invoices-ov"),
            {"contract_token": PLAIN_TOKEN, "statuses": "3"},
        )

        self.assertEqual(response.status_code, 200)
        items = self._by_token(response.data)
        for token, expected in self.expected.items():
            self.assertEqual(items[token]["payment_type"], expected, token)

    def test_full_detail_returns_payment_type_and_keeps_payment_method(self):
        for token, expected in (
            ("PT-DD", "DIRECT_DEBIT"),
            ("PT-BT", "BANK_TRANSFER"),
            ("PT-TEXT", None),
            ("PT-NONE", None),
        ):
            response = self.client.get(
                reverse("invoice-detail-by-token-ov", kwargs={"token": token})
            )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["payment_type"], expected, token)
            self.assertEqual(
                response.data["payment_method"], "Nom de la forma de pagament"
            )

    def test_full_detail_loads_payment_types_once(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(
                reverse("invoice-detail-by-token-ov", kwargs={"token": "PT-DD"})
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self._payment_type_queries(queries)), 1)

    def test_person_invoices_return_payment_type(self):
        response = self.client.get(reverse("person-invoices-ov"), {"dni": self.DNI})

        self.assertEqual(response.status_code, 200)
        items = self._by_token(
            item
            for group in response.data["results"]
            for item in group["invoices"]
        )
        self.assertEqual(set(items), set(self.expected))
        for token, expected in self.expected.items():
            self.assertEqual(items[token]["payment_type"], expected, token)

    def test_person_invoices_load_payment_types_once_per_request(self):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(
                reverse("person-invoices-ov"), {"dni": self.DNI}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self._payment_type_queries(queries)), 1)


class InvoiceFilterAlignmentTests(TestCase):
    """Phase 2: `/ov/unpayed-invoices/` comparteix els filtres base de
    `/ov/invoices/` (sense pre-factures) i `/ov/invoices/` retorna 404 si el
    contracte no existeix."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-invoice-filters-test", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-6"),
            ("invoice_status_confirmed_token", "2"),
            ("invoice_status_sent_token", "3"),
            ("invoice_status_expired_token", "-1"),
            ("invoice_status_endowment_token", "-3"),
            ("invoice_status_commitment_token", "4"),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={"value": value})

        cls.holder = Person.objects.create(
            token=HOLDER_TOKEN, name="Test", surname="Holder"
        )
        cls.contract = Contract.objects.create(token=PLAIN_TOKEN, holder=cls.holder)

        cls.sent_status = InvoiceStatus.objects.create(token="3", name="Enviada")
        cls.confirmed_status = InvoiceStatus.objects.create(token="2", name="Confirmada")
        cls.preinvoice_status = InvoiceStatus.objects.create(
            token="1", name="Prefactura"
        )
        cls.endowment_status = InvoiceStatus.objects.create(
            token="-3", name="Morosidad"
        )
        cls.commitment_status = InvoiceStatus.objects.create(
            token="4", name="En compromiso"
        )

        cls.sent_invoice = Invoice.objects.create(
            token="INV-001",
            contract=cls.contract,
            status=cls.sent_status,
            issue_date=date(2026, 1, 15),
            left_to_pay=Decimal("25.00"),
        )
        cls.confirmed_invoice = Invoice.objects.create(
            token="INV-002",
            contract=cls.contract,
            status=cls.confirmed_status,
            issue_date=date(2026, 1, 16),
        )
        cls.preinvoice = Invoice.objects.create(
            token="INV-003",
            contract=cls.contract,
            status=cls.preinvoice_status,
            issue_date=date(2026, 1, 17),
        )
        cls.endowment_invoice = Invoice.objects.create(
            token="INV-004",
            contract=cls.contract,
            status=cls.endowment_status,
            issue_date=date(2026, 1, 18),
        )
        cls.commitment_invoice = Invoice.objects.create(
            token="INV-005",
            contract=cls.contract,
            status=cls.commitment_status,
            issue_date=date(2026, 1, 19),
        )
        cls.orphan_invoice = Invoice.objects.create(
            token="INV-ORPHAN",
            contract=None,
            status=cls.sent_status,
            issue_date=date(2026, 1, 18),
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _tokens(self, data):
        return {item["invoice_token"] for item in data}

    def test_unpayed_excludes_preinvoices_with_mixed_statuses(self):
        response = self.client.get(
            reverse("unpayed-invoices-ov"),
            {"contract_token": PLAIN_TOKEN, "statuses": "2,3,1"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._tokens(response.data), {"INV-001", "INV-002"})

    def test_unpayed_preinvoice_only_returns_empty(self):
        response = self.client.get(
            reverse("unpayed-invoices-ov"),
            {"contract_token": PLAIN_TOKEN, "statuses": "1"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])

    def test_unpayed_keeps_statuses_filter(self):
        response = self.client.get(
            reverse("unpayed-invoices-ov"),
            {"contract_token": PLAIN_TOKEN, "statuses": "2"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._tokens(response.data), {"INV-002"})

    def test_unpayed_still_requires_statuses(self):
        response = self.client.get(
            reverse("unpayed-invoices-ov"), {"contract_token": PLAIN_TOKEN}
        )

        self.assertEqual(response.status_code, 400)

    def test_unpaid_mode_uses_configured_unpaid_states(self):
        response = self.client.get(
            reverse("unpayed-invoices-ov"),
            {"contract_token": PLAIN_TOKEN, "unpaid": "true"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self._tokens(response.data),
            {"INV-001", "INV-002", "INV-004", "INV-005"},
        )

    def test_explicit_statuses_take_precedence_over_unpaid_mode(self):
        response = self.client.get(
            reverse("unpayed-invoices-ov"),
            {
                "contract_token": PLAIN_TOKEN,
                "statuses": "2",
                "unpaid": "true",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._tokens(response.data), {"INV-002"})

    def test_unpayed_exc_joined_payment_excludes_invoices_in_active_joined_payment(self):
        from billing.models import JoinedPayment, JoinedPaymentStatus

        JOINED_PENDING = "JP-PENDING"
        ConfigProject.objects.update_or_create(
            token="joined_payment_status_pending_token",
            defaults={"value": JOINED_PENDING},
        )
        joined_status = JoinedPaymentStatus.objects.create(
            token=JOINED_PENDING, name="Pendent"
        )
        payment = Payment.objects.create(
            token="PAY-JP-1", amount=10, invoice=self.sent_invoice
        )
        joined = JoinedPayment.objects.create(
            token="JP-1", number="05000000001", status=joined_status
        )
        joined.payments.add(payment)
        params = {"contract_token": PLAIN_TOKEN, "statuses": "2,3"}

        sense_filtre = self.client.get(reverse("unpayed-invoices-ov"), params)
        amb_filtre = self.client.get(
            reverse("unpayed-invoices-ov"), {**params, "exc_joined_payment": "true"}
        )

        self.assertEqual(self._tokens(sense_filtre.data), {"INV-001", "INV-002"})
        self.assertEqual(amb_filtre.status_code, 200)
        self.assertEqual(self._tokens(amb_filtre.data), {"INV-002"})

    def test_list_unknown_contract_returns_404(self):
        response = self.client.get(
            reverse("invoices-ov"), {"contract_token": "NO-SUCH-TOKEN"}
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Contract not found"})

    def test_unpayed_unknown_contract_returns_404(self):
        response = self.client.get(
            reverse("unpayed-invoices-ov"),
            {"contract_token": "NO-SUCH-TOKEN", "statuses": "3"},
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Contract not found"})


class ConsumptionContractIsolationTests(TestCase):
    """Protecció de dades: amb contractes consecutius al mateix punt de
    subministrament i comptador, els endpoints de consums d'un contracte mai
    retornen lectures d'un altre contracte ni de fora del seu període."""

    OLD_TOKEN = "ISO-OLD"
    NEW_TOKEN = "ISO-NEW"
    EMPTY_TOKEN = "ISO-EMPTY"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-consumption-isolation-test", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-1"),
        ):
            ConfigProject.objects.get_or_create(
                token=token, defaults={"value": value}
            )
        cls.status = ContractStatus.objects.create(token="1", name="Activo")
        cls.sent_status = InvoiceStatus.objects.create(token="3", name="Enviada")
        old_holder = Person.objects.create(token="00000001R", name="Anterior")
        new_holder = Person.objects.create(token="00000002W", name="Nou")

        cls.meter = Meter.objects.create(code="MTR-ISO-1")
        cls.replacement_meter = Meter.objects.create(code="MTR-ISO-2")
        cls.supply_point = SupplyPoint.objects.create(
            token="99999/9999", meter=cls.replacement_meter
        )
        cls.old_contract = Contract.objects.create(
            token=cls.OLD_TOKEN,
            status=cls.status,
            holder=old_holder,
            supply_point_default=cls.supply_point,
        )
        # `update()` evita el senyal de baixa (fiança), aliè a aquest test.
        Contract.objects.filter(pk=cls.old_contract.pk).update(
            termination_date=date(2025, 12, 31)
        )
        cls.old_contract.refresh_from_db()
        cls.new_contract = Contract.objects.create(
            token=cls.NEW_TOKEN,
            status=cls.status,
            holder=new_holder,
            supply_point_default=cls.supply_point,
            registration_date=date(2026, 1, 1),
        )

        old_invoice = cls._invoice("ISO-INV-OLD", cls.old_contract, 2025, 6)
        new_invoice = cls._invoice("ISO-INV-NEW", cls.new_contract, 2026, 3)

        # Lectura de l'anterior titular, facturada al seu contracte.
        cls.old_reading = cls._reading(
            cls.old_contract, cls.meter, date(2025, 6, 30), old_invoice
        )
        # Lectura de l'anterior titular posterior a la seva baixa.
        cls.old_after_termination = cls._reading(
            cls.old_contract, cls.meter, date(2026, 1, 15), old_invoice
        )
        # Lectura del nou titular, amb el comptador original.
        cls.new_reading = cls._reading(
            cls.new_contract, cls.meter, date(2026, 1, 31), new_invoice
        )
        # Lectura del nou titular després del canvi de comptador.
        cls.new_replacement_reading = cls._reading(
            cls.new_contract,
            cls.replacement_meter,
            date(2026, 3, 31),
            new_invoice,
        )
        # Lectura del nou contracte anterior a la seva data d'alta.
        cls.new_before_registration = cls._reading(
            cls.new_contract, cls.meter, date(2025, 12, 15), new_invoice
        )
        # Dada incoherent: lectura de l'anterior contracte vinculada a una
        # factura del nou.
        cls.old_on_new_invoice = cls._reading(
            cls.old_contract, cls.meter, date(2026, 2, 15), new_invoice
        )

        cls.empty_contract = Contract.objects.create(
            token=cls.EMPTY_TOKEN,
            status=cls.status,
            holder=new_holder,
            supply_point_default=cls.supply_point,
            registration_date=date(2026, 6, 1),
        )

    @classmethod
    def _invoice(cls, token, contract, year, month):
        """Create a sent invoice of `contract` for the given billing period."""
        return Invoice.objects.create(
            token=token,
            contract=contract,
            status=cls.sent_status,
            issue_date=date(year, month, 28),
            billing_period_year=year,
            billing_period_month=month,
        )

    @staticmethod
    def _reading(contract, meter, reading_date, invoice):
        """Create a reading of `contract` and bill it in `invoice`."""
        reading = Reading.objects.create(
            contract=contract,
            meter=meter,
            supply_point=contract.supply_point_default,
            reading_date=reading_date,
            reading_value=100.0,
            real_consumption=10.0,
        )
        invoice.readings.add(reading)
        return reading

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _list_ids(self, contract_token, **params):
        """Return the reading ids listed for `contract_token`."""
        response = self.client.get(
            reverse("consumptions-ov"), {"contract_token": contract_token, **params}
        )
        self.assertEqual(response.status_code, 200)
        return [item["id"] for item in response.data["results"]]

    def _csv_ids(self, response):
        """Return the reading ids contained in a CSV download response."""
        content = b"".join(response.streaming_content).decode("utf-8")
        return {int(row["id"]) for row in csv.DictReader(StringIO(content))}

    def test_new_contract_never_lists_previous_contract_readings(self):
        """The new holder sees only their own readings, including the
        replacement meter, and nothing before the registration date."""
        self.assertEqual(
            self._list_ids(self.NEW_TOKEN),
            [self.new_replacement_reading.id, self.new_reading.id],
        )

    def test_date_filter_cannot_reach_previous_contract_readings(self):
        """A wide date range still never returns previous contract readings."""
        self.assertEqual(
            self._list_ids(
                self.NEW_TOKEN, date_from="2000-01-01", date_to="2099-12-31"
            ),
            [self.new_replacement_reading.id, self.new_reading.id],
        )

    def test_old_contract_excludes_readings_after_termination(self):
        """The previous contract only lists readings up to its termination."""
        self.assertEqual(self._list_ids(self.OLD_TOKEN), [self.old_reading.id])

    def test_contract_without_own_readings_returns_empty_list(self):
        """A contract without own billed readings does not fall back to the
        supply point or meter history."""
        response = self.client.get(
            reverse("consumptions-ov"), {"contract_token": self.EMPTY_TOKEN}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 0)
        self.assertEqual(response.data["results"], [])

    def test_period_comes_from_own_contract_invoice(self):
        """The period of a reading comes from the contract's own invoice."""
        response = self.client.get(
            reverse("consumptions-ov"), {"contract_token": self.NEW_TOKEN}
        )

        self.assertEqual(
            {item["period"] for item in response.data["results"]}, {"2026-1T"}
        )

    def test_single_download_of_previous_contract_reading_returns_404(self):
        """Downloading another contract's reading with the new contract
        token is not found."""
        for reading in (self.old_reading, self.old_on_new_invoice):
            with self.subTest(reading=reading.id):
                response = self.client.get(
                    reverse("consumption-download-ov", kwargs={"id": reading.id}),
                    {"contract_token": self.NEW_TOKEN, "format": "csv"},
                )

                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.data, {"error": "Reading not found"})

    def test_bulk_download_with_previous_contract_reading_id_returns_400(self):
        """A previous contract's reading id is rejected as unknown."""
        response = self.client.post(
            reverse("consumptions-download-ov"),
            {
                "contract_token": self.NEW_TOKEN,
                "format": "csv",
                "reading_ids": [self.new_reading.id, self.old_reading.id],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("reading_ids", response.data)

    def test_bulk_download_all_excludes_previous_contract_readings(self):
        """The full export only contains the contract's own readings."""
        response = self.client.post(
            reverse("consumptions-download-ov"),
            {"contract_token": self.NEW_TOKEN, "format": "csv"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self._csv_ids(response),
            {self.new_reading.id, self.new_replacement_reading.id},
        )


class ConsumptionBilledFilterTests(TestCase):
    """Phase 2: els endpoints de consums només retornen consums facturats
    (lectures vinculades a almenys una factura)."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-consumption-billed-test", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-1"),
        ):
            if not ConfigProject.objects.filter(token=token).exists():
                ConfigProject.objects.create(token=token, value=value)

        cls.status = ContractStatus.objects.create(token="1", name="Activo")
        cls.holder = Person.objects.create(
            token=HOLDER_TOKEN, name="Test", surname="Holder"
        )
        cls.meter = Meter.objects.create(code="MTR-TEST")
        cls.supply_point = SupplyPoint.objects.create(token=NIC, meter=cls.meter)
        cls.contract = Contract.objects.create(
            token=PLAIN_TOKEN,
            status=cls.status,
            holder=cls.holder,
            supply_point_default=cls.supply_point,
        )

        cls.billed_reading = Reading.objects.create(
            meter=cls.meter,
            contract=cls.contract,
            reading_date=date(2026, 1, 10),
            reading_value=1250.5,
            real_consumption=12.0,
        )
        cls.unbilled_reading = Reading.objects.create(
            meter=cls.meter,
            contract=cls.contract,
            reading_date=date(2026, 2, 10),
            reading_value=1300.0,
            real_consumption=15.0,
        )

        cls.sent_status = InvoiceStatus.objects.create(token="3", name="Enviada")
        cls.preinvoice_status = InvoiceStatus.objects.create(
            token="1", name="Prefactura"
        )
        cls.invoice = Invoice.objects.create(
            token="INV-001",
            contract=cls.contract,
            status=cls.sent_status,
            issue_date=date(2026, 1, 15),
            billing_period_year=2026,
            billing_period_month=1,
        )
        cls.invoice.readings.add(cls.billed_reading)
        cls.preinvoice = Invoice.objects.create(
            token="INV-002",
            contract=cls.contract,
            status=cls.preinvoice_status,
            issue_date=date(2026, 1, 20),
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _list(self, **params):
        return self.client.get(
            reverse("consumptions-ov"), {"contract_token": PLAIN_TOKEN, **params}
        )

    def _csv_ids(self, response):
        content = b"".join(response.streaming_content).decode("utf-8")
        return {row["id"] for row in csv.DictReader(StringIO(content))}

    def test_list_excludes_unbilled_readings(self):
        response = self._list()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(
            [item["id"] for item in response.data["results"]],
            [self.billed_reading.id],
        )

    def test_list_period_comes_from_linked_invoice(self):
        response = self._list()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["results"][0]["period"], "2026-1T")

    def test_list_date_filter_keeps_billed_only(self):
        response = self._list(date_from="2026-01-01", date_to="2026-12-31")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(
            [item["id"] for item in response.data["results"]],
            [self.billed_reading.id],
        )

    def test_single_download_billed_reading_returns_csv(self):
        response = self.client.get(
            reverse("consumption-download-ov", kwargs={"id": self.billed_reading.id}),
            {"contract_token": PLAIN_TOKEN, "format": "csv"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._csv_ids(response), {str(self.billed_reading.id)})

    def test_single_download_unbilled_reading_returns_404(self):
        response = self.client.get(
            reverse(
                "consumption-download-ov", kwargs={"id": self.unbilled_reading.id}
            ),
            {"contract_token": PLAIN_TOKEN, "format": "csv"},
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Reading not found"})

    def test_bulk_download_date_range_excludes_unbilled(self):
        response = self.client.post(
            reverse("consumptions-download-ov"),
            {"contract_token": PLAIN_TOKEN, "format": "csv"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._csv_ids(response), {str(self.billed_reading.id)})

    def test_bulk_download_reading_ids_silently_excludes_unbilled(self):
        response = self.client.post(
            reverse("consumptions-download-ov"),
            {
                "contract_token": PLAIN_TOKEN,
                "format": "csv",
                "reading_ids": [self.billed_reading.id, self.unbilled_reading.id],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._csv_ids(response), {str(self.billed_reading.id)})

    def test_bulk_download_unknown_reading_id_still_returns_400(self):
        response = self.client.post(
            reverse("consumptions-download-ov"),
            {
                "contract_token": PLAIN_TOKEN,
                "format": "csv",
                "reading_ids": [999999],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)

    def test_billed_consumptions_still_includes_preinvoices(self):
        response = self.client.get(
            reverse("billed-consumptions-ov"), {"contract_token": PLAIN_TOKEN}
        )

        self.assertEqual(response.status_code, 200)
        timestamps = {item["timestamp"] for item in response.data}
        self.assertEqual(timestamps, {"2026-01-15", "2026-01-20"})


class ConsumptionEstimatedReadingValueTests(TestCase):
    """Les lectures estimades es mostren a l'OV com la darrera lectura real
    més el consum estimat acumulat de les estimades seguides."""

    TOKEN = "EST-OV-CTR"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-consumption-estimated-test", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-1"),
        ):
            ConfigProject.objects.get_or_create(token=token, defaults={"value": value})
        status = ContractStatus.objects.create(token="1", name="Activo")
        holder = Person.objects.create(token="00000001R", name="Titular")
        meter = Meter.objects.create(code="MTR-EST-OV")
        supply_point = SupplyPoint.objects.create(token="88888/8888", meter=meter)
        contract = Contract.objects.create(
            token=cls.TOKEN,
            status=status,
            holder=holder,
            supply_point_default=supply_point,
        )
        sent_status = InvoiceStatus.objects.create(token="3", name="Enviada")

        def reading(reading_date, value, calculated, estimated, previous, month):
            created = Reading.objects.create(
                contract=contract,
                meter=meter,
                supply_point=supply_point,
                reading_date=reading_date,
                reading_value=value,
                calculated_value=calculated,
                real_consumption=calculated,
                is_estimated=estimated,
                previous_reading=previous,
            )
            invoice = Invoice.objects.create(
                token=f"EST-OV-INV-{month}",
                contract=contract,
                status=sent_status,
                issue_date=reading_date,
                billing_period_year=reading_date.year,
                billing_period_month=month,
            )
            invoice.readings.add(created)
            return created

        cls.real = reading(date(2026, 1, 31), 100, 20, False, None, 1)
        cls.first_estimate = reading(date(2026, 4, 30), 100, 10, True, cls.real, 4)
        cls.second_estimate = reading(
            date(2026, 7, 31), 100, 15, True, cls.first_estimate, 7
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def test_consumptions_show_accumulated_estimated_value(self):
        response = self.client.get(
            reverse("consumptions-ov"), {"contract_token": self.TOKEN}
        )

        self.assertEqual(response.status_code, 200)
        rows = {item["id"]: item for item in response.data["results"]}
        self.assertEqual(rows[self.real.id]["reading"], 100.0)
        self.assertEqual(rows[self.first_estimate.id]["reading"], 110.0)
        self.assertEqual(rows[self.first_estimate.id]["previous_reading"], 100.0)
        self.assertEqual(rows[self.second_estimate.id]["reading"], 125.0)
        self.assertEqual(rows[self.second_estimate.id]["previous_reading"], 110.0)
        self.assertTrue(rows[self.second_estimate.id]["is_estimated"])

    def test_billed_consumptions_show_accumulated_estimated_value(self):
        response = self.client.get(
            reverse("billed-consumptions-ov"), {"contract_token": self.TOKEN}
        )

        self.assertEqual(response.status_code, 200)
        readings = {
            item["timestamp"]: item["consumptions"][0]["reading"]
            for item in response.data
        }
        self.assertEqual(readings["2026-07-31"], Decimal("125"))
        self.assertEqual(readings["2026-01-31"], Decimal("100"))


class ConsumptionPersonDniFilterTests(TestCase):
    """Tiquet 2963: amb `dni`, els endpoints de consums només retornen les
    lectures facturades en factures del contracte on aquella persona és
    titular o pagadora (criteri de `/ov/person-invoices/`). Sense `dni`, o
    buit, tot funciona com abans."""

    TOKEN = "DNI-CTR"
    OTHER_TOKEN = "DNI-OTHER"
    OLD_HOLDER = "00000001R"
    NEW_HOLDER = "00000002W"
    PAYER = "00000003A"
    STRANGER = "00000004G"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-consumption-dni-test", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-1"),
        ):
            ConfigProject.objects.get_or_create(
                token=token, defaults={"value": value}
            )
        status = ContractStatus.objects.create(token="1", name="Activo")
        cls.sent_status = InvoiceStatus.objects.create(token="3", name="Enviada")
        cls.preinvoice_status = InvoiceStatus.objects.create(
            token="1", name="Prefactura"
        )
        holder = Person.objects.create(token=cls.NEW_HOLDER, name="Nou")
        cls.meter = Meter.objects.create(code="MTR-DNI")
        supply_point = SupplyPoint.objects.create(token="88888/8888", meter=cls.meter)
        cls.contract = Contract.objects.create(
            token=cls.TOKEN,
            status=status,
            holder=holder,
            supply_point_default=supply_point,
        )
        cls.other_contract = Contract.objects.create(
            token=cls.OTHER_TOKEN,
            status=status,
            holder=holder,
            supply_point_default=supply_point,
        )

        # Factura de l'antic titular, amb el DNI desat sense normalitzar
        # (dada heretada): ha de coincidir igualment.
        old_invoice = cls._invoice(
            "DNI-INV-OLD", cls.contract, date(2025, 6, 28), customer="0000 0001-r"
        )
        # Factura del titular actual amb un pagador diferent.
        new_invoice = cls._invoice(
            "DNI-INV-NEW",
            cls.contract,
            date(2026, 3, 28),
            customer=cls.NEW_HOLDER,
            payer=cls.PAYER,
        )
        # Prefactura i factura futura de l'antic titular: no compten amb DNI.
        preinvoice = cls._invoice(
            "DNI-INV-PRE",
            cls.contract,
            date(2025, 9, 28),
            customer=cls.OLD_HOLDER,
            status=cls.preinvoice_status,
        )
        future_invoice = cls._invoice(
            "DNI-INV-FUT",
            cls.contract,
            timezone.localdate() + timedelta(days=30),
            customer=cls.OLD_HOLDER,
        )
        # Factura de l'antic titular en un altre contracte.
        other_invoice = cls._invoice(
            "DNI-INV-OTH",
            cls.other_contract,
            date(2025, 6, 28),
            customer=cls.OLD_HOLDER,
        )

        cls.old_reading = cls._reading(cls.contract, date(2025, 6, 30), old_invoice)
        cls.new_reading = cls._reading(cls.contract, date(2026, 3, 31), new_invoice)
        cls.pre_reading = cls._reading(cls.contract, date(2025, 9, 30), preinvoice)
        cls.future_reading = cls._reading(
            cls.contract, date(2025, 12, 31), future_invoice
        )
        cls.other_reading = cls._reading(
            cls.other_contract, date(2025, 6, 30), other_invoice
        )

    @classmethod
    def _invoice(cls, token, contract, issue_date, customer, payer=None, status=None):
        return Invoice.objects.create(
            token=token,
            contract=contract,
            status=status or cls.sent_status,
            issue_date=issue_date,
            billing_period_year=issue_date.year,
            billing_period_month=issue_date.month,
            customer_token_final=customer,
            payer_token_final=payer,
        )

    @classmethod
    def _reading(cls, contract, reading_date, invoice):
        reading = Reading.objects.create(
            contract=contract,
            meter=cls.meter,
            reading_date=reading_date,
            reading_value=100.0,
            real_consumption=10.0,
        )
        invoice.readings.add(reading)
        return reading

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _list_ids(self, **params):
        response = self.client.get(
            reverse("consumptions-ov"), {"contract_token": self.TOKEN, **params}
        )
        self.assertEqual(response.status_code, 200)
        return [item["id"] for item in response.data["results"]]

    def _csv_ids(self, response):
        self.assertEqual(response.status_code, 200)
        content = b"".join(response.streaming_content).decode("utf-8")
        return {int(row["id"]) for row in csv.DictReader(StringIO(content))}

    def _single(self, reading, **params):
        return self.client.get(
            reverse("consumption-download-ov", kwargs={"id": reading.id}),
            {"contract_token": self.TOKEN, "format": "csv", **params},
        )

    def _bulk(self, **body):
        return self.client.post(
            reverse("consumptions-download-ov"),
            {"contract_token": self.TOKEN, "format": "csv", **body},
            format="json",
        )

    @property
    def all_ids(self):
        """Lectures facturades del contracte, sense filtre de persona."""
        return [
            self.new_reading.id,
            self.future_reading.id,
            self.pre_reading.id,
            self.old_reading.id,
        ]

    def test_without_dni_behaviour_is_unchanged(self):
        self.assertEqual(self._list_ids(), self.all_ids)

    def test_blank_dni_is_ignored(self):
        self.assertEqual(self._list_ids(dni=""), self.all_ids)
        self.assertEqual(self._list_ids(dni=" - . "), self.all_ids)

    def test_previous_holder_sees_only_their_readings(self):
        """L'antic titular veu les seves lectures (DNI desat sense normalitzar),
        però no les prefactures, les factures futures ni les del nou titular."""
        self.assertEqual(self._list_ids(dni="00000001-r"), [self.old_reading.id])

    def test_current_holder_sees_only_their_readings(self):
        self.assertEqual(self._list_ids(dni=self.NEW_HOLDER), [self.new_reading.id])

    def test_payer_different_from_holder_sees_their_readings(self):
        self.assertEqual(self._list_ids(dni=self.PAYER), [self.new_reading.id])

    def test_dni_without_invoices_in_contract_returns_empty_list(self):
        response = self.client.get(
            reverse("consumptions-ov"),
            {"contract_token": self.TOKEN, "dni": self.STRANGER},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 0)
        self.assertEqual(response.data["results"], [])

    def test_dni_never_reaches_other_contracts(self):
        self.assertNotIn(self.other_reading.id, self._list_ids(dni=self.OLD_HOLDER))

    def test_period_comes_from_person_invoice(self):
        response = self.client.get(
            reverse("consumptions-ov"),
            {"contract_token": self.TOKEN, "dni": self.OLD_HOLDER},
        )

        self.assertEqual(response.data["results"][0]["period"], "2025-2T")

    def test_reading_in_invoices_of_two_people_takes_each_period(self):
        """Una lectura facturada en dues factures de persones diferents surt un
        sol cop per a cadascuna, amb el període de la seva factura."""
        old_invoice = self._invoice(
            "DNI-INV-SHARED-OLD",
            self.contract,
            date(2025, 3, 28),
            customer=self.OLD_HOLDER,
        )
        new_invoice = self._invoice(
            "DNI-INV-SHARED-NEW",
            self.contract,
            date(2025, 10, 28),
            customer=self.NEW_HOLDER,
        )
        shared = self._reading(self.contract, date(2025, 3, 31), old_invoice)
        new_invoice.readings.add(shared)

        for dni, period in (
            (self.OLD_HOLDER, "2025-1T"),
            (self.NEW_HOLDER, "2025-4T"),
        ):
            response = self.client.get(
                reverse("consumptions-ov"),
                {"contract_token": self.TOKEN, "dni": dni},
            )
            rows = [row for row in response.data["results"] if row["id"] == shared.id]
            self.assertEqual(len(rows), 1, dni)
            self.assertEqual(rows[0]["period"], period, dni)

    def test_single_download_with_dni(self):
        response = self._single(self.old_reading, dni=self.OLD_HOLDER)
        self.assertEqual(self._csv_ids(response), {self.old_reading.id})

        response = self._single(self.new_reading, dni=self.OLD_HOLDER)
        self.assertEqual(response.status_code, 404)

        response = self._single(self.new_reading, dni="")
        self.assertEqual(self._csv_ids(response), {self.new_reading.id})

    def test_bulk_download_with_dni(self):
        self.assertEqual(
            self._csv_ids(self._bulk(dni=self.OLD_HOLDER)), {self.old_reading.id}
        )
        self.assertEqual(
            self._csv_ids(
                self._bulk(
                    dni=self.PAYER,
                    reading_ids=[self.old_reading.id, self.new_reading.id],
                )
            ),
            {self.new_reading.id},
        )
        self.assertEqual(self._csv_ids(self._bulk(dni="")), set(self.all_ids))
        self.assertEqual(self._csv_ids(self._bulk(dni=None)), set(self.all_ids))


class SepaDocumentUploadTests(TestCase):
    """Phase 2: `upload-sepa-signed` desa el mandat al gestor documental i el
    vincula a la forma de pagament del contracte."""

    @classmethod
    def setUpClass(cls):
        cls._storage_dir = tempfile.mkdtemp()
        cls._storage_override = override_settings(
            DOCUMENT_STORAGE_PATH=cls._storage_dir
        )
        cls._storage_override.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._storage_override.disable()
        shutil.rmtree(cls._storage_dir, ignore_errors=True)

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-sepa-upload-test", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
        ):
            if not ConfigProject.objects.filter(token=token).exists():
                ConfigProject.objects.create(token=token, value=value)

        cls.status = ContractStatus.objects.create(token="1", name="Activo")
        cls.holder = Person.objects.create(
            token=HOLDER_TOKEN, name="Test", surname="Holder"
        )
        cls.person_bank = PersonBank.objects.create(
            person=cls.holder, dni=HOLDER_TOKEN, iban="ES12345678901234567890"
        )
        cls.payment_type = PaymentType.objects.create(token="DIRECT_DEBIT")
        cls.payment = GeneralPayment.objects.create(
            token="GP-001", type=cls.payment_type, IBAN=cls.person_bank
        )
        cls.contract = Contract.objects.create(
            token=PLAIN_TOKEN,
            status=cls.status,
            holder=cls.holder,
            payment=cls.payment,
        )

    def setUp(self):
        # El límit d'intents (150/min) va per cache i persisteix entre proves
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _upload(
        self,
        filename="sepa_mandate.pdf",
        content=b"%PDF-1.4 test mandate",
        iban="ES12345678901234567890",
        contract_token=PLAIN_TOKEN,
    ):
        return self.client.post(
            reverse(
                "upload-sepa-signed-ov", kwargs={"contract_token": contract_token}
            ),
            {
                "sepa": SimpleUploadedFile(
                    filename, content, content_type="application/pdf"
                ),
                "iban": iban,
            },
            format="multipart",
        )

    def test_upload_returns_201_with_unchanged_body(self):
        response = self._upload()

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            response.data, {"contract_token": PLAIN_TOKEN, "success": True}
        )

    def test_upload_archives_document_and_links_it_to_payment(self):
        response = self._upload()

        self.assertEqual(response.status_code, 201)
        document = Document.objects.get(
            entity="SEPA", field="CONTRACT", entity_id=self.payment.id
        )
        self.assertEqual(document.service, "hdd")
        self.assertEqual(document.document_name, "sepa_mandate.pdf")
        self.assertTrue(os.path.exists(document.location))
        with open(document.location, "rb") as stored:
            self.assertEqual(stored.read(), b"%PDF-1.4 test mandate")

        linked = GeneralPaymentSepaDocument.objects.get(
            general_payment=self.payment
        )
        self.assertEqual(linked.file_id, document.id)
        self.assertTrue(linked.checked)

    def test_reupload_replaces_mandate_and_versions_document(self):
        self._upload(content=b"%PDF-1.4 " + b"first")
        response = self._upload(content=b"%PDF-1.4 " + b"second")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            GeneralPaymentSepaDocument.objects.filter(
                general_payment=self.payment
            ).count(),
            1,
        )
        documents = Document.objects.filter(
            entity="SEPA", field="CONTRACT", entity_id=self.payment.id
        ).order_by("version")
        self.assertEqual(
            list(documents.values_list("version", flat=True)), [1, 2]
        )
        linked = GeneralPaymentSepaDocument.objects.get(
            general_payment=self.payment
        )
        self.assertEqual(linked.file_id, documents.last().id)
        self.assertEqual(linked.file.parent_document_id, documents.first().id)
        self.assertTrue(linked.checked)

    def test_upload_locks_payment_before_calculating_document_version(self):
        from documentmanager.utils.main_utils import upload_document

        outer_savepoints = list(connection.savepoint_ids)
        with CaptureQueriesContext(connection) as queries:
            def upload_with_lock(*args, **kwargs):
                self.assertEqual(len(connection.savepoint_ids), len(outer_savepoints) + 1)
                self.assertTrue(any(
                    '"billing_generalpayment"' in query["sql"]
                    and "FOR UPDATE" in query["sql"]
                    for query in queries.captured_queries
                ))
                return upload_document(*args, **kwargs)

            with patch("ov.views.upload_document", side_effect=upload_with_lock):
                response = self._upload()

        self.assertEqual(response.status_code, 201)

    def test_upload_rejects_iban_changed_before_payment_lock(self):
        new_bank = PersonBank.objects.create(
            person=self.holder, iban="ES00000000000000000000", name="New holder"
        )
        select_for_update = GeneralPayment.objects.select_for_update

        def change_before_lock():
            GeneralPayment.objects.filter(pk=self.payment.pk).update(IBAN=new_bank)
            return select_for_update()

        with patch(
            "ov.views.GeneralPayment.objects.select_for_update", side_effect=change_before_lock
        ), patch("ov.views.upload_document") as upload:
            response = self._upload()

        self.assertEqual(response.status_code, 400)
        upload.assert_not_called()
        self.assertFalse(Document.objects.filter(entity="SEPA").exists())

    def test_upload_uses_iban_and_folder_from_locked_payment(self):
        from documentmanager.utils.main_utils import upload_document

        new_bank = PersonBank.objects.create(
            person=self.holder, iban="ES00000000000000000000", name="New holder"
        )
        select_for_update = GeneralPayment.objects.select_for_update

        def change_before_lock():
            GeneralPayment.objects.filter(pk=self.payment.pk).update(IBAN=new_bank)
            return select_for_update()

        with patch(
            "ov.views.GeneralPayment.objects.select_for_update", side_effect=change_before_lock
        ), patch("ov.views.upload_document", wraps=upload_document) as upload:
            response = self._upload(iban=new_bank.iban)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(upload.call_args.args[5], "NEW_HOLDER")

    def test_update_iban_locks_and_modifies_reloaded_payment(self):
        from ov.serializers import UpdateBillingDataOVIBANSerializer

        ConfigProject.objects.update_or_create(
            token="direct_debit_token", defaults={"value": "DIRECT_DEBIT"}
        )
        contract = Contract.objects.select_related("payment__IBAN").get(pk=self.contract.pk)
        current_bank = PersonBank.objects.create(
            person=self.holder, iban="ES00000000000000000000", name="Current holder"
        )
        GeneralPayment.objects.filter(pk=self.payment.pk).update(
            IBAN=current_bank, dir3="concurrent change"
        )
        serializer = UpdateBillingDataOVIBANSerializer(data={
            "iban": "es11111111111111111111", "nif": self.holder.token,
            "iban_holder_name": "New holder", "iban_holder_dni": self.holder.token,
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)
        outer_savepoints = list(connection.savepoint_ids)
        save = PersonBank.save

        with CaptureQueriesContext(connection) as queries:
            def save_with_payment_lock(bank, *args, **kwargs):
                self.assertEqual(len(connection.savepoint_ids), len(outer_savepoints) + 1)
                self.assertTrue(any(
                    '"billing_generalpayment"' in query["sql"] and "FOR UPDATE" in query["sql"]
                    for query in queries.captured_queries
                ))
                return save(bank, *args, **kwargs)

            with patch.object(PersonBank, "save", save_with_payment_lock):
                updated = serializer.update(contract, serializer.validated_data)

        self.payment.refresh_from_db()
        current_bank.refresh_from_db()
        self.person_bank.refresh_from_db()
        self.assertEqual(self.payment.IBAN.iban, "ES11111111111111111111")
        self.assertEqual(updated.payment.IBAN_id, self.payment.IBAN_id)
        self.assertEqual(self.payment.dir3, "concurrent change")
        self.assertFalse(current_bank.is_active)
        self.assertFalse(current_bank.is_default)
        self.assertIsNotNone(current_bank.deactivated_at)
        self.assertTrue(self.person_bank.is_active)
        change = ContractDataChange.objects.get(contract=self.contract)
        self.assertEqual(change.previous_payment_id, current_bank.pk)
        self.assertEqual(change.new_payment_id, self.payment.IBAN_id)

    def test_failed_link_replacement_rolls_back_new_document_and_keeps_old_link(self):
        self.assertEqual(self._upload(content=b"%PDF-1.4 " + b"original").status_code, 201)
        original = GeneralPaymentSepaDocument.objects.get(general_payment=self.payment)
        document_ids = list(Document.objects.values_list("pk", flat=True))

        with patch(
            "ov.views.GeneralPaymentSepaDocument.objects.create",
            side_effect=RuntimeError("link replacement failed"),
        ), self.assertRaisesMessage(RuntimeError, "link replacement failed"):
            self._upload(content=b"%PDF-1.4 " + b"replacement")

        self.assertEqual(list(Document.objects.values_list("pk", flat=True)), document_ids)
        self.assertEqual(
            GeneralPaymentSepaDocument.objects.get(general_payment=self.payment).pk,
            original.pk,
        )

    def test_reupload_with_different_filename_replaces_link(self):
        self._upload(filename="first.pdf")
        response = self._upload(filename="second.pdf")

        self.assertEqual(response.status_code, 201)
        linked = GeneralPaymentSepaDocument.objects.get(
            general_payment=self.payment
        )
        self.assertEqual(linked.file.document_name, "second.pdf")

    def test_reupload_keeps_version_chain_for_existing_document(self):
        from documentmanager.utils.main_utils import upload_document

        legacy = upload_document(
            SimpleUploadedFile("sepa_mandate.pdf", b"legacy mandate"),
            "SEPA", "CONTRACT", self.payment.id, self.payment.token,
            "SEPA", "hdd", "sepa_mandate.pdf",
        )
        GeneralPaymentSepaDocument.objects.create(
            general_payment=self.payment, file=legacy, checked=True
        )

        response = self._upload(content=b"%PDF-1.4 " + b"replacement mandate")

        self.assertEqual(response.status_code, 201)
        document = GeneralPaymentSepaDocument.objects.get(
            general_payment=self.payment
        ).file
        self.assertEqual(document.version, 2)
        self.assertEqual(document.parent_document_id, legacy.pk)
        self.assertEqual(document.document_name, "sepa_mandate(2).pdf")
        self.assertEqual(
            os.path.dirname(document.location),
            os.path.join(os.path.dirname(legacy.location), str(self.payment.id)),
        )
        with open(legacy.location, "rb") as stored:
            self.assertEqual(stored.read(), b"legacy mandate")

    def test_same_filename_for_different_payments_preserves_each_version(self):
        other_payment = GeneralPayment.objects.create(
            token="GP-002", type=self.payment_type, IBAN=self.person_bank
        )
        other_contract = Contract.objects.create(
            token="OTHER-SEPA-CONTRACT", holder=self.holder, payment=other_payment
        )
        self.assertEqual(self._upload(content=b"%PDF-1.4 " + b"first").status_code, 201)
        self.assertEqual(self._upload(content=b"%PDF-1.4 " + b"second").status_code, 201)
        self.assertEqual(
            self._upload(
                content=b"%PDF-1.4 " + b"other", contract_token=other_contract.token
            ).status_code,
            201,
        )

        documents = Document.objects.filter(
            entity="SEPA", field="CONTRACT", entity_id=self.payment.id
        ).order_by("version")
        other_document = GeneralPaymentSepaDocument.objects.get(
            general_payment=other_payment
        ).file
        all_documents = [*documents, other_document]
        self.assertEqual(len({doc.location for doc in all_documents}), 3)
        for document, content in zip(all_documents, (b"%PDF-1.4 first", b"%PDF-1.4 second", b"%PDF-1.4 other")):
            with open(document.location, "rb") as stored:
                self.assertEqual(stored.read(), content)
        self.assertEqual(other_document.version, 1)

    def test_iban_mismatch_returns_400_without_storing_document(self):
        before = Document.objects.count()

        response = self._upload(iban="ES00000000000000000000")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Document.objects.count(), before)
        self.assertFalse(
            GeneralPaymentSepaDocument.objects.filter(
                general_payment=self.payment
            ).exists()
        )

    def test_unknown_contract_returns_404(self):
        response = self._upload(contract_token="NO-SUCH-TOKEN")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Contract not found"})

    def test_invalid_extension_returns_400(self):
        response = self._upload(filename="mandate.exe")

        self.assertEqual(response.status_code, 400)
        self.assertIn("sepa", response.data)

    def test_missing_fields_returns_400(self):
        response = self.client.post(
            reverse(
                "upload-sepa-signed-ov", kwargs={"contract_token": PLAIN_TOKEN}
            ),
            {},
            format="multipart",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("sepa", response.data)
        self.assertIn("iban", response.data)

    def test_billing_data_reports_sepa_document_state(self):
        url = reverse("billing-data-ov")

        before = self.client.get(url, {"contract_token": PLAIN_TOKEN})
        self.assertEqual(before.status_code, 200)
        self.assertIs(before.data["has_sepa_document"], False)

        self._upload()

        after = self.client.get(url, {"contract_token": PLAIN_TOKEN})
        self.assertEqual(after.status_code, 200)
        self.assertIs(after.data["has_sepa_document"], True)

    def test_billing_data_reports_false_without_payment(self):
        contract = Contract.objects.create(token="87654321", holder=self.holder)

        response = self.client.get(
            reverse("billing-data-ov"), {"contract_token": contract.token}
        )

        self.assertEqual(response.status_code, 200)
        self.assertIs(response.data["has_sepa_document"], False)

    def test_contact_data_reports_sepa_document_state(self):
        url = reverse("contact-data-ov")

        before = self.client.get(url, {"contract_token": PLAIN_TOKEN})
        self.assertEqual(before.status_code, 200)
        self.assertIs(before.data["has_sepa_document"], False)

        self._upload()

        after = self.client.get(url, {"contract_token": PLAIN_TOKEN})
        self.assertEqual(after.status_code, 200)
        self.assertIs(after.data["has_sepa_document"], True)

    def test_contract_detail_reports_sepa_document_state(self):
        url = reverse(
            "contract-detail-by-token-ov", kwargs={"token": PLAIN_TOKEN}
        )

        before = self.client.get(url)
        self.assertEqual(before.status_code, 200)
        self.assertIs(before.data["has_sepa_document"], False)

        self._upload()

        after = self.client.get(url)
        self.assertEqual(after.status_code, 200)
        self.assertIs(after.data["has_sepa_document"], True)

    def test_download_sepa_signed_returns_404_before_upload(self):
        response = self.client.get(
            reverse("sepa-signed-ov", kwargs={"contract_token": PLAIN_TOKEN})
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "SEPA document not found"})

    def test_download_sepa_signed_returns_archived_file(self):
        self._upload(content=b"%PDF-1.4 archived mandate")

        response = self.client.get(
            reverse("sepa-signed-ov", kwargs={"contract_token": PLAIN_TOKEN})
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"%PDF-1.4 archived mandate")
        self.assertIn("sepa_mandate.pdf", response["Content-Disposition"])

    def test_download_sepa_signed_returns_404_when_storage_returns_none(self):
        self._upload()

        with patch("ov.views.download_document", return_value=None):
            response = self.client.get(
                reverse("sepa-signed-ov", kwargs={"contract_token": PLAIN_TOKEN})
            )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "SEPA document not found"})

    def test_download_sepa_signed_unknown_contract_returns_404(self):
        response = self.client.get(
            reverse("sepa-signed-ov", kwargs={"contract_token": "NO-SUCH-TOKEN"})
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Contract not found"})

    def test_download_sepa_signed_without_file_returns_404(self):
        GeneralPaymentSepaDocument.objects.create(
            general_payment=self.payment, file=None
        )

        response = self.client.get(
            reverse("sepa-signed-ov", kwargs={"contract_token": PLAIN_TOKEN})
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "SEPA document not found"})


class DictionaryEndpointsTests(TestCase):
    """Diccionaris `token`/`name` per al frontal OV: estats de contracte,
    formes de pagament, estats de factura i tarifes de tràmits actives."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-dictionary-test", password="not-used"
        )
        cls.status_late = ContractStatus.objects.create(
            token="2", name="Inactivo", position=2
        )
        cls.status_first = ContractStatus.objects.create(
            token="1", name="Activo", position=1
        )
        cls.payment_late = PaymentType.objects.create(
            token="BANK_TRANSFER", name="Transferència", position=2
        )
        cls.payment_first = PaymentType.objects.create(
            token="DIRECT_DEBIT", name="Domiciliació", position=1, is_default=True
        )
        cls.invoice_status_late = InvoiceStatus.objects.create(
            token="-1", name="Vencida", position=2
        )
        cls.invoice_status_first = InvoiceStatus.objects.create(
            token="0", name="Pagada", position=1
        )
        # Creats desordenats per verificar l'ordre alfabètic per `name`.
        cls.crt_b = ContractRequestType.objects.create(
            token="dict-test-b", name="Zeta tipus", is_active=True
        )
        cls.crt_a = ContractRequestType.objects.create(
            token="dict-test-a",
            name="Alfa tipus",
            is_active=True,
            has_persons=True,
        )
        ContractRequestType.objects.create(
            token="dict-test-off", name="Beta inactiu", is_active=False
        )
        rate_reg = PriceRate.objects.create(
            token="dict-rate-reg", name="Alta", is_active=True
        )
        rate_water = PriceRate.objects.create(
            token="dict-rate-water", name="Aigua", is_active=True
        )
        rate_cn = PriceRate.objects.create(
            token="dict-rate-cn", name="Canvi de nom", is_active=True
        )
        rate_off = PriceRate.objects.create(
            token="dict-rate-off", name="Inactiva", is_active=False
        )
        product_general = Product.objects.create(name="Producte alta general")
        product_blank = Product.objects.create(name="Producte alta buit")
        rate_general = PriceRate.objects.create(
            token="dict-rate-general",
            name="GENERAL",
            is_active=True,
            product=product_general,
        )
        rate_blank = PriceRate.objects.create(
            token="dict-rate-blank", name="  ", is_active=True, product=product_blank
        )
        # Cost de les tarifes de contractació i de canvi de nom: imports
        # fixos (dos conceptes al canvi de nom per comprovar-ne la suma).
        for rate, prices in ((rate_reg, (50.0,)), (rate_cn, (20.5, 4.25))):
            billing_range = BillingRange.objects.create(
                price_rate=rate, start=date(2026, 1, 1), is_active=True
            )
            for index, price in enumerate(prices):
                LineItemType.objects.create(
                    billing_range=billing_range,
                    token=f"{rate.token}-lit-{index}",
                    name=f"Concepte {index}",
                    price=price,
                )
            rate.billing_range_active = billing_range
            rate.save(update_fields=["billing_range_active"])
        cls.crt_b.registration_price_rates.set([rate_general, rate_blank])
        cls.crt_a.registration_price_rates.set([rate_reg, rate_off])
        cls.crt_a.price_rates.set([rate_water, rate_off])
        cls.crt_a.change_of_name_registration_price_rates.set(
            [rate_cn, rate_off]
        )
        cls.origin_recurring = ProductOrigin.objects.create(
            id=1, token="aigua", name="Subministrament periòdic"
        )
        cls.origin_connection = ProductOrigin.objects.create(
            id=2, token="escomesa", name="Acometida"
        )
        cls.origin_meter = ProductOrigin.objects.create(
            id=4, token="contracte", name="Contractació"
        )
        cls.origin_admin = ProductOrigin.objects.create(
            id=5, token="altres", name="Altres tràmits"
        )
        cls.product_procedure = Product.objects.create(
            token="TASA-ACOMETIDA",
            name="DCHOS.ACOMETIDA",
            origin=cls.origin_meter,
        )
        cls.product_meter = Product.objects.create(
            token="TASA-CONTADOR",
            name="CONTADOR - ALTA PUNTO SUMINISTRO",
            origin=cls.origin_meter,
        )
        cls.product_admin = Product.objects.create(
            token="TASA-POLIZA",
            name="FORM.POLIZA ENGANCHE: EN 1ª CONTRATACION",
            origin=cls.origin_meter,
        )
        cls.product_connection = Product.objects.create(
            token="TASA-ESCOMESA",
            name="DCHOS.ESCOMESA",
            origin=cls.origin_connection,
        )
        cls.product_other = Product.objects.create(
            token="TASA-ALTRES", name="ALTRES TRAMITS", origin=cls.origin_admin
        )
        cls.tariff_connection = PriceRate.objects.create(
            token="TR-CONN",
            name="Tarifa escomesa",
            is_active=True,
            product=cls.product_connection,
        )
        cls.tariff_other = PriceRate.objects.create(
            token="TR-OTHER",
            name="Tarifa altres",
            is_active=True,
            product=cls.product_other,
        )
        cls.product_recurring = Product.objects.create(
            token="AIGUA-POTABLE", name="Aigua potable", origin=cls.origin_recurring
        )
        cls.tariff_inactive = PriceRate.objects.create(
            token="TR-OFF", name="Tarifa Z", is_active=False,
            product=cls.product_procedure,
        )

        cls.tariff_variable = cls._tariff_with_range(
            "TR-VAR", "Tarifa A", product=cls.product_procedure
        )
        caliber_interval = PriceInterval.objects.create(
            token="PI-DM-MET", units="dm_met"
        )
        LineItemType.objects.create(
            billing_range=cls.tariff_variable.billing_range_active,
            token="LIT-VAR",
            name="Alta per calibre",
            price_interval=caliber_interval,
        )
        PriceIntervalStretch.objects.create(
            price_interval=caliber_interval,
            name_stretch="Calibre 13",
            stretch=1,
            end_stretch=13,
            price=45.0,
        )
        PriceIntervalStretch.objects.create(
            price_interval=caliber_interval,
            name_stretch="Calibre 20",
            stretch=14,
            end_stretch=20,
            price=78.5,
        )

        cls.tariff_fixed = cls._tariff_with_range(
            "TR-FIXED", "Tarifa B", product=cls.product_procedure
        )
        LineItemType.objects.create(
            billing_range=cls.tariff_fixed.billing_range_active,
            token="LIT-FIX",
            name="Fiança",
            price=100.0,
        )

        cls.tariff_mixed = cls._tariff_with_range(
            "TR-MIXED", "Tarifa C", product=cls.product_admin
        )
        mixed_range = cls.tariff_mixed.billing_range_active
        LineItemType.objects.create(
            billing_range=mixed_range,
            token="LIT-MIX-FIX",
            name="Canon",
            price=3.5,
        )
        consumption_interval = PriceVariableInterval.objects.create(
            token="PVI-M3", units="m3"
        )
        LineItemType.objects.create(
            billing_range=mixed_range,
            token="LIT-MIX-VAR",
            name="Consum",
            price_variable=consumption_interval,
        )
        PriceVariableIntervalStretch.objects.create(
            price_variable_interval=consumption_interval,
            name_stretch="Bloc 1",
            stretch=1,
            end_stretch=10,
            price=0.5,
        )

        cls.tariff_general_name = cls._tariff_with_range(
            "TR-GENERAL", "GENERAL", product=cls.product_procedure
        )
        cls.tariff_blank_name = cls._tariff_with_range(
            "TR-EMPTY", "", product=cls.product_meter
        )
        cls.tariff_recurring = PriceRate.objects.create(
            token="TR-REC",
            name="Tarifa periòdica aigua",
            is_active=True,
            product=cls.product_recurring,
        )
        cls.tariff_no_product = PriceRate.objects.create(
            token="TR-NOPROD", name="Tarifa sense producte", is_active=True
        )
        cls.origin_supply = ProductOrigin.objects.create(
            id=3, token="subministrament", name="Subministrament"
        )
        cls.product_supply = Product.objects.create(
            token="BROSSES", name="Brosses", origin=cls.origin_supply
        )
        cls.tariff_supply = PriceRate.objects.create(
            token="TR-SUPPLY",
            name="Taxa periòdica brosses",
            is_active=True,
            product=cls.product_supply,
        )

    @classmethod
    def _tariff_with_range(cls, token, name, product=None):
        tariff = PriceRate.objects.create(
            token=token, name=name, is_active=True, product=product
        )
        billing_range = BillingRange.objects.create(
            price_rate=tariff, start=date(2026, 1, 1), is_active=True
        )
        tariff.billing_range_active = billing_range
        tariff.save(update_fields=["billing_range_active"])
        return tariff

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _tariffs_by_token(self):
        response = self.client.get(
            reverse("procedure-tariffs-dictionary-ov")
        )

        self.assertEqual(response.status_code, 200)
        return {item["token"]: item for item in response.data}

    def test_contract_statuses_returns_token_and_name_ordered_by_position(self):
        response = self.client.get(
            reverse("contract-statuses-dictionary-ov")
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data,
            [
                {"token": "1", "name": "Activo"},
                {"token": "2", "name": "Inactivo"},
            ],
        )
        self.assertEqual(set(response.data[0]), {"token", "name"})

    def test_payment_types_returns_token_and_name_ordered_by_position(self):
        response = self.client.get(reverse("payment-types-dictionary-ov"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data,
            [
                {"token": "DIRECT_DEBIT", "name": "Domiciliació"},
                {"token": "BANK_TRANSFER", "name": "Transferència"},
            ],
        )
        self.assertEqual(set(response.data[0]), {"token", "name"})

    def test_invoice_statuses_returns_token_and_name_ordered_by_position(self):
        response = self.client.get(
            reverse("invoice-statuses-dictionary-ov")
        )

        self.assertEqual(response.status_code, 200)
        by_token = {item["token"]: item for item in response.data}
        self.assertEqual(by_token["0"], {"token": "0", "name": "Pagada"})
        self.assertEqual(by_token["-1"], {"token": "-1", "name": "Vencida"})
        tokens = [item["token"] for item in response.data]
        self.assertLess(tokens.index("0"), tokens.index("-1"))
        self.assertEqual(set(response.data[0]), {"token", "name"})

    def test_procedure_tariffs_returns_active_tariffs_ordered_by_name(self):
        response = self.client.get(
            reverse("procedure-tariffs-dictionary-ov")
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["token"] for item in response.data],
            ["TR-EMPTY", "TR-GENERAL", "TR-VAR", "TR-FIXED", "TR-MIXED"],
        )
        self.assertEqual(
            set(response.data[0]),
            {"token", "name", "type_price", "price", "price_table", "components"},
        )
        self.assertNotIn("is_bail", response.data[0])
        self.assertNotIn("is_return_fee", response.data[0])

    def test_fixed_tariff_returns_price_and_no_price_table(self):
        fixed = self._tariffs_by_token()["TR-FIXED"]

        self.assertEqual(fixed["type_price"], "fixed")
        self.assertEqual(fixed["price"], 100.0)
        self.assertIsNone(fixed["price_table"])
        self.assertEqual(len(fixed["components"]), 1)
        self.assertEqual(fixed["components"][0]["token"], "LIT-FIX")
        self.assertEqual(fixed["components"][0]["type_price"], "fixed")
        self.assertEqual(fixed["components"][0]["price"], 100.0)
        self.assertIsNone(fixed["components"][0]["price_table"])

    def test_variable_tariff_returns_caliber_price_table(self):
        variable = self._tariffs_by_token()["TR-VAR"]

        self.assertEqual(variable["type_price"], "variable")
        self.assertIsNone(variable["price"])
        self.assertEqual(
            variable["price_table"],
            {
                "units": "dm_met",
                "stretches": [
                    {
                        "name": "Calibre 13",
                        "min": 1,
                        "max": 13,
                        "price": 45.0,
                        "proportional_price": None,
                    },
                    {
                        "name": "Calibre 20",
                        "min": 14,
                        "max": 20,
                        "price": 78.5,
                        "proportional_price": None,
                    },
                ],
            },
        )
        self.assertEqual(len(variable["components"]), 1)
        self.assertEqual(
            variable["components"][0]["price_table"]["units"], "dm_met"
        )

    def test_mixed_tariff_sums_fixed_components_and_keeps_breakdown(self):
        mixed = self._tariffs_by_token()["TR-MIXED"]

        self.assertEqual(mixed["type_price"], "variable")
        self.assertEqual(mixed["price"], 3.5)
        self.assertEqual(mixed["price_table"]["units"], "m3")
        self.assertEqual(len(mixed["components"]), 2)
        by_token = {item["token"]: item for item in mixed["components"]}
        self.assertEqual(by_token["LIT-MIX-FIX"]["type_price"], "fixed")
        self.assertEqual(by_token["LIT-MIX-FIX"]["price"], 3.5)
        self.assertEqual(by_token["LIT-MIX-VAR"]["type_price"], "variable")
        self.assertIsNone(by_token["LIT-MIX-VAR"]["price"])
        self.assertEqual(
            by_token["LIT-MIX-VAR"]["price_table"]["units"], "m3"
        )

    def test_inactive_tariff_excluded(self):
        self.assertNotIn("TR-OFF", self._tariffs_by_token())

    def test_recurring_billing_product_excluded(self):
        tariffs = self._tariffs_by_token()

        self.assertIn("TR-FIXED", tariffs)
        self.assertNotIn("TR-REC", tariffs)

    def test_supply_origin_product_excluded(self):
        self.assertNotIn("TR-SUPPLY", self._tariffs_by_token())

    def test_connection_and_other_origin_products_excluded(self):
        tariffs = self._tariffs_by_token()

        self.assertNotIn("TR-CONN", tariffs)
        self.assertNotIn("TR-OTHER", tariffs)

    def test_only_procedure_origin_rates_returned(self):
        self.assertEqual(
            set(self._tariffs_by_token()),
            {"TR-EMPTY", "TR-GENERAL", "TR-VAR", "TR-FIXED", "TR-MIXED"},
        )

    def test_tariff_without_product_excluded(self):
        self.assertNotIn("TR-NOPROD", self._tariffs_by_token())

    def test_generic_name_falls_back_to_product_name(self):
        tariffs = self._tariffs_by_token()

        self.assertEqual(tariffs["TR-GENERAL"]["name"], "DCHOS.ACOMETIDA")

    def test_blank_name_falls_back_to_product_name(self):
        tariffs = self._tariffs_by_token()

        self.assertEqual(
            tariffs["TR-EMPTY"]["name"], "CONTADOR - ALTA PUNTO SUMINISTRO"
        )

    def test_non_generic_name_is_kept(self):
        tariffs = self._tariffs_by_token()

        self.assertEqual(tariffs["TR-FIXED"]["name"], "Tarifa B")

    def _request_types_by_token(self):
        response = self.client.get(
            reverse("contract-request-types-dictionary-ov")
        )
        self.assertEqual(response.status_code, 200)
        return response, {
            item["token"]: item
            for item in response.data
            if item["token"].startswith("dict-test-")
        }

    def test_contract_request_types_returns_only_active_ordered_by_name(self):
        response, ours = self._request_types_by_token()

        self.assertEqual(list(ours), ["dict-test-a", "dict-test-b"])
        self.assertNotIn("dict-test-off", ours)
        self.assertEqual(
            set(response.data[0]),
            {
                "token",
                "name",
                "has_persons",
                "registration_tariffs",
                "water_tariffs",
                "change_of_name_tariffs",
                "registration_price",
                "change_of_name_price",
            },
        )
        names = [item["name"] or "" for item in response.data]
        self.assertEqual(names, sorted(names))

    def test_contract_request_types_return_has_persons(self):
        _, ours = self._request_types_by_token()

        self.assertIs(ours["dict-test-a"]["has_persons"], True)
        self.assertIs(ours["dict-test-b"]["has_persons"], False)

    def test_contract_request_types_return_active_tariffs_by_relation(self):
        _, ours = self._request_types_by_token()
        populated = ours["dict-test-a"]

        self.assertEqual(
            [dict(r) for r in populated["registration_tariffs"]],
            [
                {
                    "token": "dict-rate-reg",
                    "name": "Alta",
                    "type_price": "fixed",
                    "price": 50.0,
                }
            ],
        )
        # Les tarifes d'aigua són periòdiques: sense preu.
        self.assertEqual(
            [dict(r) for r in populated["water_tariffs"]],
            [{"token": "dict-rate-water", "name": "Aigua"}],
        )
        self.assertEqual(
            [dict(r) for r in populated["change_of_name_tariffs"]],
            [
                {
                    "token": "dict-rate-cn",
                    "name": "Canvi de nom",
                    "type_price": "fixed",
                    "price": 24.75,
                }
            ],
        )

    def test_contract_request_types_return_package_prices(self):
        _, ours = self._request_types_by_token()
        populated = ours["dict-test-a"]

        self.assertEqual(populated["registration_price"], 50.0)
        self.assertEqual(populated["change_of_name_price"], 24.75)

    def test_contract_request_types_sum_several_fixed_tariffs(self):
        self.crt_a.registration_price_rates.add(
            PriceRate.objects.get(token="TR-FIXED")
        )

        _, ours = self._request_types_by_token()

        self.assertEqual(ours["dict-test-a"]["registration_price"], 150.0)

    def test_contract_request_types_without_fixed_price_return_null_total(
        self,
    ):
        # Tarifa per trams (calibre): el total depèn del punt de subministrament.
        self.crt_a.registration_price_rates.add(
            PriceRate.objects.get(token="TR-VAR")
        )

        _, ours = self._request_types_by_token()
        populated = ours["dict-test-a"]

        self.assertIsNone(populated["registration_price"])
        by_token = {
            item["token"]: item for item in populated["registration_tariffs"]
        }
        self.assertEqual(by_token["TR-VAR"]["type_price"], "variable")
        self.assertIsNone(by_token["TR-VAR"]["price"])
        self.assertEqual(by_token["dict-rate-reg"]["price"], 50.0)
        # Les tarifes sense cap concepte tampoc tenen preu: total null.
        self.assertIsNone(ours["dict-test-b"]["registration_price"])

    def test_contract_request_types_without_tariffs_return_empty_lists(self):
        _, ours = self._request_types_by_token()
        empty = ours["dict-test-b"]

        self.assertEqual(empty["water_tariffs"], [])
        self.assertEqual(empty["change_of_name_tariffs"], [])
        self.assertEqual(empty["change_of_name_price"], 0)

    def test_contract_request_types_resolve_generic_tariff_names_from_product(
        self,
    ):
        _, ours = self._request_types_by_token()

        self.assertEqual(
            [
                (r["token"], r["name"])
                for r in ours["dict-test-b"]["registration_tariffs"]
            ],
            [
                ("dict-rate-blank", "Producte alta buit"),
                ("dict-rate-general", "Producte alta general"),
            ],
        )

    def test_contract_request_types_query_count_does_not_grow(self):
        url = reverse("contract-request-types-dictionary-ov")

        with CaptureQueriesContext(connection) as before:
            self.client.get(url)
        extra = ContractRequestType.objects.create(
            token="dict-test-c", name="Gamma tipus", is_active=True
        )
        # Una tarifa amb període actiu, una sense període seleccionat i una
        # sense cap període: el càlcul del preu no ha de fer més consultes.
        fallback_rate = PriceRate.objects.create(
            token="dict-rate-fallback", name="Reserva", is_active=True
        )
        fallback_range = BillingRange.objects.create(
            price_rate=fallback_rate, start=date(2026, 1, 1), is_active=True
        )
        LineItemType.objects.create(
            billing_range=fallback_range,
            token="dict-rate-fallback-lit",
            name="Concepte reserva",
            price=7.5,
        )
        extra.registration_price_rates.set(
            PriceRate.objects.filter(
                token__in=["dict-rate-reg", "dict-rate-general"]
            )
        )
        extra.change_of_name_registration_price_rates.set([fallback_rate])
        with CaptureQueriesContext(connection) as after:
            response = self.client.get(url)

        self.assertEqual(len(before), len(after))
        added = next(
            item for item in response.data if item["token"] == "dict-test-c"
        )
        # El preu de la tarifa sense període seleccionat surt del període
        # actiu de reserva.
        self.assertEqual(added["change_of_name_price"], 7.5)

    def test_dictionary_endpoints_require_authentication(self):
        anonymous = APIClient()

        for name in (
            "contract-statuses-dictionary-ov",
            "payment-types-dictionary-ov",
            "invoice-statuses-dictionary-ov",
            "procedure-tariffs-dictionary-ov",
            "contract-request-types-dictionary-ov",
            "contract-termination-types-dictionary-ov",
        ):
            with self.subTest(endpoint=name):
                self.assertEqual(anonymous.get(reverse(name)).status_code, 401)


class PropertiesOVTests(TestCase):
    """`GET /ov/properties/?search=` — autocompletat d'adreces de propietats
    actives amb el resultat paginat i l'adreça ja formatada."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-properties-test", password="not-used"
        )
        street_type = StreetType.objects.create(
            abbreviation="C", name="Carrer"
        )
        city = City.objects.create(token="CITY-08001", name="Barcelona")
        postal_code = PostalCode.objects.create(code="08001")
        cls.street_major = Street.objects.create(
            name="Major", type=street_type, city=city
        )
        number = StreetNumber.objects.create(street=cls.street_major, number=123)
        cls.property = Property.objects.create(
            token="PR-001",
            name="Edifici Major",
            address_street=cls.street_major,
            address_street_number=number,
            address_postal_code=postal_code,
            address_city=city,
            is_active=True,
        )
        cls.other = Property.objects.create(
            token="PR-002",
            name="Casal Petit",
            cadastral="CAD-999",
            address_street=Street.objects.create(name="Petit"),
            address_postal_code=postal_code,
            address_city=city,
            is_active=True,
        )
        cls.inactive = Property.objects.create(
            token="PR-OFF",
            name="Major inactiva",
            address_street=cls.street_major,
            address_postal_code=postal_code,
            address_city=city,
            is_active=False,
        )
        street_type_cr = StreetType.objects.create(
            abbreviation="CR", name=""
        )
        street_cr = Street.objects.create(
            name="Sant Miquel", type=street_type_cr, city=city
        )
        cls.cr_property = Property.objects.create(
            token="PR-CR",
            name="CR/SANT MIQUEL, 33",
            address_street=street_cr,
            address_street_number=StreetNumber.objects.create(
                street=street_cr, number=33
            ),
            address_postal_code=postal_code,
            address_city=city,
            is_active=True,
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _search(self, term, **params):
        return self.client.get(
            reverse("properties-ov"), {"search": term, **params}
        )

    def test_search_by_street_name_returns_formatted_address(self):
        response = self._search("Major")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["results"],
            [
                {
                    "token": "PR-001",
                    "address": "C. Major, 123, 08001 Barcelona",
                    "street_type": "C",
                    "street_name": "Major",
                    "street_number": 123,
                    "postal_code": "08001",
                    "city": "Barcelona",
                }
            ],
        )

    def test_street_type_amb_abreviatura_buida_retorna_null(self):
        empty_type = StreetType.objects.create(abbreviation="", name="")
        street = Street.objects.create(name="Sense Tipus", type=empty_type)
        Property.objects.create(
            token="PR-EMPTY-TYPE",
            name="Casa sense tipus",
            address_street=street,
            is_active=True,
        )

        response = self._search("Sense Tipus")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 1)
        self.assertIsNone(response.data["results"][0]["street_type"])

    def test_search_by_number_matches_exact_value(self):
        response = self._search("123")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["token"] for item in response.data["results"]], ["PR-001"]
        )

    def test_search_by_postal_code_returns_matching_properties(self):
        response = self._search("08001")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["token"] for item in response.data["results"]],
            ["PR-001", "PR-002", "PR-CR"],
        )

    def test_search_ignores_trailing_dot_in_street_type(self):
        response = self._search("CR.")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["results"],
            [
                {
                    "token": "PR-CR",
                    "address": "CR. Sant Miquel, 33, 08001 Barcelona",
                    "street_type": "CR",
                    "street_name": "Sant Miquel",
                    "street_number": 33,
                    "postal_code": "08001",
                    "city": "Barcelona",
                }
            ],
        )

    def test_structured_address_fields_are_returned_with_legacy_address(self):
        response = self._search("Major")

        self.assertEqual(response.status_code, 200)
        item = response.data["results"][0]
        self.assertEqual(item["address"], "C. Major, 123, 08001 Barcelona")
        self.assertEqual(
            {
                key: item[key]
                for key in (
                    "street_type",
                    "street_name",
                    "street_number",
                    "postal_code",
                    "city",
                )
            },
            {
                "street_type": "C",
                "street_name": "Major",
                "street_number": 123,
                "postal_code": "08001",
                "city": "Barcelona",
            },
        )

    def test_multi_term_search_matches_across_columns(self):
        response = self._search("CR. Sant 33")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item["token"] for item in response.data["results"]], ["PR-CR"]
        )

    def test_punctuation_only_search_returns_400(self):
        response = self._search("...")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"error": "Search must contain at least one valid term"},
        )

    def test_search_matches_property_name_and_cadastral(self):
        self.assertEqual(
            [item["token"] for item in self._search("Casal").data["results"]],
            ["PR-002"],
        )
        self.assertEqual(
            [item["token"] for item in self._search("CAD-999").data["results"]],
            ["PR-002"],
        )

    def test_inactive_properties_are_excluded(self):
        self.assertNotIn(
            "PR-OFF",
            [item["token"] for item in self._search("Major").data["results"]],
        )

    def test_search_is_required(self):
        response = self.client.get(reverse("properties-ov"))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data, {"error": "Search is required"})

    def test_search_requires_at_least_three_characters(self):
        response = self._search("Ma")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"error": "Search must be at least 3 characters"},
        )

    def test_results_use_pagination_envelope(self):
        response = self._search("08001")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.data),
            {"count", "page", "limit", "total_pages", "results"},
        )
        self.assertEqual(response.data["count"], 3)
        self.assertEqual(response.data["page"], 1)
        self.assertEqual(response.data["limit"], 20)
        self.assertEqual(response.data["total_pages"], 1)

    def test_invalid_page_returns_400(self):
        response = self._search("08001", page=99)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data, {"error": "Invalid page"})

    def test_properties_requires_authentication(self):
        anonymous = APIClient()

        response = anonymous.get(reverse("properties-ov"), {"search": "Major"})

        self.assertEqual(response.status_code, 401)


# Claus de tarifes i paquets que porta cada punt de `/ov/addresses/` quan no
# n'hi ha cap
NO_PROCEDURE_INFO = {
    "current_tariffs": [],
    "change_of_name_procedure_types": [],
    "reconnection_procedure_type": None,
    "registration_procedure_type": None,
}


class AddressesOVTests(TestCase):
    """`GET /ov/addresses/?search=` — autocompletat d'adreces dels punts de
    subministrament amb escala, pis i porta, sense duplicats, amb el sufix
    del número, sense distingir accents i sense filtrar per l'estat del
    punt."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-addresses-test", password="not-used"
        )
        cls.user.groups.add(Group.objects.get_or_create(name="ov")[0])
        street_type = StreetType.objects.create(
            abbreviation="C", name="Carrer"
        )
        number_type_n = StreetNumberType.objects.get_or_create(
            type="N", defaults={"description": "Number"}
        )[0]
        country = Country.objects.create(name="Espanya", iso_code="ES")
        city = City.objects.create(token="CITY-ADDR-1", name="Vilanova")
        street_major = Street.objects.create(
            name="Major", type=street_type, city=city
        )
        street_petit = Street.objects.create(name="Petit", city=city)
        street_placa = Street.objects.create(name="Plaça Nova", city=city)
        number_21 = StreetNumber.objects.create(
            street=street_major, number=21, number_type=number_type_n
        )
        # Mateix valor que number_21 però en una altra fila
        number_21_bis = StreetNumber.objects.create(
            street=street_major, number=21, number_type=number_type_n
        )
        number_21a = StreetNumber.objects.create(
            street=street_major,
            number=21,
            number_suffix="A",
            number_type=number_type_n,
        )
        number_sn_b = StreetNumber.objects.create(
            street=street_petit,
            number_suffix="B",
            number_type=StreetNumberType.objects.get_or_create(
                type="SN", defaults={"description": "S/N"}
            )[0],
        )
        cls.finca = Property.objects.create(token="PR-ADDR-1", is_active=True)
        cls.finca_2 = Property.objects.create(token="PR-ADDR-2", is_active=True)

        def make_address(street, number, **fields):
            return Address.objects.create(
                street=street,
                street_number=number,
                city=city,
                country=country,
                postal_code="08800",
                **fields,
            )

        cls.address_2n1a = make_address(
            street_major, number_21, stair="A", floor="2n", door="1a"
        )
        cls.address_1r2a = make_address(
            street_major, number_21, stair="A", floor="1r", door="2a"
        )
        # Una altra fila amb els mateixos valors (com passa a les dades migrades)
        cls.address_1r2a_copy = make_address(
            street_major, number_21_bis, stair="A", floor="1r", door="2a"
        )
        cls.address_baixa = make_address(
            street_major, number_21, stair="B", floor="3r", door="1a"
        )
        cls.address_without_sp = make_address(
            street_major, number_21, stair="C", floor="4t", door="1a"
        )
        cls.address_21a = make_address(street_major, number_21a)
        cls.address_petit = make_address(street_petit, None, floor="Baixos")
        cls.address_placa = make_address(street_placa, None, door="Local")
        cls.address_sn_b = make_address(street_petit, number_sn_b)

        SupplyPoint.objects.create(
            token="SP-ADDR-1", address=cls.address_2n1a, property=cls.finca
        )
        # Dos punts a la mateixa fila d'adreça i un tercer en una fila
        # repetida: ha de sortir un sol cop amb els tres
        SupplyPoint.objects.create(
            token="SP-ADDR-2", address=cls.address_1r2a, property=cls.finca
        )
        SupplyPoint.objects.create(token="SP-ADDR-3", address=cls.address_1r2a)
        SupplyPoint.objects.create(
            token="SP-ADDR-5",
            address=cls.address_1r2a_copy,
            property=cls.finca_2,
        )
        # Punt de baixa: l'adreça també ha de sortir
        SupplyPoint.objects.create(
            token="SP-ADDR-OFF", address=cls.address_baixa, is_active=False
        )
        SupplyPoint.objects.create(token="SP-ADDR-4", address=cls.address_petit)
        SupplyPoint.objects.create(token="SP-ADDR-6", address=cls.address_21a)
        SupplyPoint.objects.create(token="SP-ADDR-7", address=cls.address_placa)
        SupplyPoint.objects.create(token="SP-ADDR-8", address=cls.address_sn_b)

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _search(self, term, **params):
        return self.client.get(
            reverse("addresses-ov"), {"search": term, **params}
        )

    def _addresses(self, response):
        return [item["address"] for item in response.data["results"]]

    def test_street_type_amb_abreviatura_buida_retorna_null(self):
        from coredata.models import Address

        empty_type = StreetType.objects.create(abbreviation="", name="")
        street = Street.objects.create(
            name="Sense Tipus", type=empty_type, city=self.address_2n1a.city
        )
        address = Address.objects.create(
            street=street,
            city=self.address_2n1a.city,
            country=self.address_2n1a.country,
            postal_code="08800",
        )
        SupplyPoint.objects.create(token="SP-ADDR-EMPTY-TYPE", address=address)

        response = self._search("Sense Tipus")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 1)
        self.assertIsNone(response.data["results"][0]["street_type"])

    def test_nucli_surt_sempre_i_separa_els_grups(self):
        from coredata.models import Address

        base = self.address_2n1a
        with_nucli = Address.objects.create(
            street=base.street, street_number=base.street_number, city=base.city,
            country=base.country, postal_code=base.postal_code,
            stair="A", floor="2n", door="1a", nucli="Nucli Alt",
        )
        SupplyPoint.objects.create(token="SP-ADDR-NUCLI", address=with_nucli)

        response = self._search("Major 21 2n")

        self.assertEqual(response.status_code, 200)
        results = response.data["results"]
        # Mateixa adreça visible excepte el nucli: dos grups, no un de fusionat
        self.assertEqual(len(results), 2)
        by_nucli = {item["nucli"]: item for item in results}
        self.assertEqual(set(by_nucli), {None, "Nucli Alt"})
        self.assertEqual(
            by_nucli["Nucli Alt"]["address"],
            "C. Major, 21 Esc. A 2n-1a, Nucli Alt, Vilanova",
        )
        self.assertEqual(
            [sp["token"] for sp in by_nucli["Nucli Alt"]["supply_points"]],
            ["SP-ADDR-NUCLI"],
        )

    def test_nucli_buit_amb_tabulador_i_null_son_el_mateix_grup(self):
        from coredata.models import Address

        base = self.address_2n1a
        values = dict(
            street=base.street, street_number=base.street_number, city=base.city,
            country=base.country, postal_code=base.postal_code, stair="Q", floor="8z", door="9",
        )
        sp_null = Address.objects.create(nucli=None, **values)
        sp_tab = Address.objects.create(nucli="\t", **values)
        sp_vt = Address.objects.create(nucli="\v", **values)
        sp_ff = Address.objects.create(nucli=" \f ", **values)
        SupplyPoint.objects.create(token="SP-ADDR-NULL", address=sp_null)
        SupplyPoint.objects.create(token="SP-ADDR-TAB", address=sp_tab)
        SupplyPoint.objects.create(token="SP-ADDR-VT", address=sp_vt)
        SupplyPoint.objects.create(token="SP-ADDR-FF", address=sp_ff)

        response = self._search("Major 21 8z")

        self.assertEqual(response.status_code, 200)
        results = response.data["results"]
        self.assertEqual(len(results), 1)
        self.assertIsNone(results[0]["nucli"])
        self.assertEqual(
            sorted(sp["token"] for sp in results[0]["supply_points"]),
            ["SP-ADDR-FF", "SP-ADDR-NULL", "SP-ADDR-TAB", "SP-ADDR-VT"],
        )

    def test_cerca_per_nucli(self):
        from coredata.models import Address

        base = self.address_2n1a
        with_nucli = Address.objects.create(
            street=base.street, street_number=base.street_number, city=base.city,
            country=base.country, postal_code=base.postal_code,
            stair="Z", floor="9", door="9", nucli="Pedania Exemple",
        )
        SupplyPoint.objects.create(token="SP-ADDR-NUCLI2", address=with_nucli)

        response = self._search("Pedania")

        self.assertEqual([item["nucli"] for item in response.data["results"]], ["Pedania Exemple"])

    def test_returns_formatted_address_atomic_fields_and_supply_points(self):
        response = self._search("Major 21 2n")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["results"],
            [
                {
                    "address": "C. Major, 21 Esc. A 2n-1a, Vilanova",
                    "street_type": "C",
                    "street_name": "Major",
                    "street_number": 21,
                    "street_number_suffix": None,
                    "stair": "A",
                    "building": None,
                    "floor": "2n",
                    "door": "1a",
                    "address_extra": None,
                    "nucli": None,
                    "postal_code": "08800",
                    "city": "Vilanova",
                    "supply_points": [
                        {
                            "token": "SP-ADDR-1",
                            "property_token": "PR-ADDR-1",
                            "type": None,
                            **NO_PROCEDURE_INFO,
                        }
                    ],
                }
            ],
        )

    def test_same_address_in_several_rows_is_returned_once(self):
        response = self._search("Major 1r")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(
            response.data["results"][0]["supply_points"],
            [
                {
                    "token": "SP-ADDR-2",
                    "property_token": "PR-ADDR-1",
                    "type": None,
                    **NO_PROCEDURE_INFO,
                },
                {
                    "token": "SP-ADDR-3",
                    "property_token": None,
                    "type": None,
                    **NO_PROCEDURE_INFO,
                },
                {
                    "token": "SP-ADDR-5",
                    "property_token": "PR-ADDR-2",
                    "type": None,
                    **NO_PROCEDURE_INFO,
                },
            ],
        )

    def test_includes_inactive_supply_points_and_skips_addresses_without_sp(self):
        response = self._search("Major 21")

        self.assertEqual(response.status_code, 200)
        # Ordre: carrer, número, sufix, escala, pis, porta
        self.assertEqual(
            self._addresses(response),
            [
                str(self.address_1r2a),
                str(self.address_2n1a),
                str(self.address_baixa),
                "C. Major, 21-A, Vilanova",
            ],
        )

    def test_number_suffix_is_shown_and_searchable(self):
        for term in ("Major 21A", "Major 21-A", "Major 21 A"):
            with self.subTest(term=term):
                response = self._search(term)
                self.assertEqual(response.status_code, 200)
                self.assertIn("C. Major, 21-A, Vilanova", self._addresses(response))
        item = self._search("Major 21A").data["results"][0]
        self.assertEqual(
            (item["street_number"], item["street_number_suffix"]), (21, "A")
        )
        # Cercar «21A» no torna el 21 sense sufix
        self.assertEqual(self._search("Major 21A").data["count"], 1)
        # El sufix d'un S/N també es veu
        self.assertIn(
            "Petit, S/N-B, Vilanova", self._addresses(self._search("Petit"))
        )

    def test_search_ignores_accents(self):
        for term in ("Plaça", "Placa", "PLAÇA", "plaça nova"):
            with self.subTest(term=term):
                response = self._search(term)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self._addresses(response), [str(self.address_placa)])

    def test_search_matches_stair_floor_door_city_and_postal_code(self):
        for term, expected in (
            ("Major 21 B", [str(self.address_baixa)]),
            ("Baixos", [str(self.address_petit)]),
            ("Major 3r 1a", [str(self.address_baixa)]),
            ("Petit Vilanova 08800 Baixos", [str(self.address_petit)]),
            ("Local", [str(self.address_placa)]),
        ):
            with self.subTest(term=term):
                response = self._search(term)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self._addresses(response), expected)

    def test_results_are_paginated(self):
        response = self._search("Vilanova", limit=2, page=2)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 7)
        self.assertEqual(response.data["total_pages"], 4)
        self.assertEqual(len(response.data["results"]), 2)

    def test_query_count_does_not_grow_with_results(self):
        def count_queries(term):
            with CaptureQueriesContext(connection) as queries:
                response = self._search(term)
            self.assertEqual(response.status_code, 200)
            return len(response.data["results"]), len(queries)

        one_result, one_queries = count_queries("Major 2n")
        all_results, all_queries = count_queries("Vilanova")

        self.assertEqual((one_result, all_results), (1, 7))
        # Sense N+1: les mateixes consultes per a 1 adreça que per a 7
        self.assertEqual(one_queries, all_queries)

    def test_invalid_search_returns_400(self):
        for term, error in (
            ("", "Search is required"),
            ("ab", "Search must be at least 3 characters"),
            ("...", "Search must contain at least one valid term"),
        ):
            with self.subTest(term=term):
                response = self._search(term)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data, {"error": error})

    def test_requires_authentication(self):
        response = APIClient().get(
            reverse("addresses-ov"), {"search": "Major"}
        )

        self.assertEqual(response.status_code, 401)

    def test_equivalent_number_types_are_returned_once(self):
        """Sense tipus, «N» i «S» es veuen igual: una sola adreça. El número
        amagat d'un S/N tampoc separa adreces ni es pot cercar."""
        city = City.objects.create(token="CITY-ADDR-2", name="Castellet")
        country = Country.objects.get(iso_code="ES")
        street = Street.objects.create(name="Riera", city=city)
        types = {
            code: StreetNumberType.objects.get_or_create(
                type=code, defaults={"description": code}
            )[0]
            for code in ("N", "S", "SN")
        }
        numbers = [
            StreetNumber.objects.create(street=street, number=7),
            StreetNumber.objects.create(
                street=street, number=7, number_type=types["N"]
            ),
            StreetNumber.objects.create(
                street=street, number=7, number_type=types["S"]
            ),
            StreetNumber.objects.create(
                street=street, number=3, number_type=types["SN"]
            ),
            StreetNumber.objects.create(
                street=street, number=4, number_type=types["SN"]
            ),
        ]
        for index, number in enumerate(numbers):
            SupplyPoint.objects.create(
                token=f"SP-RIERA-{index}",
                address=Address.objects.create(
                    street=street,
                    street_number=number,
                    city=city,
                    country=country,
                ),
            )

        response = self._search("Riera Castellet")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [
                (item["address"], [sp["token"] for sp in item["supply_points"]])
                for item in response.data["results"]
            ],
            [
                ("Riera, 7, Castellet", ["SP-RIERA-0", "SP-RIERA-1", "SP-RIERA-2"]),
                # Els S/N (sense número) van després dels números
                ("Riera, S/N, Castellet", ["SP-RIERA-3", "SP-RIERA-4"]),
            ],
        )
        self.assertEqual(self._search("Riera 3").data["count"], 0)
        # El número amagat d'un S/N tampoc es retorna
        self.assertIsNone(response.data["results"][1]["street_number"])

    def test_group_is_matched_as_a_whole(self):
        """Una fila del grup amb `city_name` diferent (que no es mostra perquè
        hi ha població) no parteix el grup en cercar-lo."""
        Address.objects.filter(pk=self.address_1r2a_copy.pk).update(
            city_name="Altrevila"
        )

        self.assertEqual(self._search("Altrevila").data["count"], 0)
        response = self._search("Major 1r Vilanova")
        self.assertEqual(
            [sp["token"] for sp in response.data["results"][0]["supply_points"]],
            ["SP-ADDR-2", "SP-ADDR-3", "SP-ADDR-5"],
        )

    def test_requires_ov_group_or_superuser(self):
        client = APIClient()
        client.force_authenticate(
            User.objects.create_user(username="no-ov", password="not-used")
        )
        self.assertEqual(
            client.get(reverse("addresses-ov"), {"search": "Major"}).status_code,
            403,
        )
        client.force_authenticate(
            User.objects.create_superuser(username="admin-ov", password="not-used")
        )
        self.assertEqual(
            client.get(reverse("addresses-ov"), {"search": "Major"}).status_code,
            200,
        )

    # --- Tarifes actuals i paquets de cada punt ---

    def _setup_packages(self):
        """Paquets d'alta (que l'OV no ofereix mai) i de canvi de titular per
        tipus de punt, amb tarifes periòdiques que no condicionen la
        resolució."""
        def rate(token, **fields):
            return PriceRate.objects.create(token=token, name=token, **fields)

        self.rate_a1, self.rate_a2 = rate("PT-A1"), rate("PT-A2")
        self.rate_b1, self.rate_b2 = rate("PT-B1"), rate("PT-B2")
        self.rate_shared = rate("PT-SH")
        self.rate_off = rate("PT-OFF", is_active=False)
        self.rate_other = rate("PT-OTHER")
        self.family_a = [self.rate_a1, self.rate_a2, self.rate_shared]
        self.family_b = [self.rate_b1, self.rate_b2, self.rate_shared]

        self.type_1 = SupplyPointType.objects.create(token="T1", name="Tipus 1")
        self.type_2 = SupplyPointType.objects.create(token="T2", name="Tipus 2")
        self.type_3 = SupplyPointType.objects.create(token="T3", name="Tipus 3")
        change_order_type = OrderType.objects.create(token="OT-CH", name="Canvi")

        def package(token, rates, point_types=(), change=False, **fields):
            request_type = ContractRequestType.objects.create(
                token=token, name=token, **fields
            )
            request_type.price_rates.set(rates)
            request_type.supply_point_types.set(point_types)
            if change:
                request_type.change_of_name_order_types.set([change_order_type])
            return request_type

        # Les tarifes periòdiques del paquet no intervenen en la resolució
        self.a_1 = package("PK-A-1", self.family_a, [self.type_1])
        self.a_2 = package("PK-A-2", self.family_b, [self.type_2])
        # Sense tipus de punt: no s'ofereix mai
        self.a_exempt = package("PK-A-EX", self.family_a, [self.type_1])
        self.a_change = package(
            "PK-A-CH", self.family_a, [self.type_1, self.type_2], change=True
        )
        self.a_inactive = package(
            "PK-A-OFF", self.family_a, [self.type_1], is_active=False
        )

        for token, value in (
            ("contract_request_finalize_token", "3"),
            ("contract_request_cancel_token", "-1"),
            ("contract_terminated_status", "-1"),
            ("contract_active_token", "1"),
        ):
            ConfigProject.objects.get_or_create(
                token=token, defaults={"value": value}
            )
        self.status_active = ContractStatus.objects.create(token="1", name="Actiu")
        self.status_terminated = ContractStatus.objects.get_or_create(
            token="-1", defaults={"name": "Baixa"}
        )[0]
        self.request_draft = ContractRequestStatus.objects.get_or_create(
            token="1", defaults={"name": "Esborrany"}
        )[0]
        self.request_finalized = ContractRequestStatus.objects.get_or_create(
            token="3", defaults={"name": "Finalitzat"}
        )[0]
        self.request_cancelled = ContractRequestStatus.objects.get_or_create(
            token="-1", defaults={"name": "Cancel·lat"}
        )[0]

    def _point(self, token="SP-ADDR-1"):
        return SupplyPoint.objects.get(token=token)

    def _set_type(self, point_type, token="SP-ADDR-1"):
        SupplyPoint.objects.filter(token=token).update(type=point_type)

    def _contract(self, token, supply_point, rates, **fields):
        """Contracte del punt amb una `ContractPriceRate` activa per tarifa
        (una tarifa pot ser una parella (tarifa, punt) per a un altre punt)."""
        fields.setdefault("status", self.status_active)
        contract = Contract.objects.create(
            token=token, supply_point_default=supply_point, **fields
        )
        for rate in rates:
            rate_point = supply_point
            if isinstance(rate, tuple):
                rate, rate_point = rate
            contract.price_rates.add(
                ContractPriceRate.objects.create(
                    supply_point=rate_point, price_rate=rate, is_active=True
                )
            )
        return contract

    def _info(self, term="Major 21 2n", index=0):
        response = self._search(term)
        self.assertEqual(response.status_code, 200)
        return response.data["results"][0]["supply_points"][index]

    def _tokens(self, key, **kwargs):
        return [package["token"] for package in self._info(**kwargs)[key]]

    def _change_of_name(self, **kwargs):
        return self._tokens("change_of_name_procedure_types", **kwargs)

    def _tariff_tokens(self, **kwargs):
        return [tariff["token"] for tariff in self._info(**kwargs)["current_tariffs"]]

    def test_change_of_name_lists_every_reason(self):
        self._setup_packages()
        second_change = ContractRequestType.objects.create(
            token="PK-A-CH2", name="PK-A-CH2"
        )
        second_change.price_rates.set(self.family_a)
        second_change.supply_point_types.set([self.type_1])
        second_change.change_of_name_order_types.set(
            self.a_change.change_of_name_order_types.all()
        )
        self._contract("CT-PT-CH2", self._point(), self.family_a)
        self._set_type(self.type_1)

        info = self._info()
        self.assertEqual(
            sorted(package["token"] for package in info["change_of_name_procedure_types"]),
            ["PK-A-CH", "PK-A-CH2"],
        )

    def test_package_tariff_name_is_product_and_tariff_name(self):
        self._setup_packages()
        self._contract("CT-PT-NM", self._point(), self.family_a)
        self._set_type(self.type_1)
        product = Product.objects.create(name="CONTADOR")
        rate = PriceRate.objects.create(
            token="PT-NAMED", name="ALTA - 40 mm", product=product
        )
        no_product = PriceRate.objects.create(token="PT-NOPROD", name="Sense")
        general = PriceRate.objects.create(
            token="PT-GEN", name="GENERAL", product=product
        )
        self.a_change.change_of_name_registration_price_rates.set(
            [rate, no_product, general]
        )

        info = self._info()

        change = {
            package["token"]: package for package in info["change_of_name_procedure_types"]
        }["PK-A-CH"]
        self.assertEqual(
            {t["token"]: t["name"] for t in change["change_of_name_tariffs"]},
            {
                "PT-NAMED": "CONTADOR - ALTA - 40 mm",
                "PT-NOPROD": "Sense",
                "PT-GEN": "CONTADOR - GENERAL",
            },
        )

    def test_packages_do_not_repeat_the_water_tariffs(self):
        self._setup_packages()
        self._contract("CT-PT-NW", self._point(), self.family_a)
        self._set_type(self.type_1)

        info = self._info()
        self.assertTrue(info["change_of_name_procedure_types"])
        for package in info["change_of_name_procedure_types"]:
            self.assertNotIn("water_tariffs", package)
            self.assertNotIn("registration_tariffs", package)
            self.assertEqual(
                set(package),
                {
                    "token", "name", "has_persons", "change_of_name_tariffs",
                    "change_of_name_price",
                },
            )

    def test_point_without_contract_has_nothing(self):
        self._setup_packages()

        info = self._info()
        self.assertEqual(
            {key: info[key] for key in NO_PROCEDURE_INFO}, NO_PROCEDURE_INFO
        )

    def test_current_tariffs_are_the_active_ones_of_the_point(self):
        self._setup_packages()
        other_point = self._point("SP-ADDR-6")
        contract = self._contract(
            "CT-PT-1",
            self._point(),
            [self.rate_a1, self.rate_a2, self.rate_off, (self.rate_b1, other_point)],
        )
        contract.price_rates.add(
            ContractPriceRate.objects.create(
                supply_point=self._point(),
                price_rate=self.rate_shared,
                is_active=False,
            )
        )

        tariffs = self._info()["current_tariffs"]

        self.assertEqual(
            [(tariff["token"], tariff["name"]) for tariff in tariffs],
            [("PT-A1", "PT-A1"), ("PT-A2", "PT-A2")],
        )

    def test_current_tariffs_have_the_dictionary_water_tariff_format(self):
        self._setup_packages()
        self._contract("CT-PT-FMT", self._point(), [self.rate_a1])
        dictionary = self.client.get(
            reverse("contract-request-types-dictionary-ov")
        ).data
        water_tariff = next(
            tariff
            for item in dictionary
            for tariff in item["water_tariffs"]
            if tariff["token"] == "PT-A1"
        )

        self.assertEqual(self._info()["current_tariffs"], [water_tariff])

    def _free_package(self, token, point_types=(), change=False, **fields):
        """Paquet sense tarifes periòdiques; `point_types` buit = sense
        restricció de tipus."""
        request_type = ContractRequestType.objects.create(
            token=token, name=token, **fields
        )
        request_type.supply_point_types.set(point_types)
        if change:
            request_type.change_of_name_order_types.set(
                OrderType.objects.filter(token="OT-CH")
            )
        return request_type

    def test_matching_restricted_package_is_offered(self):
        self._setup_packages()
        self._contract("CT-PT-3", self._point(), self.family_a)
        self._set_type(self.type_1)

        self.assertEqual(self._change_of_name(), ["PK-A-CH"])

    def test_restricted_package_of_another_type_is_not_offered(self):
        self._setup_packages()
        self._contract("CT-PT-4", self._point(), self.family_a)
        self._set_type(self.type_3)

        self.assertEqual(self._change_of_name(), [])

    def test_package_without_types_is_never_offered(self):
        self._setup_packages()
        self._free_package("PK-FREE-CH", change=True)
        self._contract("CT-PT-7", self._point(), self.family_a)

        # Cap tipus de punt rep un paquet sense tipus, ni un punt sense tipus
        for point_type in (self.type_3, None):
            self._set_type(point_type)
            self.assertEqual(self._change_of_name(), [])
        # Els paquets amb el seu tipus marcat sí que surten
        self._set_type(self.type_1)
        self.assertEqual(self._change_of_name(), ["PK-A-CH"])

    def test_point_without_type_gets_no_packages(self):
        self._setup_packages()
        self._contract("CT-PT-5", self._point(), self.family_a)

        info = self._info()
        self.assertEqual(info["change_of_name_procedure_types"], [])
        self.assertEqual(len(info["current_tariffs"]), 3)

    def test_change_of_name_is_filtered_by_point_type(self):
        self._setup_packages()
        self._contract("CT-PT-CH", self._point(), self.family_a)

        self._set_type(self.type_2)
        self.assertEqual(self._change_of_name(), ["PK-A-CH"])
        self._set_type(self.type_3)
        self.assertEqual(self._change_of_name(), [])
        self._set_type(None)
        self.assertEqual(self._change_of_name(), [])

    def test_change_of_name_packages_do_not_return_registration_data(self):
        self._setup_packages()
        self._contract("CT-PT-CHF", self._point(), self.family_a)
        self._set_type(self.type_1)
        dictionary = {
            item["token"]: item
            for item in self.client.get(
                reverse("contract-request-types-dictionary-ov")
            ).data
        }

        package = self._info()["change_of_name_procedure_types"][0]

        self.assertEqual(
            set(package),
            {
                "token", "name", "has_persons", "change_of_name_tariffs",
                "change_of_name_price",
            },
        )
        self.assertEqual(
            [(t["token"], t["type_price"], t["price"])
             for t in package["change_of_name_tariffs"]],
            [(t["token"], t["type_price"], t["price"])
             for t in dictionary["PK-A-CH"]["change_of_name_tariffs"]],
        )
        self.assertEqual(
            package["change_of_name_price"],
            dictionary["PK-A-CH"]["change_of_name_price"],
        )

    def test_periodic_tariffs_of_the_package_do_not_matter(self):
        self._setup_packages()
        # El contracte només té una tarifa que cap paquet porta
        self._contract("CT-PT-9", self._point(), [self.rate_other])
        self._set_type(self.type_1)

        info = self._info()
        self.assertEqual(self._change_of_name(), ["PK-A-CH"])
        self.assertEqual(
            [tariff["token"] for tariff in info["current_tariffs"]], ["PT-OTHER"]
        )

    def test_package_without_periodic_tariffs_is_offered(self):
        self._setup_packages()
        self._free_package("PK-NO-WATER-CH", [self.type_3], change=True)
        self._contract("CT-PT-NW2", self._point(), self.family_b)
        self._set_type(self.type_3)

        self.assertEqual(self._change_of_name(), ["PK-NO-WATER-CH"])

    def test_contract_without_active_periodic_rates_has_nothing(self):
        self._setup_packages()
        self._contract("CT-PT-13", self._point(), [self.rate_off])
        # Amb un tipus elegible, l'absència de tarifes actives és l'únic motiu
        self._set_type(self.type_1)

        info = self._info()
        self.assertEqual(
            {key: info[key] for key in NO_PROCEDURE_INFO}, NO_PROCEDURE_INFO
        )

    def test_packages_are_serialized_like_the_dictionary(self):
        self._setup_packages()
        self._contract("CT-PT-14", self._point(), self.family_a)
        self._set_type(self.type_2)
        dictionary = {
            item["token"]: item
            for item in self.client.get(
                reverse("contract-request-types-dictionary-ov")
            ).data
        }

        info = self._info()

        self.assertEqual(
            info["change_of_name_procedure_types"],
            [
                {
                    key: value
                    for key, value in dictionary["PK-A-CH"].items()
                    if key not in (
                        "water_tariffs", "registration_tariffs",
                        "registration_price",
                    )
                }
            ],
        )

    def test_latest_contract_is_used_when_all_are_terminated(self):
        self._setup_packages()
        point = self._point()
        self._contract(
            "CT-PT-OLD", point, self.family_a, registration_date=date(2020, 1, 1),
            status=self.status_terminated,
        )
        self._contract(
            "CT-PT-NEW", point, self.family_b,
            registration_date=date(2021, 1, 1), status=self.status_terminated,
        )
        self._set_type(self.type_1)

        self.assertEqual(self._tariff_tokens(), ["PT-B1", "PT-B2", "PT-SH"])
        # Un punt de baixa no rep canvi de titular
        self.assertEqual(self._change_of_name(), [])

    def test_active_contract_wins_over_a_newer_terminated_one(self):
        self._setup_packages()
        point = self._point()
        self._contract(
            "CT-PT-ACT", point, self.family_a, registration_date=date(2020, 1, 1)
        )
        self._contract(
            "CT-PT-TERM", point, self.family_b,
            registration_date=date(2021, 1, 1), status=self.status_terminated,
        )
        self._set_type(self.type_1)

        self.assertEqual(self._tariff_tokens(), ["PT-A1", "PT-A2", "PT-SH"])
        self.assertEqual(self._change_of_name(), ["PK-A-CH"])

    def test_contract_without_date_is_older_than_one_with_date(self):
        self._setup_packages()
        point = self._point()
        self._contract(
            "CT-PT-DATED", point, self.family_b, registration_date=date(2019, 1, 1)
        )
        self._contract("CT-PT-UNDATED", point, self.family_a)
        self._set_type(self.type_1)

        self.assertEqual(self._tariff_tokens(), ["PT-B1", "PT-B2", "PT-SH"])

    def test_contract_linked_through_supply_points_counts(self):
        self._setup_packages()
        point = self._point()
        contract = self._contract("CT-PT-M2M", self._point("SP-ADDR-6"), [])
        for rate in self.family_b:
            contract.price_rates.add(
                ContractPriceRate.objects.create(
                    supply_point=point, price_rate=rate, is_active=True
                )
            )
        contract.supply_points.set([point])
        self._set_type(self.type_1)

        self.assertEqual(self._tariff_tokens(), ["PT-B1", "PT-B2", "PT-SH"])
        self.assertEqual(self._change_of_name(), ["PK-A-CH"])

    def _open_request(self, token, request_type=None, point=None, **fields):
        fields.setdefault("status", self.request_draft)
        fields.setdefault("is_active", True)
        fields.setdefault("supply_point_default", point or self._point())
        return ContractRequest.objects.create(
            token=token, type=request_type, **fields
        )

    def _open_package(self):
        package = self._info()["registration_procedure_type"]
        return package["token"] if package else None

    def test_open_request_offers_its_package_and_keeps_current_tariffs(self):
        self._setup_packages()
        point = self._point()
        self._contract("CT-PT-15", point, self.family_a)
        self._set_type(self.type_1)
        self._open_request("RQ-PT-1", self.a_exempt, point)

        info = self._info()
        self.assertEqual(info["registration_procedure_type"]["token"], "PK-A-EX")
        self.assertEqual(
            set(info["registration_procedure_type"]),
            {"token", "name", "has_persons", "registration_tariffs", "registration_price"},
        )
        self.assertEqual(info["change_of_name_procedure_types"], [])
        self.assertIsNone(info["reconnection_procedure_type"])
        self.assertEqual(len(info["current_tariffs"]), 3)

    def test_open_request_linked_through_supply_points_offers_its_package(self):
        self._setup_packages()
        point = self._point()
        self._contract("CT-PT-16", point, self.family_a)
        self._set_type(self.type_1)
        contract_request = self._open_request(
            "RQ-PT-2", self.a_exempt, supply_point_default=None
        )
        contract_request.supply_points.set([point])

        self.assertEqual(self._open_package(), "PK-A-EX")
        self.assertEqual(self._change_of_name(), [])

    def test_open_request_has_priority_over_an_active_contract(self):
        self._setup_packages()
        point = self._point()
        self._contract("CT-PT-18", point, self.family_a)
        self._set_type(self.type_1)
        self.assertEqual(self._change_of_name(), ["PK-A-CH"])
        self.assertIsNone(self._open_package())
        self._open_request("RQ-PT-3", self.a_2, point)

        info = self._info()
        self.assertEqual(info["registration_procedure_type"]["token"], "PK-A-2")
        self.assertEqual(info["change_of_name_procedure_types"], [])
        self.assertIsNone(info["reconnection_procedure_type"])

    def test_open_request_has_priority_over_reconnection(self):
        self._reconnection_setup()
        self._cut()
        self._open_request("RQ-PT-RC", self.a_exempt)

        info = self._info()
        self.assertIsNone(info["reconnection_procedure_type"])
        self.assertEqual(info["registration_procedure_type"]["token"], "PK-A-EX")

    def test_open_request_package_does_not_depend_on_the_point_type(self):
        self._setup_packages()
        point = self._point()
        self._contract("CT-PT-19", point, self.family_a)
        # Paquet sense cap tipus de punt marcat, i punt sense tipus
        free = self._free_package("PK-OPEN-FREE")
        self._set_type(None)
        self._open_request("RQ-PT-4", free, point)
        self.assertEqual(self._open_package(), "PK-OPEN-FREE")
        # Paquet marcat només amb un altre tipus
        self._set_type(self.type_3)
        self._open_request("RQ-PT-5", self.a_1, point, requested_at=timezone.now())
        self.assertEqual(self._open_package(), "PK-A-1")

    def test_open_request_package_ignores_the_meter(self):
        self._registration_setup()
        old = self._free_package("PK-OPEN-OLD", [self.type_1])
        old.meter_calibers.set([self.caliber_big])
        # Comptador antic d'un altre calibre i sense dades: igualment el paquet
        self._meter(caliber=self.caliber_small, installation_at=date(2000, 1, 1))
        self._open_request("RQ-PT-6", old)
        self.assertEqual(self._open_package(), "PK-OPEN-OLD")

    def test_open_request_of_change_of_name_type_uses_registration_format(self):
        self._setup_packages()
        point = self._point()
        self._contract("CT-PT-20", point, self.family_a)
        self._set_type(self.type_1)
        self._open_request("RQ-PT-7", self.a_change, point)

        package = self._info()["registration_procedure_type"]
        self.assertEqual(package["token"], "PK-A-CH")
        self.assertIn("registration_tariffs", package)
        self.assertIn("registration_price", package)
        self.assertNotIn("change_of_name_tariffs", package)

    def test_open_request_without_usable_type_offers_no_package(self):
        self._setup_packages()
        point = self._point()
        self._contract("CT-PT-21", point, self.family_a)
        self._set_type(self.type_1)
        no_token = self._free_package("PK-OPEN-NOTOKEN", [self.type_1])
        ContractRequestType.objects.filter(pk=no_token.pk).update(token="")
        for token, request_type in (
            ("RQ-PT-NT", None),
            ("RQ-PT-IN", self.a_inactive),
            ("RQ-PT-TK", no_token),
        ):
            self._open_request(token, request_type, point)

        info = self._info()
        self.assertIsNone(info["registration_procedure_type"])
        # Segueix bloquejat: sense canvi de titular, amb les tarifes actuals
        self.assertEqual(info["change_of_name_procedure_types"], [])
        self.assertEqual(len(info["current_tariffs"]), 3)

    def test_most_recent_usable_open_request_wins(self):
        self._setup_packages()
        point = self._point()
        self._contract("CT-PT-22", point, self.family_a)
        self._set_type(self.type_1)
        now = timezone.now()
        self._open_request(
            "RQ-PT-OLD", self.a_1, point, requested_at=now - timedelta(days=10)
        )
        self._open_request(
            "RQ-PT-MID", self.a_2, point, requested_at=now - timedelta(days=5)
        )
        self.assertEqual(self._open_package(), "PK-A-2")

        # La més recent sense tipus no és utilitzable: cau a la següent
        self._open_request("RQ-PT-NEW", None, point, requested_at=now)
        self.assertEqual(self._open_package(), "PK-A-2")

        # Tipus inactiu a la més recent: també cau a la següent
        self._open_request(
            "RQ-PT-NEWEST", self.a_inactive, point,
            requested_at=now + timedelta(days=1),
        )
        self.assertEqual(self._open_package(), "PK-A-2")

    def test_open_requests_without_date_fall_back_to_the_highest_id(self):
        self._setup_packages()
        point = self._point()
        self._contract("CT-PT-23", point, self.family_a)
        self._set_type(self.type_1)
        self._open_request("RQ-PT-ND1", self.a_1, point)
        self._open_request("RQ-PT-ND2", self.a_2, point)
        self.assertEqual(self._open_package(), "PK-A-2")
        # Amb data, passa per davant de les sense
        self._open_request(
            "RQ-PT-D", self.a_1, point, requested_at=timezone.now()
        )
        self.assertEqual(self._open_package(), "PK-A-1")

    def test_open_requests_from_both_links_are_ordered_together(self):
        self._setup_packages()
        point = self._point()
        self._contract("CT-PT-24", point, self.family_a)
        self._set_type(self.type_1)
        now = timezone.now()
        self._open_request(
            "RQ-PT-DEF", self.a_1, point, requested_at=now - timedelta(days=3)
        )
        linked = self._open_request(
            "RQ-PT-M2M", self.a_2, supply_point_default=None, requested_at=now
        )
        linked.supply_points.set([point])
        self.assertEqual(self._open_package(), "PK-A-2")

    def test_open_request_on_a_point_without_contract_offers_nothing(self):
        self._setup_packages()
        self._set_type(self.type_1)
        self._open_request("RQ-PT-NC", self.a_1)

        info = self._info()
        self.assertIsNone(info["registration_procedure_type"])
        self.assertEqual(info["current_tariffs"], [])

    def test_finalized_cancelled_or_inactive_request_does_not_block(self):
        self._setup_packages()
        point = self._point()
        self._contract("CT-PT-17", point, self.family_a)
        self._set_type(self.type_1)
        for token, status, is_active in (
            ("RQ-PT-FIN", self.request_finalized, True),
            ("RQ-PT-CAN", self.request_cancelled, True),
            ("RQ-PT-OFF", self.request_draft, False),
        ):
            ContractRequest.objects.create(
                token=token, supply_point_default=point,
                status=status, is_active=is_active,
            )

        self.assertEqual(self._change_of_name(), ["PK-A-CH"])

    def test_number_of_queries_does_not_depend_on_the_number_of_points(self):
        self._setup_packages()
        self._contract("CT-PT-Q1", self._point("SP-ADDR-2"), self.family_a)
        self._set_type(self.type_1, token="SP-ADDR-2")

        with CaptureQueriesContext(connection) as one_point:
            response = self._search("Major 21 1r")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"][0]["supply_points"]), 3)

        # Mateixa adreça, ara amb diversos punts amb contracte, tipus,
        # famílies i sol·licitud oberta diferents
        self._contract("CT-PT-Q2", self._point("SP-ADDR-3"), self.family_b)
        self._set_type(self.type_2, token="SP-ADDR-3")
        self._contract("CT-PT-Q3", self._point("SP-ADDR-5"), [self.rate_shared])
        self._open_request(
            "RQ-PT-Q", self.a_change, self._point("SP-ADDR-5"),
            requested_at=timezone.now(),
        )
        self._open_request("RQ-PT-Q2", self.a_1, self._point("SP-ADDR-5"))
        linked = self._open_request(
            "RQ-PT-Q3", self.a_2, supply_point_default=None
        )
        linked.supply_points.set([self._point("SP-ADDR-3")])
        with CaptureQueriesContext(connection) as several_points:
            response = self._search("Major 21 1r")
        points = response.data["results"][0]["supply_points"]
        self.assertEqual(
            [
                [p["token"] for p in sp["change_of_name_procedure_types"]]
                for sp in points
            ],
            [["PK-A-CH"], [], []],
        )
        self.assertEqual(
            [
                sp["registration_procedure_type"]
                and sp["registration_procedure_type"]["token"]
                for sp in points
            ],
            [None, "PK-A-2", "PK-A-CH"],
        )
        self.assertEqual(len(one_point), len(several_points))

        # Una pàgina amb diverses adreces tampoc afegeix consultes
        with CaptureQueriesContext(connection) as many_addresses:
            self.assertEqual(self._search("Major").status_code, 200)
        self.assertEqual(len(one_point), len(many_addresses))


    # --- Alta d'un punt de baixa (edat i calibre del comptador) ---

    def _registration_setup(self):
        """Punt de baixa del tipus 1 amb un paquet d'alta sense calibre (alta
        sense comptador), un per al calibre gran i un de canvi de titular."""
        self._setup_packages()
        self.caliber_small = MeterCaliber.objects.create(token="CAL-S", name="Petit")
        self.caliber_big = MeterCaliber.objects.create(token="CAL-B", name="Gran")
        self.reg_new = self._free_package("PK-REG-NEW", [self.type_1])
        self.reg_old = self._free_package("PK-REG-OLD", [self.type_1])
        self.reg_old.meter_calibers.set([self.caliber_big])
        # Els paquets d'alta de `_setup_packages` no són candidats d'aquests casos
        for package in (self.a_1, self.a_2, self.a_exempt):
            package.supply_point_types.clear()
        self._contract(
            "CT-REG-1", self._point(), self.family_a, status=self.status_terminated
        )
        self._set_type(self.type_1)

    def _meter(self, caliber=None, **fields):
        meter = Meter.objects.create(token="MT-REG", caliber=caliber, **fields)
        SupplyPoint.objects.filter(token="SP-ADDR-1").update(meter=meter)
        return meter

    def _registration(self):
        package = self._info()["registration_procedure_type"]
        return package["token"] if package else None

    def test_active_point_has_no_registration_package(self):
        self._registration_setup()
        Contract.objects.update(status=self.status_active)
        self._meter(installation_at=date.today())

        info = self._info()
        self.assertIsNone(info["registration_procedure_type"])
        self.assertEqual(self._change_of_name(), ["PK-A-CH"])

    def test_terminated_point_gets_no_change_of_name_nor_reconnection(self):
        self._reconnection_setup()
        Contract.objects.update(status=self.status_terminated)
        self._cut()

        info = self._info()
        self.assertEqual(info["change_of_name_procedure_types"], [])
        self.assertIsNone(info["reconnection_procedure_type"])
        self.assertEqual(len(info["current_tariffs"]), 3)

    def test_recent_meter_by_installation_date_gives_registration_without_meter(self):
        self._registration_setup()
        self._meter(
            caliber=self.caliber_big,
            installation_at=date.today() - timedelta(days=365 * 5),
        )

        info = self._info()
        self.assertEqual(info["registration_procedure_type"]["token"], "PK-REG-NEW")
        self.assertEqual(
            set(info["registration_procedure_type"]),
            {"token", "name", "has_persons", "registration_tariffs", "registration_price"},
        )

    def test_recent_meter_by_manufacturing_year(self):
        self._registration_setup()
        self._meter(manufacturing_year=date.today().year - 11)

        self.assertEqual(self._registration(), "PK-REG-NEW")

    def test_installation_date_wins_over_manufacturing_year(self):
        self._registration_setup()
        self._meter(
            caliber=self.caliber_big,
            installation_at=date.today() - timedelta(days=365 * 20),
            manufacturing_year=date.today().year,
        )

        self.assertEqual(self._registration(), "PK-REG-OLD")

    def test_old_meter_matches_the_package_of_its_caliber(self):
        self._registration_setup()
        self._meter(
            caliber=self.caliber_big,
            installation_at=date.today() - timedelta(days=365 * 13),
        )
        self.assertEqual(self._registration(), "PK-REG-OLD")

    def test_old_meter_by_manufacturing_year(self):
        self._registration_setup()
        self._meter(caliber=self.caliber_big, manufacturing_year=date.today().year - 12)

        self.assertEqual(self._registration(), "PK-REG-OLD")

    def test_old_meter_with_other_caliber_gives_nothing(self):
        self._registration_setup()
        self._meter(
            caliber=self.caliber_small,
            installation_at=date.today() - timedelta(days=365 * 13),
        )
        self.assertIsNone(self._registration())

    def test_old_meter_without_caliber_gives_nothing(self):
        self._registration_setup()
        self._meter(installation_at=date.today() - timedelta(days=365 * 13))

        self.assertIsNone(self._registration())

    def test_two_candidates_give_nothing(self):
        self._registration_setup()
        second_new = self._free_package("PK-REG-NEW2", [self.type_1])
        self._meter(installation_at=date.today())
        self.assertIsNone(self._registration())

        second_new.delete()
        second_old = self._free_package("PK-REG-OLD2", [self.type_1])
        second_old.meter_calibers.set([self.caliber_big, self.caliber_small])
        Meter.objects.update(
            caliber=self.caliber_big,
            installation_at=date.today() - timedelta(days=365 * 13),
        )
        self.assertIsNone(self._registration())

    def test_package_without_usable_token_is_not_offered(self):
        self._registration_setup()
        self.reg_new.token = ""
        self.reg_new.save()
        self._meter(installation_at=date.today())

        self.assertIsNone(self._registration())

    def test_inactive_supply_point_gets_no_registration_package(self):
        self._registration_setup()
        self._meter(installation_at=date.today())
        self.assertEqual(self._registration(), "PK-REG-NEW")
        SupplyPoint.objects.filter(token="SP-ADDR-1").update(is_active=False)

        self.assertIsNone(self._registration())

    def test_no_candidate_gives_nothing(self):
        self._registration_setup()
        self.reg_new.delete()
        self._meter(installation_at=date.today())

        self.assertIsNone(self._registration())

    def test_meter_without_dates_gives_nothing(self):
        self._registration_setup()
        self._meter(caliber=self.caliber_big)

        self.assertIsNone(self._registration())

    def test_point_without_meter_gives_nothing(self):
        self._registration_setup()

        self.assertIsNone(self._registration())

    def test_registration_needs_the_package_marked_with_the_point_type(self):
        self._registration_setup()
        self._meter(installation_at=date.today())

        # Tipus domèstic o no domèstic: només compta el tipus marcat
        self._set_type(self.type_2)
        self.assertIsNone(self._registration())
        self.reg_new.supply_point_types.set([self.type_1, self.type_2])
        self.assertEqual(self._registration(), "PK-REG-NEW")
        self._set_type(self.type_3)
        self.assertIsNone(self._registration())
        self._set_type(None)
        self.assertIsNone(self._registration())

    def test_registration_ignores_change_of_name_and_reconnection_packages(self):
        self._registration_setup()
        self._meter(installation_at=date.today())
        change = self._free_package("PK-REG-CH", [self.type_1], change=True)
        reopen = PriceRate.objects.create(
            token="PT-REG-REOPEN", name="Reenganxe", is_supply_reopen_fee=True
        )
        reconnection = self._free_package("PK-REG-RC", [self.type_1])
        reconnection.registration_price_rates.set([reopen])

        self.assertEqual(self._registration(), "PK-REG-NEW")
        # El de canvi de titular tampoc compta amb calibre marcat
        change.meter_calibers.set([self.caliber_big])
        self.reg_old.delete()
        Meter.objects.update(
            caliber=self.caliber_big,
            installation_at=date.today() - timedelta(days=365 * 13),
        )
        self.assertIsNone(self._registration())

    def test_registration_does_not_depend_on_the_periodic_tariffs(self):
        self._registration_setup()
        ContractPriceRate.objects.all().delete()
        self._meter(installation_at=date.today())

        info = self._info()
        self.assertEqual(info["current_tariffs"], [])
        self.assertEqual(info["registration_procedure_type"]["token"], "PK-REG-NEW")

    def test_open_request_replaces_the_registration_package(self):
        self._registration_setup()
        self._meter(installation_at=date.today())
        self.assertEqual(self._registration(), "PK-REG-NEW")
        self._open_request("RQ-REG-1", self.reg_old)

        self.assertEqual(self._registration(), "PK-REG-OLD")

    def test_unmarked_inheritance_package_is_not_offered_to_active_points(self):
        self._setup_packages()
        # Herència: de canvi de titular però sense cap tipus de punt marcat
        self._free_package("PK-INHERIT-CH", change=True)
        self._contract("CT-INH-1", self._point(), self.family_a)
        self._set_type(self.type_1)

        self.assertEqual(self._change_of_name(), ["PK-A-CH"])

    def test_queries_do_not_depend_on_the_number_of_points_with_meters(self):
        self._registration_setup()
        self._meter(installation_at=date.today())

        def add_terminated_point_with_meter(token):
            point = self._point(token)
            self._contract(
                f"CT-REG-{token}", point, self.family_a,
                status=self.status_terminated,
            )
            meter = Meter.objects.create(
                token=f"MT-{token}", caliber=self.caliber_big,
                manufacturing_year=date.today().year - 20,
            )
            SupplyPoint.objects.filter(token=token).update(
                meter=meter, type=self.type_1
            )

        # Les dues mesures ja tenen punts amb contracte i comptador
        add_terminated_point_with_meter("SP-ADDR-2")
        with CaptureQueriesContext(connection) as two_points:
            response = self._search("Major 21 1r")
        self.assertEqual(response.status_code, 200)

        add_terminated_point_with_meter("SP-ADDR-3")
        with CaptureQueriesContext(connection) as three_points:
            response = self._search("Major 21 1r")
        tokens = [
            sp["registration_procedure_type"] and sp["registration_procedure_type"]["token"]
            for sp in response.data["results"][0]["supply_points"]
        ]
        self.assertIn("PK-REG-OLD", tokens)
        self.assertEqual(len(two_points), len(three_points))

    # --- Primera contractació (estats del punt) i reenganxe ---

    def _reconnection_setup(self):
        self._setup_packages()
        self.rate_reopen = PriceRate.objects.create(
            token="PT-REOPEN", name="Reenganxe", is_supply_reopen_fee=True
        )
        self.reconnection = ContractRequestType.objects.create(
            token="PK-RECON", name="PK-RECON"
        )
        self.reconnection.supply_point_types.set([self.type_1])
        self.reconnection.registration_price_rates.set([self.rate_reopen])
        self.cut_active = SupplyCutStatus.objects.create(token="1", name="Actiu")
        self.cut_finished = SupplyCutStatus.objects.create(token="2", name="Acabat")
        self.cause_open = SupplyCutCause.objects.create(
            token="CA-OPEN", name="Impagament", is_temporary=False
        )
        self.cause_temporary = SupplyCutCause.objects.create(
            token="CA-TMP", name="Obres", is_temporary=True
        )
        self._contract("CT-RC-1", self._point(), self.family_a)
        self._set_type(self.type_1)

    def _cut(self, status=None, cause=None, token="CUT-1", **fields):
        cut = SupplyCut.objects.create(
            token=token, status=status or self.cut_active,
            cause=cause or self.cause_open, **fields,
        )
        cut.supply_points.add(self._point())
        return cut

    def test_open_cut_gives_reconnection_package(self):
        self._reconnection_setup()
        self._cut()

        info = self._info()
        reconnection = info["reconnection_procedure_type"]
        self.assertEqual(reconnection["token"], "PK-RECON")
        self.assertEqual(
            set(reconnection),
            {"token", "name", "has_persons", "registration_tariffs", "registration_price"},
        )
        self.assertEqual(
            [tariff["token"] for tariff in reconnection["registration_tariffs"]],
            ["PT-REOPEN"],
        )

    def test_reconnection_package_is_not_a_normal_candidate(self):
        self._reconnection_setup()
        change = ContractRequestType.objects.create(token="PK-RC-CH", name="RC-CH")
        change.supply_point_types.set([self.type_1])
        change.change_of_name_order_types.set(OrderType.objects.all())
        change.registration_price_rates.set([self.rate_reopen])
        self.assertNotIn("PK-RC-CH", self._change_of_name())
        self.assertNotIn("PK-RECON", self._change_of_name())

    def test_no_open_cut_gives_no_reconnection(self):
        self._reconnection_setup()
        self.assertIsNone(self._info()["reconnection_procedure_type"])
        self._cut(status=self.cut_finished)
        self.assertIsNone(self._info()["reconnection_procedure_type"])

    def test_temporary_or_review_cut_gives_no_reconnection(self):
        self._reconnection_setup()
        self._cut(cause=self.cause_temporary)
        self.assertIsNone(self._info()["reconnection_procedure_type"])
        self._cut(token="CUT-2", requires_review=True)
        self.assertIsNone(self._info()["reconnection_procedure_type"])
        self._cut(token="CUT-3", is_active=False)
        self.assertIsNone(self._info()["reconnection_procedure_type"])

    def test_reconnection_respects_point_type_and_needs_a_single_package(self):
        self._reconnection_setup()
        self._cut()
        self.reconnection.supply_point_types.set([self.type_2])
        self.assertIsNone(self._info()["reconnection_procedure_type"])
        self.reconnection.supply_point_types.set([self.type_1])
        self.assertEqual(
            self._info()["reconnection_procedure_type"]["token"], "PK-RECON"
        )
        second = ContractRequestType.objects.create(token="PK-RECON-2", name="R2")
        second.supply_point_types.set([self.type_1])
        second.registration_price_rates.set([self.rate_reopen])
        self.assertIsNone(self._info()["reconnection_procedure_type"])

    def test_no_cut_queries_without_reconnection_package(self):
        self._setup_packages()
        self._contract("CT-RC-2", self._point(), self.family_a)
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self._search("Major 21 2n").status_code, 200)
        self.assertFalse(
            [q for q in queries.captured_queries if "service_supplycut" in q["sql"]]
        )

class PersonDataOVTests(TestCase):
    """`GET /ov/person-data/?dni=` — dades de contacte de la persona
    identificada pel DNI, sense contracte, incloent-hi les files inactives."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-person-data-test", password="not-used"
        )
        cls.dni = "12345678A"
        cls.person = Person.objects.create(
            token=cls.dni, name="Anna", surname="Garcia"
        )
        cls.default_contact = PersonContact.objects.create(
            token="CONTACT-1",
            person=cls.person,
            phone="600123456",
            email="anna.garcia@example.com",
            role="PARTICULAR",
        )
        cls.inactive_phone = PersonContact.objects.create(
            token="CONTACT-2",
            person=cls.person,
            phone="600999888",
            role="MÒBIL",
            is_active=False,
        )
        cls.email_only = PersonContact.objects.create(
            token="CONTACT-3",
            person=cls.person,
            email="altre@example.com",
            role="ALTRES",
        )
        cls.empty_contact = PersonContact.objects.create(
            token="CONTACT-4", person=cls.person, phone=None, email=""
        )

        street_type = StreetType.objects.create(abbreviation="C", name="Carrer")
        city = City.objects.create(token="CITY-PERSON", name="Barcelona")
        country = Country.objects.create(name="Espanya", iso_code="ES")
        street = Street.objects.create(
            name="Major", type=street_type, city=city
        )
        number = StreetNumber.objects.create(street=street, number=123)
        cls.address = Address.objects.create(
            token="ADDRESS-1",
            street=street,
            street_number=number,
            city=city,
            country=country,
            postal_code="08001",
            floor="2",
            door="B",
        )
        cls.billing_address = PersonAddress.objects.create(
            token="PADDRESS-1",
            person=cls.person,
            address=cls.address,
            attention_to="Anna Garcia",
            is_billing=True,
            is_active=True,
        )
        cls.inactive_address = PersonAddress.objects.create(
            token="PADDRESS-2",
            person=cls.person,
            address=None,
            is_billing=False,
            is_active=False,
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _get(self, dni=None):
        params = {} if dni is None else {"dni": dni}
        return self.client.get(reverse("person-data-ov"), params)

    def test_returns_person_phones_emails_and_addresses(self):
        response = self._get(self.dni)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.data), {"person", "phones", "emails", "addresses"}
        )
        self.assertEqual(
            response.data["person"],
            {
                "token": self.dni,
                "name": "Anna",
                "surname": "Garcia",
                "is_juridic": False,
            },
        )

    def test_phones_include_inactive_and_exclude_empty_rows(self):
        response = self._get(self.dni)

        phones = response.data["phones"]
        self.assertEqual(
            [item["token"] for item in phones],
            ["CONTACT-1", "CONTACT-2"],
        )
        self.assertTrue(phones[0]["is_default"])
        self.assertFalse(phones[1]["is_active"])

    def test_emails_include_inactive_and_exclude_empty_rows(self):
        response = self._get(self.dni)

        emails = response.data["emails"]
        self.assertEqual(
            [item["token"] for item in emails],
            ["CONTACT-1", "CONTACT-3"],
        )
        self.assertTrue(emails[0]["is_default"])

    def test_contact_with_phone_and_email_appears_in_both_lists(self):
        response = self._get(self.dni)

        phone_tokens = [item["token"] for item in response.data["phones"]]
        email_tokens = [item["token"] for item in response.data["emails"]]
        self.assertIn("CONTACT-1", phone_tokens)
        self.assertIn("CONTACT-1", email_tokens)

    def test_addresses_include_inactive_and_null_address(self):
        response = self._get(self.dni)

        addresses = response.data["addresses"]
        self.assertEqual(
            [item["token"] for item in addresses],
            ["PADDRESS-1", "PADDRESS-2"],
        )
        billing = addresses[0]
        self.assertTrue(billing["is_billing"])
        self.assertTrue(billing["is_active"])
        self.assertEqual(billing["address"], str(self.address))
        self.assertEqual(billing["street"], "C. Major")
        self.assertEqual(billing["street_number"], "123")
        self.assertEqual(billing["postal_code"], "08001")
        self.assertEqual(billing["city"], "Barcelona")
        self.assertEqual(billing["floor"], "2")
        self.assertEqual(billing["door"], "B")
        self.assertEqual(billing["attention_to"], "Anna Garcia")
        inactive = addresses[1]
        self.assertFalse(inactive["is_active"])
        self.assertFalse(inactive["is_billing"])
        self.assertIsNone(inactive["address"])
        self.assertIsNone(inactive["street"])
        self.assertIsNone(inactive["postal_code"])

    def test_dni_is_normalized(self):
        response = self._get(f"  {self.dni.lower()} ")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["person"]["token"], self.dni)

    def test_dni_is_required(self):
        response = self._get()

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data, {"error": "DNI is required"})

    def test_unknown_dni_returns_404(self):
        response = self._get("99999999X")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Person not found"})

    def test_person_data_requires_authentication(self):
        anonymous = APIClient()

        response = anonymous.get(
            reverse("person-data-ov"), {"dni": self.dni}
        )

        self.assertEqual(response.status_code, 401)

    def test_endpoint_uses_dedicated_throttle(self):
        self.assertEqual(PersonDataOVView.throttle_classes, [PersonDataThrottle])
        self.assertEqual(PersonDataThrottle.rate, "150/min")
        self.assertEqual(PersonDataThrottle.scope, "ov_person_data_dni")

    def test_token_is_matched_case_insensitively(self):
        person = Person.objects.create(token="87654321z", name="Bea")
        PersonContact.objects.create(
            token="LOWERCASE-1", person=person, phone="611000111"
        )

        response = self._get("87654321Z")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["person"]["token"], "87654321z")
        self.assertEqual(
            [item["phone"] for item in response.data["phones"]],
            ["611000111"],
        )

    def test_spaces_hyphens_and_dots_are_ignored(self):
        person = Person.objects.create(token="12345678-Z", name="Carla")
        PersonContact.objects.create(
            token="HYPHEN-1", person=person, phone="622000222"
        )

        for dni in ("12345678Z", "12345678-Z", " 1234.5678-Z "):
            with self.subTest(dni=dni):
                response = self._get(dni)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.data["person"]["token"], "12345678-Z"
                )

    def test_bank_account_dni_does_not_expose_another_person(self):
        payer = Person.objects.create(token="PAYER-TOKEN", name="Payer")
        PersonContact.objects.create(
            token="PAYER-CONTACT-1", person=payer, phone="633000333"
        )
        PersonBank.objects.create(
            person=payer,
            dni=" Y7654-321.Q ",
            iban="ES9121000418450200051332",
        )

        response = self._get("y7654321q")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Person not found"})

    def test_payer_with_matching_person_token_can_access_contacts(self):
        payer = Person.objects.create(token=" Y7654-321.Q ", name="Payer")
        PersonContact.objects.create(
            token="PAYER-CONTACT-1", person=payer, phone="633000333"
        )
        PersonBank.objects.create(
            person=payer, dni="Y7654321Q", iban="ES9121000418450200051332"
        )

        response = self._get("y7654321q")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["person"]["token"], payer.token)
        self.assertEqual(
            [item["phone"] for item in response.data["phones"]],
            ["633000333"],
        )

    def test_duplicate_token_prefers_person_with_contacts(self):
        Person.objects.create(token="11111111H", name="Sense")
        with_contacts = Person.objects.create(
            token="11111111H", name="Amb", surname="Contactes"
        )
        PersonContact.objects.create(
            token="DUPLICATE-1", person=with_contacts, phone="644000444"
        )

        response = self._get("11111111H")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["person"]["name"], "Amb")
        self.assertEqual(
            [item["phone"] for item in response.data["phones"]],
            ["644000444"],
        )


class InvoicePDFOVTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls._storage_dir = tempfile.mkdtemp()
        cls._storage_override = override_settings(
            DOCUMENT_STORAGE_PATH=cls._storage_dir
        )
        cls._storage_override.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._storage_override.disable()
        shutil.rmtree(cls._storage_dir, ignore_errors=True)

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="ov-invoice-pdf-test")
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_type_invoice_token", "F"),
            ("invoice_status_cancelled_token", "-6"),
        ):
            ConfigProject.objects.update_or_create(
                token=token, defaults={"value": value}
            )
        cls.contract = Contract.objects.create(token="PDF-CONTRACT")
        cls.invoice = Invoice.objects.create(
            token="PDF-INVOICE",
            serie_final="FC/2026/1",
            contract=cls.contract,
            type_final="F",
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _get(self, **overrides):
        params = {
            "contract_token": self.contract.token,
            "invoice_token": self.invoice.token,
        }
        params.update(overrides)
        return self.client.get(reverse("invoice-pdf-ov"), params)

    def test_reuses_stored_pdf_without_generating_or_replacing_it(self):
        pdf_bytes = b"%PDF-1.4 stored invoice"
        path = os.path.join(self._storage_dir, "stored.pdf")
        with open(path, "wb") as stored:
            stored.write(pdf_bytes)
        document = Document.objects.create(
            entity_id=self.invoice.pk,
            service="hdd",
            location=path,
            document_name="original.pdf",
        )
        Invoice.objects.filter(pk=self.invoice.pk).update(invoice_file=document)
        document_count = Document.objects.count()

        with patch("ov.views.generate_report_invoice_pdf") as generate:
            response = self._get(invoice_token=self.invoice.serie_final)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(base64.b64decode(response.data["pdf"]), pdf_bytes)
        self.assertEqual(response.data["document_name"], "original.pdf")
        generate.assert_not_called()
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.invoice_file_id, document.pk)
        self.assertEqual(Document.objects.count(), document_count)
        with open(path, "rb") as stored:
            self.assertEqual(stored.read(), pdf_bytes)

    def test_missing_invoice_type_config_returns_not_found(self):
        ConfigProject.objects.filter(token="invoice_type_invoice_token").delete()

        response = self._get()

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Invoice not found"})

    def test_generates_missing_pdf_in_memory_with_fallback_document_name(self):
        for serie_final in ("FC/2026/1", None):
            with self.subTest(serie_final=serie_final):
                Invoice.objects.filter(pk=self.invoice.pk).update(
                    serie_final=serie_final
                )
                document_count = Document.objects.count()
                with patch(
                    "ov.views.generate_report_invoice_pdf",
                    return_value=(None, None, BytesIO(b"%PDF-1.4 generated")),
                ) as generate:
                    response = self._get()

                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    base64.b64decode(response.data["pdf"]), b"%PDF-1.4 generated"
                )
                expected_name = (
                    f"invoice_{serie_final or self.invoice.token}_{self.invoice.pk}.pdf"
                )
                self.assertEqual(response.data["filename"], expected_name)
                self.assertEqual(response.data["document_name"], expected_name)
                generate.assert_called_once()
                self.assertIs(generate.call_args.kwargs["save_pdf"], False)
                self.invoice.refresh_from_db()
                self.assertIsNone(self.invoice.invoice_file_id)
                self.assertEqual(Document.objects.count(), document_count)

    def test_unavailable_stored_pdf_falls_back_without_replacing_document(self):
        document = Document.objects.create(
            entity_id=self.invoice.pk,
            service="hdd",
            document_name="unavailable.pdf",
        )
        Invoice.objects.filter(pk=self.invoice.pk).update(invoice_file=document)
        document_count = Document.objects.count()

        with patch(
            "ov.views.generate_report_invoice_pdf",
            return_value=(None, None, BytesIO(b"%PDF-1.4 fallback")),
        ) as generate:
            response = self._get()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(base64.b64decode(response.data["pdf"]), b"%PDF-1.4 fallback")
        self.assertEqual(response.data["document_name"], response.data["filename"])
        generate.assert_called_once()
        self.assertIs(generate.call_args.kwargs["save_pdf"], False)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.invoice_file_id, document.pk)
        self.assertEqual(Document.objects.count(), document_count)

    def _batch_download(self):
        return self.client.post(
            reverse("batch-invoice-download-ov"),
            {"invoice_tokens": [self.invoice.token]},
            format="json",
            QUERY_STRING=f"contract_token={self.contract.token}",
        )

    def test_batch_download_reuses_stored_pdf(self):
        pdf_bytes = b"%PDF-1.4 archived batch invoice"
        path = os.path.join(self._storage_dir, "batch.pdf")
        with open(path, "wb") as stored:
            stored.write(pdf_bytes)
        document = Document.objects.create(
            entity_id=self.invoice.pk, service="hdd", location=path,
            document_name="batch.pdf",
        )
        Invoice.objects.filter(pk=self.invoice.pk).update(invoice_file=document)
        document_count = Document.objects.count()

        with patch("ov.views.generate_report_invoice_pdf") as generate:
            response = self._batch_download()

        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(BytesIO(b"".join(response.streaming_content))) as archive:
            self.assertEqual(archive.namelist(), ["factura_FC-2026-1.pdf"])
            self.assertEqual(archive.read("factura_FC-2026-1.pdf"), pdf_bytes)
        generate.assert_not_called()
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.invoice_file_id, document.pk)
        self.assertEqual(Document.objects.count(), document_count)

    def test_batch_download_generates_pdf_when_no_archive_exists(self):
        with patch(
            "ov.views.generate_report_invoice_pdf",
            return_value=(None, None, BytesIO(b"generated batch")),
        ) as generate:
            response = self._batch_download()

        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(BytesIO(b"".join(response.streaming_content))) as archive:
            self.assertEqual(archive.read("factura_FC-2026-1.pdf"), b"generated batch")
        generate.assert_called_once()
        self.assertIs(generate.call_args.kwargs["save_pdf"], False)
        self.invoice.refresh_from_db()
        self.assertIsNone(self.invoice.invoice_file_id)

    def test_batch_download_falls_back_when_archive_is_unavailable(self):
        document = Document.objects.create(entity_id=self.invoice.pk, service="hdd")
        Invoice.objects.filter(pk=self.invoice.pk).update(invoice_file=document)
        document_count = Document.objects.count()

        for download_result in (None, FileNotFoundError("missing archive")):
            with self.subTest(download_result=download_result):
                download_kwargs = (
                    {"side_effect": download_result}
                    if isinstance(download_result, Exception)
                    else {"return_value": download_result}
                )
                with patch("ov.views.download_document", **download_kwargs), patch(
                    "ov.views.generate_report_invoice_pdf",
                    return_value=(None, None, BytesIO(b"fallback batch")),
                ) as generate:
                    response = self._batch_download()

                self.assertEqual(response.status_code, 200)
                with zipfile.ZipFile(BytesIO(b"".join(response.streaming_content))) as archive:
                    self.assertEqual(
                        archive.read("factura_FC-2026-1.pdf"), b"fallback batch"
                    )
                generate.assert_called_once()
                self.assertIs(generate.call_args.kwargs["save_pdf"], False)
                self.invoice.refresh_from_db()
                self.assertEqual(self.invoice.invoice_file_id, document.pk)
                self.assertEqual(Document.objects.count(), document_count)


class QuickPayOVTests(TestCase):
    """`POST /ov/invoice/quick-pay/` — resolució sense escriptures d'una
    factura a partir de número de contracte, número de factura (`serie_final`)
    i import exacte (`total_final`)."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-quick-pay-test", password="not-used"
        )

        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("bail_status_returned_token", "-1"),
            ("payment_status_paid_token", "0"),
            ("invoice_type_invoice_token", "F"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_pending_token", "1"),
            ("invoice_status_cancelled_token", "-6"),
            ("invoice_status_dropped_token", "-7"),
            ("invoice_status_payoff_token", "-2"),
            ("invoice_status_irrecoverable_token", "-5"),
            (
                "invoice_status_part_irrecoverable_token",
                "-4",
            ),
        ):
            ConfigProject.objects.update_or_create(
                token=token, defaults={"value": value}
            )

        cls.paid_payment_status, _ = PaymentStatus.objects.get_or_create(
            token="0", defaults={"name": "Pagat"}
        )
        cls.holder = Person.objects.create(
            token="12345678A", name="Test", surname="QuickPay"
        )
        cls.contract = Contract.objects.create(
            token="QP-CONTRACT-1", holder=cls.holder
        )

        statuses = {}
        for token, name in (
            ("2", "Confirmada"),
            ("3", "Enviada"),
            ("-1", "Vençuda"),
            ("-3", "Morositat"),
            ("4", "En compromís"),
            ("0", "Pagada"),
            ("1", "Prefactura"),
            ("-6", "Abonada"),
            ("-7", "Anul·lada"),
            ("-2", "Abonament"),
            ("-5", "Irrecuperable"),
            ("-4", "Parcialment Irrecuperable"),
        ):
            statuses[token], _ = InvoiceStatus.objects.get_or_create(
                token=token, defaults={"name": name}
            )
        cls.statuses = statuses

        cls.payable = cls._create_invoice(
            token="QP-INV-1",
            serie_final="FC/202609/000001",
            type_final="F",
            total="101.73",
            left_to_pay="101.73",
            status=statuses["3"],
        )
        cls.second_payable = cls._create_invoice(
            token="QP-INV-2",
            serie_final="FC/202609/000002",
            type_final="F",
            total="50.00",
            left_to_pay="50.00",
            status=statuses["2"],
        )
        cls.proforma = cls._create_invoice(
            token="QP-INV-3",
            serie_final="PF/202609/000003",
            type_final="P",
            total="50.00",
            left_to_pay="50.00",
            status=statuses["3"],
        )
        cls.non_payable_invoices = {}
        for index, status_token in enumerate(
            ("0", "1", "-6", "-7", "-2", "-5", "-4"), start=10
        ):
            cls.non_payable_invoices[status_token] = cls._create_invoice(
                token=f"QP-INV-{index}",
                serie_final=f"FC/202609/00{index:04d}",
                type_final="F",
                total="30.00",
                left_to_pay="30.00",
                status=statuses[status_token],
            )
        cls.zero_left = cls._create_invoice(
            token="QP-INV-20",
            serie_final="FC/202609/000020",
            type_final="F",
            total="15.00",
            left_to_pay="0.00",
            status=statuses["3"],
        )
        cls.without_status = cls._create_invoice(
            token="QP-INV-21",
            serie_final="FC/202609/000021",
            type_final="F",
            total="10.00",
            left_to_pay="10.00",
            status=None,
        )

    @classmethod
    def _create_invoice(
        cls, token, serie_final, type_final, total, left_to_pay, status
    ):
        invoice = Invoice.objects.create(
            token=token,
            contract=cls.contract,
            serie_final=serie_final,
            type_final=type_final,
            total_final=Decimal(total),
            left_to_pay=Decimal(left_to_pay),
            status=status,
            issue_date=date(2026, 9, 1),
            due_date=date(2026, 9, 30),
        )
        Payment.objects.create(invoice=invoice, amount=Decimal(left_to_pay))
        return invoice

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _payload(self, **overrides):
        payload = {
            "contract_number": "QP-CONTRACT-1",
            "invoice_number": "FC/202609/000001",
            "amount": "101.73",
        }
        payload.update(overrides)
        return payload

    def _post(self, **overrides):
        return self.client.post(
            reverse("quick-pay-ov"), self._payload(**overrides), format="json"
        )

    def test_resolves_invoice_without_writes(self):
        invoice_count = Invoice.objects.count()
        payment_count = self.payable.payments.count()

        response = self._post()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["contract_token"], "QP-CONTRACT-1")
        self.assertEqual(response.data["invoice_token"], "QP-INV-1")
        self.assertEqual(response.data["invoice_number"], "FC/202609/000001")
        self.assertEqual(response.data["issue_date"], "2026-09-01")
        self.assertEqual(response.data["due_date"], "2026-09-30")
        self.assertEqual(response.json()["invoice_amount"], 101.73)
        self.assertEqual(response.json()["left_to_pay"], 101.73)
        self.assertEqual(
            response.data["status"],
            {
                "token": self.statuses["3"].token,
                "name": self.statuses["3"].name,
            },
        )
        self.assertTrue(response.data["payable"])

        self.assertEqual(Invoice.objects.count(), invoice_count)
        self.assertEqual(self.payable.payments.count(), payment_count)

    def test_input_is_trimmed(self):
        response = self._post(
            contract_number="  QP-CONTRACT-1  ",
            invoice_number="  FC/202609/000001  ",
            amount=" 101.73 ",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["invoice_token"], "QP-INV-1")

    def test_amount_is_matched_exactly(self):
        response = self._post(amount="101.74")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Invoice not found"})

    def test_unknown_contract_returns_uniform_404(self):
        response = self._post(contract_number="QP-CONTRACT-UNKNOWN")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Invoice not found"})

    def test_unknown_invoice_number_returns_uniform_404(self):
        response = self._post(invoice_number="FC/202609/999999")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Invoice not found"})

    def test_invoice_number_is_matched_by_serie_final_not_token(self):
        response = self._post(invoice_number="QP-INV-1")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Invoice not found"})

    def test_proforma_is_not_resolved(self):
        response = self._post(
            invoice_number="PF/202609/000003", amount="50.00"
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Invoice not found"})

    def test_non_payable_statuses_return_409(self):
        for status_token, invoice in self.non_payable_invoices.items():
            with self.subTest(status=status_token):
                response = self._post(
                    invoice_number=invoice.serie_final, amount="30.00"
                )

                self.assertEqual(response.status_code, 409)
                self.assertEqual(
                    response.data["error"], "Invoice is not payable"
                )
                self.assertEqual(
                    response.data["status"]["token"], status_token
                )
                self.assertEqual(response.json()["left_to_pay"], 30.00)

    def test_zero_left_to_pay_returns_409(self):
        response = self._post(
            invoice_number="FC/202609/000020", amount="15.00"
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["error"], "Invoice is not payable")
        self.assertEqual(response.json()["left_to_pay"], 0)

    def test_missing_or_empty_paid_status_config_returns_409(self):
        for value in (None, ""):
            with self.subTest(value=value):
                config = ConfigProject.objects.filter(token="invoice_status_paid_token")
                if value is None:
                    config.delete()
                else:
                    ConfigProject.objects.create(
                        token="invoice_status_paid_token", value=value
                    )

                response = self._post()

                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.data["error"], "Invoice is not payable")

    def test_invoice_without_payment_returns_409(self):
        self.payable.payments.all().delete()

        response = self._post()

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["error"], "Invoice is not payable")
        self.assertFalse(self.payable.payments.exists())

    def test_missing_empty_or_unknown_paid_payment_status_config_returns_409(self):
        payment_ids = list(self.payable.payments.values_list("pk", flat=True))
        for value in (None, "", "unknown-payment-status"):
            with self.subTest(value=value):
                ConfigProject.objects.filter(token="payment_status_paid_token").delete()
                if value is not None:
                    ConfigProject.objects.create(token="payment_status_paid_token", value=value)

                response = self._post()

                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.data["error"], "Invoice is not payable")
                self.assertEqual(list(self.payable.payments.values_list("pk", flat=True)), payment_ids)

        ConfigProject.objects.update_or_create(
            token="payment_status_paid_token", defaults={"value": "0"}
        )
        self.assertEqual(self._post().status_code, 200)
        self.assertEqual(list(self.payable.payments.values_list("pk", flat=True)), payment_ids)

    def test_missing_paid_payment_status_row_blocks_until_restored(self):
        self.paid_payment_status.delete()
        self.assertEqual(self._post().status_code, 409)

        PaymentStatus.objects.create(token="0", name="Pagat")
        self.assertEqual(self._post().status_code, 200)

    def test_only_paid_payments_return_409_even_with_stale_invoice_balance(self):
        paid_status = PaymentStatus.objects.create(token="SETTLED", name="Pagat")
        ConfigProject.objects.filter(token="payment_status_paid_token").update(value="SETTLED")
        self.payable.payments.update(status=paid_status)
        Payment.objects.create(invoice=self.payable, amount=Decimal("1.00"), status=paid_status)

        response = self._post()

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["error"], "Invoice is not payable")
        self.assertEqual(response.json()["left_to_pay"], 101.73)

    def test_mixed_paid_and_unpaid_payments_remain_payable(self):
        Payment.objects.create(
            invoice=self.payable, amount=Decimal("1.00"), status=self.paid_payment_status
        )

        self.assertEqual(self._post().status_code, 200)

    def test_null_left_to_pay_returns_409_with_null_amount(self):
        Invoice.objects.filter(pk=self.payable.pk).update(left_to_pay=None)

        response = self._post()

        self.assertEqual(response.status_code, 409)
        self.assertIsNone(response.json()["left_to_pay"])

    def test_invoice_without_status_returns_409(self):
        response = self._post(
            invoice_number="FC/202609/000021", amount="10.00"
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["error"], "Invoice is not payable")
        self.assertIsNone(response.data["status"])

    def test_other_payable_invoices_can_be_resolved(self):
        response = self._post(
            invoice_number="FC/202609/000002", amount="50.00"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["invoice_token"], "QP-INV-2")

    def test_more_than_two_decimals_returns_400(self):
        response = self._post(amount="101.731")

        self.assertEqual(response.status_code, 400)
        self.assertIn("amount", response.data)

    def test_negative_amount_returns_400(self):
        response = self._post(amount="-101.73")

        self.assertEqual(response.status_code, 400)
        self.assertIn("amount", response.data)

    def test_missing_fields_return_400(self):
        response = self.client.post(reverse("quick-pay-ov"), {}, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertIn("contract_number", response.data)
        self.assertIn("invoice_number", response.data)
        self.assertIn("amount", response.data)

    def test_quick_pay_requires_authentication(self):
        anonymous = APIClient()

        response = anonymous.post(
            reverse("quick-pay-ov"), self._payload(), format="json"
        )

        self.assertEqual(response.status_code, 401)

    def test_endpoint_uses_dedicated_throttle(self):
        self.assertEqual(QuickPayOVView.throttle_classes, [QuickPayThrottle])
        self.assertEqual(QuickPayThrottle.rate, "150/min")
        self.assertEqual(QuickPayThrottle.scope, "ov_quick_pay")


class PaymentReceiptOVTests(TestCase):
    """`GET /ov/payment-receipt/` — justificant de pagament en PDF per a
    pagaments en efectiu o amb targeta al TPV físic, lligat al contracte i al
    DNI del pagador/titular."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-payment-receipt-test", password="not-used"
        )

        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("bail_status_returned_token", "-1"),
            ("payment_status_paid_token", "0"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-6"),
            ("invoice_type_invoice_token", "F"),
        ):
            ConfigProject.objects.update_or_create(
                token=token, defaults={"value": value}
            )

        cls.company = Company.objects.create(
            name="Aigua Test", vat="B12345678"
        )
        cls.exploitation = Exploitation.objects.create(
            token="EXP-RECEIPT-1",
            name="Explotació Test",
            company=cls.company,
            is_active=True,
        )

        cls.holder = Person.objects.create(
            token="12345678A", name="Anna", surname="Titular"
        )
        cls.other_holder = Person.objects.create(
            token="11111111A", name="Bernat", surname="Altre"
        )
        cls.contract = Contract.objects.create(
            token="RECEIPT-CONTRACT-1", holder=cls.holder
        )
        cls.other_contract = Contract.objects.create(
            token="RECEIPT-CONTRACT-2", holder=cls.other_holder
        )

        cls.paid_status, _ = PaymentStatus.objects.get_or_create(
            token="0", defaults={"name": "Pagat"}
        )
        cls.pending_status, _ = PaymentStatus.objects.get_or_create(
            token="1", defaults={"name": "Pendent"}
        )
        cls.invoice_status, _ = InvoiceStatus.objects.get_or_create(
            token="3", defaults={"name": "Enviada"}
        )

        cls.invoice = cls._create_invoice(
            token="RECEIPT-INV-1",
            serie_final="FC/202609/010001",
            type_final="F",
            contract=cls.contract,
        )
        cls.payment = cls._create_payment(
            token="PAY-CASH-1",
            invoice=cls.invoice,
            payment_type_token="CASH",
            status=cls.paid_status,
            payer="12345678A",
        )

        cls.card_invoice = cls._create_invoice(
            token="RECEIPT-INV-2",
            serie_final="FC/202609/010002",
            type_final="F",
            contract=cls.contract,
        )
        cls.card_payment = cls._create_payment(
            token="PAY-CARD-1",
            invoice=cls.card_invoice,
            payment_type_token="CARD",
            status=cls.paid_status,
            payer="12345678A",
        )

        cls.online_invoice = cls._create_invoice(
            token="RECEIPT-INV-3",
            serie_final="FC/202609/010003",
            type_final="F",
            contract=cls.contract,
        )
        cls.online_payment = cls._create_payment(
            token="PAY-ONLINE-1",
            invoice=cls.online_invoice,
            payment_type_token="TPV_ONLINE",
            status=cls.paid_status,
            payer="12345678A",
        )

        cls.debit_invoice = cls._create_invoice(
            token="RECEIPT-INV-4",
            serie_final="FC/202609/010004",
            type_final="F",
            contract=cls.contract,
        )
        cls.debit_payment = cls._create_payment(
            token="PAY-DEBIT-1",
            invoice=cls.debit_invoice,
            payment_type_token="DIRECT_DEBIT",
            status=cls.paid_status,
            payer="12345678A",
        )
        cls.transfer_payment = cls._create_payment(
            token="PAY-TRANSFER-1",
            invoice=cls.debit_invoice,
            payment_type_token="BANK_TRANSFER",
            status=cls.paid_status,
            payer="12345678A",
        )

        cls.unpaid_invoice = cls._create_invoice(
            token="RECEIPT-INV-5",
            serie_final="FC/202609/010005",
            type_final="F",
            contract=cls.contract,
        )
        cls.unpaid_payment = cls._create_payment(
            token="PAY-UNPAID-1",
            invoice=cls.unpaid_invoice,
            payment_type_token="CASH",
            status=cls.pending_status,
            payer="12345678A",
        )

        cls.other_invoice = cls._create_invoice(
            token="RECEIPT-INV-6",
            serie_final="FC/202609/010006",
            type_final="F",
            contract=cls.other_contract,
        )
        cls.other_payment = cls._create_payment(
            token="PAY-OTHER-1",
            invoice=cls.other_invoice,
            payment_type_token="CASH",
            status=cls.paid_status,
            payer="11111111A",
        )

        cls.proforma_invoice = cls._create_invoice(
            token="RECEIPT-INV-7",
            serie_final="PF/202609/010007",
            type_final="P",
            contract=cls.contract,
        )
        cls.proforma_payment = cls._create_payment(
            token="PAY-PROFORMA-1",
            invoice=cls.proforma_invoice,
            payment_type_token="CASH",
            status=cls.paid_status,
            payer="12345678A",
        )

        cls.invoiceless_payment = cls._create_payment(
            token="PAY-NOINVOICE-1",
            invoice=None,
            payment_type_token="CASH",
            status=cls.paid_status,
            payer="12345678A",
        )

        iban_holder = Person.objects.create(token="87654321Z", name="Carla")
        cls.person_bank = PersonBank.objects.create(
            token="RECEIPT-BANK-1",
            person=iban_holder,
            dni="87654321-Z",
            iban="ES12345678901234567890",
        )
        cls.general_payment = GeneralPayment.objects.create(
            token="RECEIPT-GP-1",
            type=PaymentType.objects.filter(token="DIRECT_DEBIT").first(),
            IBAN=cls.person_bank,
        )
        cls.iban_contract = Contract.objects.create(
            token="RECEIPT-CONTRACT-3",
            holder=cls.other_holder,
            payment=cls.general_payment,
        )
        cls.iban_invoice = cls._create_invoice(
            token="RECEIPT-INV-8",
            serie_final="FC/202609/010008",
            type_final="F",
            contract=cls.iban_contract,
        )
        cls.iban_payment = cls._create_payment(
            token="PAY-IBAN-1",
            invoice=cls.iban_invoice,
            payment_type_token="CASH",
            status=cls.paid_status,
            payer="22222222B",
        )

    @classmethod
    def _create_invoice(cls, token, serie_final, type_final, contract):
        return Invoice.objects.create(
            token=token,
            contract=contract,
            serie_final=serie_final,
            type_final=type_final,
            total_final=Decimal("40.00"),
            left_to_pay=Decimal("0.00"),
            status=cls.invoice_status,
            exploitation=cls.exploitation,
            issue_date=date(2026, 9, 1),
            due_date=date(2026, 9, 30),
        )

    @classmethod
    def _create_payment(
        cls, token, invoice, payment_type_token, status, payer
    ):
        return Payment.objects.create(
            token=token,
            status=status,
            invoice=invoice,
            contract=invoice.contract if invoice else cls.contract,
            payment_type=payment_type_token,
            payment_type_token=payment_type_token,
            amount=Decimal("40.00"),
            payment_date=date(2026, 9, 15),
            customer_token_final=payer,
            payer_token_final=payer,
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _get(self, headers=None, **overrides):
        params = {
            "contract_token": "RECEIPT-CONTRACT-1",
            "payment_token": "PAY-CASH-1",
            "dni": "12345678A",
        }
        params.update(overrides)
        return self.client.get(
            reverse("payment-receipt-ov"), params, **(headers or {})
        )

    def _get_with_mocked_pdf(self, headers=None, **overrides):
        captured = {}

        def fake_render(payments, request, **kwargs):
            captured["active_language"] = translation.get_language()
            captured["language"] = kwargs.get("language")
            captured["observation"] = kwargs.get("observation")
            return BytesIO(b"%PDF-1.4 mocked"), "receipt.pdf"

        with patch(
            "billing.utils.payment_proof_service.render_payment_proof_pdf",
            side_effect=fake_render,
        ):
            response = self._get(headers=headers, **overrides)
        return response, captured

    def _pdf_bytes(self, response):
        return base64.b64decode(response.data["pdf_base64"], validate=True)

    def test_cash_receipt_returns_base64_pdf_without_writes(self):
        response = self._get()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertNotIn("Content-Disposition", response)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(response["Content-Language"], "ca")
        self.assertIn("pdf_base64", response.data)
        self.assertTrue(self._pdf_bytes(response).startswith(b"%PDF"))

        self.payment.refresh_from_db()
        self.assertIsNone(self.payment.document)

    def test_card_receipt_returns_base64_pdf(self):
        response = self._get(payment_token="PAY-CARD-1")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self._pdf_bytes(response).startswith(b"%PDF"))

    def test_dni_is_normalized(self):
        response = self._get(dni=" 1234.5678-a ")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self._pdf_bytes(response).startswith(b"%PDF"))

    def test_iban_holder_dni_is_accepted(self):
        response = self._get(
            contract_token="RECEIPT-CONTRACT-3",
            payment_token="PAY-IBAN-1",
            dni=" 87654321-z ",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self._pdf_bytes(response).startswith(b"%PDF"))

    def test_unknown_dni_returns_uniform_404(self):
        response = self._get(dni="99999999X")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Payment receipt not found"})

    def test_tpv_online_payment_returns_404(self):
        response = self._get(payment_token="PAY-ONLINE-1")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Payment receipt not found"})

    def test_direct_debit_and_transfer_return_404(self):
        for payment_token in ("PAY-DEBIT-1", "PAY-TRANSFER-1"):
            with self.subTest(payment_token=payment_token):
                response = self._get(payment_token=payment_token)

                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.data, {"error": "Payment receipt not found"}
                )

    def test_unpaid_payment_returns_404(self):
        response = self._get(payment_token="PAY-UNPAID-1")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Payment receipt not found"})

    def test_payment_of_another_contract_returns_404(self):
        response = self._get(
            contract_token="RECEIPT-CONTRACT-1",
            payment_token="PAY-OTHER-1",
            dni="11111111A",
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Payment receipt not found"})

    def test_proforma_invoice_returns_404(self):
        response = self._get(payment_token="PAY-PROFORMA-1")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Payment receipt not found"})

    def test_payment_without_invoice_returns_404(self):
        response = self._get(payment_token="PAY-NOINVOICE-1")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Payment receipt not found"})

    def test_unknown_payment_token_returns_404(self):
        response = self._get(payment_token="PAY-UNKNOWN-1")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Payment receipt not found"})

    def test_dni_is_required(self):
        response = self._get(dni="")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data, {"error": "DNI is required"})

    def test_contract_and_payment_tokens_are_required(self):
        response = self.client.get(reverse("payment-receipt-ov"), {})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"error": "Contract token and payment token are required"},
        )

    def test_receipt_requires_authentication(self):
        anonymous = APIClient()

        response = anonymous.get(
            reverse("payment-receipt-ov"),
            {
                "contract_token": "RECEIPT-CONTRACT-1",
                "payment_token": "PAY-CASH-1",
                "dni": "12345678A",
            },
        )

        self.assertEqual(response.status_code, 401)

    def test_lang_query_parameter_selects_spanish(self):
        response, captured = self._get_with_mocked_pdf(lang="es")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Language"], "es")
        self.assertEqual(captured["active_language"], "es")
        self.assertEqual(captured["language"], "es")

    def test_lang_accepts_region_and_case(self):
        for lang in ("ES", "es-ES", "es_ES"):
            with self.subTest(lang=lang):
                response, captured = self._get_with_mocked_pdf(lang=lang)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Content-Language"], "es")
                self.assertEqual(captured["active_language"], "es")

    def test_accept_language_is_used_without_lang(self):
        response, captured = self._get_with_mocked_pdf(
            headers={"HTTP_ACCEPT_LANGUAGE": "es-ES,es;q=0.9"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Language"], "es")
        self.assertEqual(captured["active_language"], "es")
        self.assertEqual(captured["language"], "es")

    def test_lang_takes_precedence_over_accept_language(self):
        response, captured = self._get_with_mocked_pdf(
            lang="en", headers={"HTTP_ACCEPT_LANGUAGE": "es-ES,es;q=0.9"}
        )

        self.assertEqual(response["Content-Language"], "en")
        self.assertEqual(captured["active_language"], "en")

    def test_unsupported_lang_falls_back_to_accept_language(self):
        response, captured = self._get_with_mocked_pdf(
            lang="fr", headers={"HTTP_ACCEPT_LANGUAGE": "gl"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Language"], "gl")
        self.assertEqual(captured["active_language"], "gl")

    def test_language_defaults_to_catalan(self):
        response, captured = self._get_with_mocked_pdf()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Language"], "ca")
        self.assertEqual(captured["active_language"], "ca")
        self.assertEqual(captured["language"], "ca")

    def test_template_keeps_catalan_by_default_and_honours_receipt_language(self):
        from django.template import Context, Template

        with open(
            os.path.join(
                settings.BASE_DIR,
                "billing",
                "templates",
                "payment_proof_template.html",
            ),
            encoding="utf-8",
        ) as template_file:
            template = Template(template_file.read())

        catalan = template.render(Context({}))
        self.assertIn('<html lang="ca">', catalan)
        self.assertIn("<title>Justificant de pagament</title>", catalan)

        with translation.override("es"):
            admin_render = template.render(Context({}))
        self.assertIn('<html lang="ca">', admin_render)
        self.assertIn(
            "<title>Justificant de pagament</title>", admin_render
        )

        english = template.render(Context({"receipt_language": "en"}))
        self.assertIn('<html lang="en">', english)

    def test_endpoint_uses_dedicated_throttle(self):
        self.assertEqual(
            PaymentReceiptOVView.throttle_classes, [PaymentReceiptThrottle]
        )
        self.assertEqual(PaymentReceiptThrottle.rate, "150/min")
        self.assertEqual(PaymentReceiptThrottle.scope, "ov_payment_receipt")


class InvoiceReturnRequestOVTests(TestCase):
    """`POST /ov/invoice/return-request/` — obre una incidència automàtica per
    a una devolució sol·licitada per l'abonat, sense tocar l'estat de la
    factura ni cap pagament."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-return-request-test", password="not-used"
        )

        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("bail_status_returned_token", "-1"),
            ("payment_status_paid_token", "0"),
            ("payment_status_returned_token", "-2"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_confirmed_token", "2"),
            ("invoice_status_cancelled_token", "-6"),
            ("invoice_type_invoice_token", "F"),
        ):
            ConfigProject.objects.update_or_create(
                token=token, defaults={"value": value}
            )

        cls.paid_invoice_status, _ = InvoiceStatus.objects.get_or_create(
            token="0", defaults={"name": "Pagada"}
        )
        cls.confirmed_invoice_status, _ = (
            InvoiceStatus.objects.get_or_create(
                token="2", defaults={"name": "Confirmada"}
            )
        )
        cls.pending_invoice_status, _ = InvoiceStatus.objects.get_or_create(
            token="1", defaults={"name": "Pre-factura"}
        )

        cls.paid_payment_status, _ = PaymentStatus.objects.get_or_create(
            token="0", defaults={"name": "Pagat"}
        )
        cls.returned_payment_status, _ = PaymentStatus.objects.get_or_create(
            token="-2", defaults={"name": "Retornat"}
        )

        cls.open_incident_status, _ = IncidentStatus.objects.update_or_create(
            token="1",
            defaults={"name": "Oberta", "is_default": True, "position": 1},
        )
        IncidentStatus.objects.update_or_create(
            token="2",
            defaults={"name": "Tancada", "is_default": False, "position": 3},
        )
        cls.return_incident_type, _ = IncidentType.objects.update_or_create(
            token="reclamacio", defaults={"name": "Reclamació"}
        )

        cls.holder = Person.objects.create(
            token="12345678A", name="Anna"
        )
        cls.other_holder = Person.objects.create(
            token="11111111A", name="Bernat"
        )
        cls.contract = Contract.objects.create(
            token="RETURN-CONTRACT-1", holder=cls.holder
        )
        cls.other_contract = Contract.objects.create(
            token="RETURN-CONTRACT-2", holder=cls.other_holder
        )

        cls.invoice = cls._create_invoice(
            token="RETURN-INV-1", contract=cls.contract
        )
        cls._create_payment(
            token="RETURN-PAY-1",
            invoice=cls.invoice,
            status=cls.paid_payment_status,
        )

        cls.returned_invoice = cls._create_invoice(
            token="RETURN-INV-2", contract=cls.contract
        )
        cls._create_payment(
            token="RETURN-PAY-2",
            invoice=cls.returned_invoice,
            status=cls.returned_payment_status,
        )

        cls.unpaid_invoice = cls._create_invoice(
            token="RETURN-INV-3",
            contract=cls.contract,
            status=cls.confirmed_invoice_status,
            left_to_pay=Decimal("40.00"),
        )
        # Pagada (status '0') però amb `left_to_pay` obsolet positiu: el senyal
        # de pagaments actualitza l'estat sense re-sincronitzar `left_to_pay`.
        cls.stale_left_to_pay_invoice = cls._create_invoice(
            token="RETURN-INV-4",
            contract=cls.contract,
            left_to_pay=Decimal("10.00"),
        )
        cls._create_payment(
            token="RETURN-PAY-4",
            invoice=cls.stale_left_to_pay_invoice,
            status=cls.paid_payment_status,
        )
        # Pagada (status '0') amb `left_to_pay` NULL.
        cls.null_left_to_pay_invoice = cls._create_invoice(
            token="RETURN-INV-8",
            contract=cls.contract,
            left_to_pay=None,
        )
        cls._create_payment(
            token="RETURN-PAY-8",
            invoice=cls.null_left_to_pay_invoice,
            status=cls.paid_payment_status,
        )
        cls.proforma_invoice = cls._create_invoice(
            token="RETURN-INV-5", contract=cls.contract, type_final="P"
        )
        cls.prefactura_invoice = cls._create_invoice(
            token="RETURN-INV-6",
            contract=cls.contract,
            status=cls.pending_invoice_status,
        )
        cls.other_invoice = cls._create_invoice(
            token="RETURN-INV-7", contract=cls.other_contract
        )

    @classmethod
    def _create_invoice(
        cls,
        token,
        contract,
        status=None,
        type_final="F",
        left_to_pay=Decimal("0.00"),
    ):
        return Invoice.objects.create(
            token=token,
            contract=contract,
            serie_final=f"FC/202609/{token}",
            type_final=type_final,
            total_final=Decimal("40.00"),
            left_to_pay=left_to_pay,
            status=status or cls.paid_invoice_status,
            issue_date=date(2026, 9, 1),
            due_date=date(2026, 9, 30),
        )

    @classmethod
    def _create_payment(cls, token, invoice, status):
        return Payment.objects.create(
            token=token,
            status=status,
            invoice=invoice,
            contract=invoice.contract,
            payment_type="DIRECT_DEBIT",
            payment_type_token="DIRECT_DEBIT",
            amount=Decimal("40.00"),
            payment_date=date(2026, 9, 15),
            customer_token_final="12345678A",
            payer_token_final="12345678A",
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _post(self, **overrides):
        payload = {
            "invoice_token": "RETURN-INV-1",
            "contract_token": "RETURN-CONTRACT-1",
            "reason": "Domiciliació retornada pel banc",
        }
        payload.update(overrides)
        return self.client.post(
            reverse("invoice-return-request-ov"), payload, format="json"
        )

    def test_creates_open_incident_without_changing_invoice(self):
        payment_count = Payment.objects.count()
        movement_count = PaymentMovement.objects.count()
        remittance_return_count = PaymentRemittanceReturn.objects.count()
        status_id = self.invoice.status_id
        left_to_pay = self.invoice.left_to_pay

        response = self._post()

        self.assertEqual(response.status_code, 201)
        self.assertIn("incident_token", response.data)
        self.assertEqual(response.data["invoice_token"], "RETURN-INV-1")
        self.assertEqual(response.data["contract_token"], "RETURN-CONTRACT-1")
        self.assertEqual(response.data["status"]["token"], "1")
        self.assertEqual(response.data["type"]["token"], "reclamacio")

        incident = Incident.objects.get(
            token=response.data["incident_token"]
        )
        self.assertEqual(incident.invoice, self.invoice)
        self.assertEqual(incident.contract, self.contract)
        self.assertEqual(incident.type, self.return_incident_type)
        self.assertEqual(incident.status, self.open_incident_status)
        self.assertTrue(incident.is_active)
        self.assertEqual(
            incident.description, "Domiciliació retornada pel banc"
        )

        self.assertTrue(
            LogIncidentStatusChange.objects.filter(
                object=incident,
                current_status=self.open_incident_status,
                user=self.user,
            ).exists()
        )

        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status_id, status_id)
        self.assertEqual(self.invoice.left_to_pay, left_to_pay)
        self.assertEqual(Payment.objects.count(), payment_count)
        self.assertEqual(PaymentMovement.objects.count(), movement_count)
        self.assertEqual(
            PaymentRemittanceReturn.objects.count(),
            remittance_return_count,
        )

    def test_generated_incident_token_collision_is_resolved(self):
        existing = Incident.objects.create(token="RETURN-COLLISION-0")

        with patch("ov.views.generate_token", return_value=existing.token):
            response = self._post()

        self.assertEqual(response.status_code, 201)
        self.assertNotEqual(response.data["incident_token"], existing.token)
        self.assertEqual(
            Incident.objects.filter(token=response.data["incident_token"]).count(), 1
        )
        existing.refresh_from_db()
        self.assertEqual(existing.token, "RETURN-COLLISION-0")

    def test_duplicate_request_returns_409_and_reuses_incident(self):
        first = self._post()
        second = self._post()

        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 409)
        self.assertEqual(
            second.data["error"], "Return request already exists"
        )
        self.assertEqual(
            second.data["incident_token"], first.data["incident_token"]
        )
        self.assertEqual(
            Incident.objects.filter(invoice=self.invoice).count(), 1
        )

    def test_invoice_already_returned_by_bank_returns_409(self):
        response = self._post(invoice_token="RETURN-INV-2")

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["error"], "Invoice already returned")
        self.assertEqual(
            Incident.objects.filter(invoice=self.returned_invoice).count(), 0
        )

    def test_unpaid_invoice_returns_409(self):
        response = self._post(invoice_token="RETURN-INV-3")

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["error"], "Invoice is not paid")
        self.assertEqual(response.data["status"]["token"], "2")
        self.assertEqual(
            Incident.objects.filter(invoice=self.unpaid_invoice).count(), 0
        )

    def test_stale_left_to_pay_on_paid_invoice_is_accepted(self):
        # El senyal de pagaments marca la factura com a pagada però no
        # re-sincronitza `left_to_pay`, que pot quedar amb un valor positiu.
        # L'estat '0' (Pagada) és la font de veritat i no s'ha de bloquejar.
        self.assertEqual(
            self.stale_left_to_pay_invoice.left_to_pay, Decimal("10.00")
        )

        response = self._post(invoice_token="RETURN-INV-4")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["invoice_token"], "RETURN-INV-4")
        self.assertEqual(
            Incident.objects.filter(
                invoice=self.stale_left_to_pay_invoice
            ).count(),
            1,
        )

    def test_null_left_to_pay_on_paid_invoice_is_accepted(self):
        self.assertIsNone(self.null_left_to_pay_invoice.left_to_pay)

        response = self._post(invoice_token="RETURN-INV-8")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["invoice_token"], "RETURN-INV-8")
        self.assertEqual(
            Incident.objects.filter(
                invoice=self.null_left_to_pay_invoice
            ).count(),
            1,
        )

    def test_unknown_invoice_returns_uniform_404(self):
        response = self._post(invoice_token="RETURN-INV-UNKNOWN")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Invoice not found"})

    def test_proforma_and_prefactura_return_uniform_404(self):
        for invoice_token in ("RETURN-INV-5", "RETURN-INV-6"):
            with self.subTest(invoice_token=invoice_token):
                response = self._post(invoice_token=invoice_token)

                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.data, {"error": "Invoice not found"}
                )

    def test_invoice_of_another_contract_returns_uniform_404(self):
        wrong_contract = self._post(
            invoice_token="RETURN-INV-7",
            contract_token="RETURN-CONTRACT-1",
        )
        wrong_invoice = self._post(
            invoice_token="RETURN-INV-1",
            contract_token="RETURN-CONTRACT-2",
        )

        for response in (wrong_contract, wrong_invoice):
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.data, {"error": "Invoice not found"})

    def test_missing_fields_return_400(self):
        for overrides in (
            {"invoice_token": ""},
            {"contract_token": ""},
            {"reason": ""},
            {"reason": "   "},
        ):
            with self.subTest(overrides=overrides):
                response = self._post(**overrides)

                self.assertEqual(response.status_code, 400)

    def test_missing_config_returns_404(self):
        ConfigProject.objects.filter(
            token="invoice_type_invoice_token"
        ).delete()

        response = self._post()

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Invoice not found"})

    def test_empty_invoice_type_config_returns_404_before_invoice_lookup(self):
        ConfigProject.objects.filter(token="invoice_type_invoice_token").update(
            value=""
        )

        with patch("ov.views.Invoice.objects.select_related") as lookup:
            response = self._post()

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Invoice not found"})
        lookup.assert_not_called()

    def test_requires_authentication(self):
        anonymous = APIClient()

        response = anonymous.post(
            reverse("invoice-return-request-ov"),
            {
                "invoice_token": "RETURN-INV-1",
                "contract_token": "RETURN-CONTRACT-1",
                "reason": "Domiciliació retornada pel banc",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 401)

    def test_endpoint_uses_dedicated_throttle(self):
        self.assertEqual(
            InvoiceReturnRequestOVView.throttle_classes,
            [ReturnRequestThrottle],
        )
        self.assertEqual(ReturnRequestThrottle.rate, "150/min")
        self.assertEqual(
            ReturnRequestThrottle.scope, "ov_invoice_return_request"
        )


NEW_HOLDER_DNI = "00000000T"
NEW_HOLDER_REQUIRED = "This field is required when the holder does not exist."
NEW_HOLDER_FIELDS = {
    "holder_name": "Nova",
    "holder_surname": "Titular Prova",
    "holder_phone": "600000000",
    "holder_email": "titular.nou@example.com",
}


def _new_holder_identification_types():
    """Create the default `dni` and a `nie` identification type for tests."""
    IdentificationType.objects.update(is_default=False)
    dni_type, _ = IdentificationType.objects.update_or_create(
        token="dni", defaults={"name": "DNI", "is_default": True}
    )
    nie_type, _ = IdentificationType.objects.update_or_create(
        token="nie", defaults={"name": "NIE", "is_default": False}
    )
    return dni_type, nie_type


class ContractProcedureOVTests(TestCase):
    """`POST /ov/procedures/contract/` — crea una sol·licitud d'alta de
    contracte (`ContractRequest`) en estat esborrany, sense crear cap
    contracte ni cap ordre, perquè atenció al client la finalitzi."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-contract-procedure-test", password="not-used"
        )

        cls.default_status, _ = ContractRequestStatus.objects.update_or_create(
            token="1", defaults={"name": "Esborrany", "is_default": True}
        )
        ContractRequestStatus.objects.update_or_create(
            token="2", defaults={"name": "Pendent", "is_default": False}
        )
        ContractRequestStatus.objects.update_or_create(
            token="3", defaults={"name": "Finalitzat", "is_default": False}
        )
        cls.cancelled_status, _ = (
            ContractRequestStatus.objects.update_or_create(
                token="-1", defaults={"name": "Cancel·lat", "is_default": False}
            )
        )

        cls.procedure_type, _ = (
            ContractRequestType.objects.update_or_create(
                token="domestic",
                defaults={"name": "Domèstic", "is_active": True},
            )
        )
        cls.inactive_type, _ = (
            ContractRequestType.objects.update_or_create(
                token="industrial",
                defaults={"name": "Industrial", "is_active": False},
            )
        )
        cls.type_without_tariffs, _ = (
            ContractRequestType.objects.update_or_create(
                token="agricultural",
                defaults={"name": "Agrícola", "is_active": True},
            )
        )

        cls.payment_type, _ = PaymentType.objects.update_or_create(
            token="DIRECT_DEBIT", defaults={"name": "Domiciliació bancària"}
        )
        cls.cash_payment_type, _ = PaymentType.objects.update_or_create(
            token="CASH", defaults={"name": "Efectiu"}
        )

        cls.tariff = PriceRate.objects.create(
            token="TR-CHOSEN", name="Tarifa triada", is_active=True
        )
        cls.type_tariff = PriceRate.objects.create(
            token="TR-TYPE", name="Tarifa del tipus", is_active=True
        )
        cls.inactive_tariff = PriceRate.objects.create(
            token="TR-OFF", name="Tarifa inactiva", is_active=False
        )
        cls.order_type = OrderType.objects.create(
            token="OT-ALTA", name="Alta"
        )

        # Paquet amb dues tarifes periòdiques actives i una d'inactiva: la
        # sol·licitud rep les dues actives.
        cls.procedure_type.price_rates.set(
            [cls.tariff, cls.type_tariff, cls.inactive_tariff]
        )
        cls.procedure_type.registration_price_rates.set([cls.type_tariff])
        cls.procedure_type.order_types.set([cls.order_type])

        cls.holder = Person.objects.create(
            token="12345678A", name="Anna", surname="Prova"
        )
        cls.other_holder = Person.objects.create(
            token="11111111A", name="Bernat", surname="Prova"
        )
        cls.dni_type, cls.nie_type = _new_holder_identification_types()

        cls.property = Property.objects.create(
            token="PROP-1", name="Finca 1", is_active=True
        )
        cls.supply_point = SupplyPoint.objects.create(
            token="SP-1", property=cls.property, is_active=True
        )

        cls.property_2 = Property.objects.create(
            token="PROP-2", name="Finca 2", is_active=True
        )
        cls.supply_point_2 = SupplyPoint.objects.create(
            token="SP-2", property=cls.property_2, is_active=True
        )

        cls.property_without_sp = Property.objects.create(
            token="PROP-3", name="Finca 3", is_active=True
        )
        cls.inactive_property = Property.objects.create(
            token="PROP-OFF", name="Finca off", is_active=False
        )

        cls.multi_property = Property.objects.create(
            token="PROP-4", name="Finca 4", is_active=True
        )
        cls.multi_sp_a = SupplyPoint.objects.create(
            token="SP-A", property=cls.multi_property, is_active=True
        )
        cls.multi_sp_b = SupplyPoint.objects.create(
            token="SP-B", property=cls.multi_property, is_active=True
        )

    def setUp(self):
        # El throttle (150/min) usa la cache per defecte, que persisteix entre
        # tests: sense netejar-la, la classe sencera esgota el límit.
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _post(self, **overrides):
        payload = {
            "holder_dni": "12345678A",
            "property_token": "PROP-1",
            "procedure_type_token": "domestic",
            "payment_type_token": "DIRECT_DEBIT",
            "iban": "ES91 2100 0418 4502 0005 1332",
            "iban_holder_name": "Anna Prova",
            "iban_holder_dni": "12345678a",
            "iban_holder_swift": "CAIXESBBXXX",
            "observation": "Alta sol·licitada des de l'OV",
        }
        payload.update(overrides)
        return self.client.post(
            reverse("contract-procedure-ov"), payload, format="json"
        )

    def _created_request(self, response):
        return ContractRequest.objects.get(
            token=response.data["contract_request_token"]
        )

    def test_package_without_periodic_tariffs_is_rejected(self):
        quota = ContractRequestType.objects.create(
            token="first-quota", name="Quota", is_active=True
        )
        quota.registration_price_rates.set([self.type_tariff])

        response = self._post(procedure_type_token="first-quota")

        self.assertEqual(response.status_code, 400)

    def test_reconnection_package_is_rejected_on_registration(self):
        """El reenganxe només s'ofereix a /ov/addresses/: l'alta el rebutja,
        sol o junt amb altres paquets, i no crea cap sol·licitud."""
        reopen = PriceRate.objects.create(
            token="TR-REOPEN", name="Reenganxe", is_active=True,
            is_supply_reopen_fee=True,
        )
        reconnection = ContractRequestType.objects.create(
            token="reconnection", name="Reenganxe", is_active=True
        )
        reconnection.registration_price_rates.set([reopen])
        quota = ContractRequestType.objects.create(
            token="first-quota", name="Quota", is_active=True
        )
        quota.registration_price_rates.set([self.type_tariff])
        requests_before = ContractRequest.objects.count()

        for tokens in (
            "reconnection",
            ["reconnection", "domestic"],
            ["first-quota", "reconnection"],
        ):
            response = self._post(procedure_type_token=tokens)
            self.assertEqual(response.status_code, 400, tokens)
            self.assertIn("reconnection", response.json()["error"])

        self.assertEqual(ContractRequest.objects.count(), requests_before)

    def test_inactive_reopen_rate_does_not_block_registration(self):
        """Una tarifa de reenganxe inactiva no fa que el paquet es rebutgi."""
        reopen = PriceRate.objects.create(
            token="TR-REOPEN-OFF", name="Reenganxe", is_active=False,
            is_supply_reopen_fee=True,
        )
        package = ContractRequestType.objects.create(
            token="old-reconnection", name="Antic", is_active=True
        )
        package.registration_price_rates.set([reopen, self.type_tariff])

        response = self._post(procedure_type_token=["old-reconnection", "domestic"])

        self.assertEqual(response.status_code, 201)

    def test_creates_draft_request_without_creating_contract(self):
        contract_count = Contract.objects.count()

        response = self._post()

        self.assertEqual(response.status_code, 201)
        request_obj = self._created_request(response)
        self.assertEqual(request_obj.person, self.holder)
        self.assertEqual(request_obj.holder, self.holder)
        self.assertEqual(
            request_obj.supply_point_default, self.supply_point
        )
        self.assertEqual(
            list(request_obj.supply_points.all()), [self.supply_point]
        )
        self.assertEqual(request_obj.type, self.procedure_type)
        self.assertEqual(request_obj.status, self.default_status)
        self.assertIsNotNone(request_obj.requested_at)
        self.assertIsNone(request_obj.approved_at)
        self.assertTrue(request_obj.is_active)
        self.assertIsNotNone(request_obj.payment)
        self.assertEqual(Contract.objects.count(), contract_count)

        self.assertEqual(
            response.data["contract_request_token"], request_obj.token
        )
        self.assertEqual(response.data["status"]["token"], "1")
        self.assertEqual(response.data["type"]["token"], "domestic")
        self.assertEqual(response.data["person"]["token"], "12345678A")
        self.assertEqual(response.data["supply_point"]["token"], "SP-1")
        self.assertEqual(
            response.data["payment"]["iban"],
            "******1332",
        )

    def test_language_is_stored_in_the_request(self):
        # L'idioma de la sol·licitud és el dels documents que se'n generen
        for language in ("gl", "es", "en", "ca"):
            with self.subTest(language=language):
                response = self._post(language=language)

                self.assertEqual(response.status_code, 201)
                self.assertEqual(self._created_request(response).language, language)
                # Sense sol·licitud oberta, la següent alta de la mateixa finca no dona 409
                self._created_request(response).delete()

    def test_unsupported_language_returns_400(self):
        response = self._post(language="xx")

        self.assertEqual(response.status_code, 400)

    def test_assigns_every_active_periodic_tariff_of_the_type(self):
        response = self._post()

        self.assertEqual(response.status_code, 201)
        request_obj = self._created_request(response)
        contract_price_rates = list(
            request_obj.price_rates.select_related(
                "price_rate", "supply_point"
            )
        )
        self.assertEqual(
            {cpr.price_rate for cpr in contract_price_rates},
            {self.tariff, self.type_tariff},
        )
        self.assertEqual(len(contract_price_rates), 2)
        for cpr in contract_price_rates:
            self.assertEqual(cpr.supply_point, self.supply_point)
            self.assertTrue(cpr.is_active)

    def test_tariff_token_is_ignored(self):
        # Les integracions que encara l'envien no fallen, però no compta.
        response = self._post(tariff_token="TR-UNKNOWN")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            {
                cpr.price_rate
                for cpr in self._created_request(response).price_rates.all()
            },
            {self.tariff, self.type_tariff},
        )

    def _second_package(self, tariff_product=None):
        """Paquet addicional amb una tarifa periòdica, una de contractació i
        una ordre pròpies."""
        package = ContractRequestType.objects.create(
            token="sewer", name="Clavegueram", is_active=True
        )
        tariff = PriceRate.objects.create(
            token="TR-SEWER",
            name="Clavegueram",
            is_active=True,
            product=tariff_product,
        )
        registration = PriceRate.objects.create(
            token="TR-SEWER-REG", name="Escomesa", is_active=True
        )
        order_type = OrderType.objects.create(token="OT-SEWER", name="Obra")
        package.price_rates.set([tariff])
        package.registration_price_rates.set([registration])
        package.order_types.set([order_type])
        return package, tariff, registration, order_type

    def test_several_packages_get_the_union_of_their_tariffs(self):
        package, tariff, registration, order_type = self._second_package()

        response = self._post(procedure_type_token=["domestic", "sewer"])

        self.assertEqual(response.status_code, 201)
        request_obj = self._created_request(response)
        self.assertEqual(request_obj.type, self.procedure_type)
        self.assertEqual(response.data["type"]["token"], "domestic")
        self.assertEqual(
            {cpr.price_rate for cpr in request_obj.price_rates.all()},
            {self.tariff, self.type_tariff, tariff},
        )
        self.assertEqual(
            set(request_obj.registration_price_rates.all()),
            {self.type_tariff, registration},
        )
        self.assertEqual(
            set(request_obj.order_types.all()),
            {self.order_type, order_type},
        )

    def test_first_package_is_the_request_type(self):
        self._second_package()

        response = self._post(procedure_type_token=["sewer", "domestic"])

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            self._created_request(response).type.token, "sewer"
        )

    def test_shared_tariff_between_packages_is_assigned_once(self):
        package, _, _, _ = self._second_package()
        package.price_rates.add(self.tariff)

        response = self._post(
            procedure_type_token=["domestic", "sewer", "domestic"]
        )

        self.assertEqual(response.status_code, 201)
        rates = list(self._created_request(response).price_rates.all())
        self.assertEqual(len(rates), 3)

    def test_different_tariffs_of_the_same_product_return_400(self):
        product = Product.objects.create(token="WATER", name="Aigua")
        PriceRate.objects.filter(pk=self.tariff.pk).update(product=product)
        self._second_package(tariff_product=product)
        count = ContractRequest.objects.count()

        response = self._post(procedure_type_token=["domestic", "sewer"])

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {
                "error": (
                    "Procedure types have different tariffs for the same "
                    "product"
                ),
                "products": ["WATER"],
            },
        )
        self.assertEqual(ContractRequest.objects.count(), count)

    def test_package_without_tariffs_is_allowed_with_another_package(self):
        response = self._post(
            procedure_type_token=["agricultural", "domestic"]
        )

        self.assertEqual(response.status_code, 201)
        request_obj = self._created_request(response)
        self.assertEqual(request_obj.type, self.type_without_tariffs)
        self.assertEqual(
            {cpr.price_rate for cpr in request_obj.price_rates.all()},
            {self.tariff, self.type_tariff},
        )

    def test_unknown_or_inactive_package_in_list_returns_404(self):
        for tokens in (["domestic", "unknown"], ["domestic", "industrial"]):
            with self.subTest(tokens=tokens):
                response = self._post(procedure_type_token=tokens)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.data, {"error": "Procedure type not found"}
                )

    def test_invalid_procedure_type_token_returns_400(self):
        for value in (
            [],
            [""],
            [1],
            {"token": "domestic"},
            1,
            ["x" * 256],
            "domestic\x00",
            ["domestic\x00"],
            ["domestic"] * 21,
        ):
            with self.subTest(value=value):
                response = self._post(procedure_type_token=value)
                self.assertEqual(response.status_code, 400)
                self.assertIn("procedure_type_token", response.data)

    def test_type_without_active_periodic_tariffs_returns_400(self):
        self.type_without_tariffs.price_rates.set([self.inactive_tariff])
        count = ContractRequest.objects.count()

        response = self._post(procedure_type_token="agricultural")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"error": "Procedure type has no active periodic tariffs"},
        )
        self.assertEqual(ContractRequest.objects.count(), count)

    def test_reuses_an_active_contract_price_rate_when_duplicates_exist(self):
        inactive = ContractPriceRate.objects.create(
            supply_point=self.supply_point, price_rate=self.tariff, is_active=False
        )
        active_rates = [
            ContractPriceRate.objects.create(
                supply_point=self.supply_point, price_rate=self.tariff, is_active=True
            )
            for _ in range(2)
        ]
        count = ContractPriceRate.objects.count()

        response = self._post()

        self.assertEqual(response.status_code, 201)
        chosen = self._created_request(response).price_rates.get(
            price_rate=self.tariff
        )
        self.assertIn(chosen, active_rates)
        self.assertTrue(chosen.is_active)
        # Només es crea la de l'altra tarifa del paquet.
        self.assertEqual(ContractPriceRate.objects.count(), count + 1)
        inactive.refresh_from_db()
        self.assertFalse(inactive.is_active)

    def test_creates_active_contract_price_rate_when_only_inactive_exists(self):
        inactive = ContractPriceRate.objects.create(
            supply_point=self.supply_point, price_rate=self.tariff, is_active=False
        )
        count = ContractPriceRate.objects.count()

        response = self._post()

        self.assertEqual(response.status_code, 201)
        chosen = self._created_request(response).price_rates.get(
            price_rate=self.tariff
        )
        self.assertNotEqual(chosen.pk, inactive.pk)
        self.assertTrue(chosen.is_active)
        self.assertEqual(chosen.supply_point, self.supply_point)
        self.assertEqual(chosen.price_rate, self.tariff)
        # La de la tarifa triada i la de l'altra tarifa del paquet.
        self.assertEqual(ContractPriceRate.objects.count(), count + 2)
        inactive.refresh_from_db()
        self.assertFalse(inactive.is_active)

    def test_registration_rates_and_order_types_come_from_type(self):
        response = self._post()

        self.assertEqual(response.status_code, 201)
        request_obj = self._created_request(response)
        self.assertEqual(
            set(request_obj.registration_price_rates.all()),
            set(self.procedure_type.registration_price_rates.all()),
        )
        self.assertEqual(
            set(request_obj.order_types.all()),
            set(self.procedure_type.order_types.all()),
        )

    def test_creates_person_bank_and_general_payment(self):
        response = self._post()

        self.assertEqual(response.status_code, 201)
        request_obj = self._created_request(response)
        general_payment = request_obj.payment
        self.assertEqual(general_payment.type, self.payment_type)
        self.assertTrue(general_payment.is_active)

        person_bank = general_payment.IBAN
        self.assertIsNotNone(person_bank)
        self.assertEqual(person_bank.person, self.holder)
        self.assertEqual(
            person_bank.iban, "ES9121000418450200051332"
        )
        self.assertEqual(person_bank.swift, "CAIXESBBXXX")
        self.assertEqual(person_bank.name, "Anna Prova")
        self.assertEqual(person_bank.dni, "12345678A")

    def test_writes_status_change_log(self):
        response = self._post()

        self.assertEqual(response.status_code, 201)
        request_obj = self._created_request(response)
        log = LogContractRequestStatus.objects.get(object=request_obj)
        self.assertIsNone(log.previous_status)
        self.assertEqual(log.current_status, self.default_status)
        self.assertEqual(log.user, self.user)
        self.assertEqual(
            log.observation, "Alta sol·licitada des de l'OV"
        )

    def test_non_direct_debit_does_not_require_iban(self):
        response = self._post(
            payment_type_token="CASH",
            iban="",
            iban_holder_name="",
            iban_holder_dni="",
            iban_holder_swift="",
        )

        self.assertEqual(response.status_code, 201)
        request_obj = self._created_request(response)
        self.assertEqual(request_obj.payment.type, self.cash_payment_type)
        self.assertIsNone(request_obj.payment.IBAN)
        self.assertEqual(response.data["payment"]["iban"], "")

    def test_duplicate_open_request_returns_409_and_reuses_token(self):
        first = self._post()
        second = self._post()

        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 409)
        self.assertEqual(
            second.data["error"], "Contract request already exists"
        )
        self.assertEqual(
            second.data["contract_request_token"],
            first.data["contract_request_token"],
        )
        self.assertEqual(
            ContractRequest.objects.filter(
                person=self.holder,
                supply_point_default=self.supply_point,
            ).count(),
            1,
        )

    def test_other_holder_open_request_blocks(self):
        existing = ContractRequest.objects.create(
            token="OTHER-HOLDER", supply_point_default=self.supply_point,
            status=self.default_status, is_active=True,
        )
        response = self._post()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["contract_request_token"], existing.token)

    def test_cancelled_request_does_not_block(self):
        ContractRequest.objects.create(
            token="CR-CANCELLED",
            person=self.holder,
            holder=self.holder,
            supply_point_default=self.supply_point,
            status=self.cancelled_status,
            is_active=True,
        )

        response = self._post()

        self.assertEqual(response.status_code, 201)

    def test_existing_holder_with_only_dni_does_not_create_person(self):
        """An existing holder needs only the DNI and no Person is created."""

        person_count = Person.objects.count()

        response = self._post()

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Person.objects.count(), person_count)
        self.assertEqual(self._created_request(response).holder, self.holder)

    def test_existing_holder_ignores_new_holder_fields(self):
        """Personal fields sent for an existing holder do not modify it."""

        response = self._post(**NEW_HOLDER_FIELDS)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(self._created_request(response).holder, self.holder)
        self.holder.refresh_from_db()
        self.assertEqual(self.holder.name, "Anna")
        self.assertEqual(self.holder.surname, "Prova")
        self.assertFalse(PersonContact.objects.filter(person=self.holder).exists())

    def test_unknown_holder_without_personal_data_returns_400(self):
        """An unknown DNI without personal data returns 400 per missing field."""

        request_count = ContractRequest.objects.count()

        response = self._post(holder_dni=NEW_HOLDER_DNI)

        self.assertEqual(response.status_code, 400)
        for field in ("holder_name", "holder_surname", "holder_phone", "holder_email"):
            self.assertEqual(response.data[field], [NEW_HOLDER_REQUIRED])
        self.assertFalse(Person.objects.filter(token=NEW_HOLDER_DNI).exists())
        self.assertEqual(ContractRequest.objects.count(), request_count)

    def test_bank_account_dni_cannot_resolve_a_different_holder(self):
        """A bank account DNI of another person is treated as a new holder."""

        PersonBank.objects.create(
            person=self.holder, dni=NEW_HOLDER_DNI, iban="ES9121000418450200051332"
        )
        request_count = ContractRequest.objects.count()

        response = self._post(holder_dni=NEW_HOLDER_DNI)

        # The bank DNI does not identify the holder: it is treated as new.
        self.assertEqual(response.status_code, 400)
        self.assertIn("holder_name", response.data)
        self.assertEqual(ContractRequest.objects.count(), request_count)

    def test_unknown_holder_with_personal_data_creates_and_links_person(self):
        """An unknown DNI with full data creates the Person and links it."""

        response = self._post(holder_dni=NEW_HOLDER_DNI, **NEW_HOLDER_FIELDS)

        self.assertEqual(response.status_code, 201)
        person = Person.objects.get(token=NEW_HOLDER_DNI)
        self.assertEqual(person.name, "Nova")
        self.assertEqual(person.surname, "Titular Prova")
        self.assertFalse(person.is_juridic)
        self.assertEqual(person.identification_type, self.dni_type)
        self.assertTrue(person.dni_validated)
        self.assertIsNotNone(person.piggy_bank)
        self.assertEqual(person.piggy_bank.token, NEW_HOLDER_DNI)
        contact = PersonContact.objects.get(person=person)
        self.assertEqual(contact.phone, "600000000")
        self.assertEqual(contact.email, "titular.nou@example.com")
        self.assertTrue(contact.is_default)
        self.assertTrue(contact.is_active)

        request_obj = self._created_request(response)
        self.assertEqual(request_obj.person, person)
        self.assertEqual(request_obj.holder, person)
        self.assertEqual(request_obj.payment.IBAN.person, person)
        self.assertEqual(response.data["person"]["token"], NEW_HOLDER_DNI)
        self.assertEqual(response.data["person"]["name"], "Nova")

    def test_new_holder_contact_is_linked_to_request_and_contract(self):
        """The new holder's contact is bound to the request, so the contract
        created from it exposes phone and email through the OV serializer."""

        from ov.serializers import BillingDataOVSerializer

        response = self._post(holder_dni=NEW_HOLDER_DNI, **NEW_HOLDER_FIELDS)

        self.assertEqual(response.status_code, 201)
        person = Person.objects.get(token=NEW_HOLDER_DNI)
        contact = PersonContact.objects.get(person=person)
        request_obj = self._created_request(response)
        self.assertEqual(list(request_obj.contacts.all()), [contact])
        self.assertEqual(request_obj.person_contact_email, contact)

        # Same copy `contract_service` performs from the request.
        ConfigProject.objects.get_or_create(
            token="contract_terminated_status", defaults={"value": "terminated"}
        )
        contract = Contract.objects.create(
            token="C-3389-NEW",
            holder=person,
            supply_point_default=self.supply_point,
            contract_request=request_obj,
            person_contact_email=request_obj.person_contact_email,
        )
        contract.contacts.set(request_obj.contacts.all())
        data = BillingDataOVSerializer(contract).data
        self.assertEqual(data["phone1"], "600000000")
        self.assertEqual(data["email"], "titular.nou@example.com")

    def test_existing_holder_reuses_its_contact_without_duplicating(self):
        """An existing holder's default active contact is reused as is."""

        default = PersonContact.objects.create(
            token="EX-1", person=self.holder, phone="622222222",
            email="titular@example.com", is_default=True, is_active=True,
        )
        other = PersonContact.objects.create(
            token="EX-2", person=self.holder, phone="611111111",
            email="altre@example.com", is_default=False, is_active=True,
        )
        contact_count = PersonContact.objects.count()

        response = self._post(**NEW_HOLDER_FIELDS)

        self.assertEqual(response.status_code, 201)
        request_obj = self._created_request(response)
        self.assertEqual(list(request_obj.contacts.all()), [default])
        self.assertEqual(request_obj.person_contact_email, default)
        self.assertEqual(PersonContact.objects.count(), contact_count)
        default.refresh_from_db()
        self.assertEqual(default.phone, "622222222")
        self.assertNotIn(other, request_obj.contacts.all())

    def test_existing_holder_default_contact_without_email_uses_other_email(self):
        default = PersonContact.objects.create(
            token="EX-1", person=self.holder, phone="622222222",
            is_default=True, is_active=True,
        )
        with_email = PersonContact.objects.create(
            token="EX-2", person=self.holder, email="altre@example.com",
            is_default=False, is_active=True,
        )

        response = self._post()

        request_obj = self._created_request(response)
        self.assertEqual(list(request_obj.contacts.all()), [default])
        self.assertEqual(request_obj.person_contact_email, with_email)

    def test_new_holder_dni_is_normalized(self):
        """The new holder is stored with the normalized DNI as token."""

        response = self._post(
            holder_dni="00.000.000-t", **NEW_HOLDER_FIELDS
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(Person.objects.filter(token=NEW_HOLDER_DNI).exists())

    def test_new_holder_explicit_identification_type(self):
        """An explicit identification type token is stored on the new holder."""

        response = self._post(
            holder_dni=NEW_HOLDER_DNI,
            holder_identification_type_token="nie",
            **NEW_HOLDER_FIELDS,
        )

        self.assertEqual(response.status_code, 201)
        person = Person.objects.get(token=NEW_HOLDER_DNI)
        self.assertEqual(person.identification_type, self.nie_type)
        self.assertFalse(person.dni_validated)

    def test_new_holder_unknown_identification_type_returns_400(self):
        """An unknown identification type token returns 400."""

        response = self._post(
            holder_dni=NEW_HOLDER_DNI,
            holder_identification_type_token="unknown",
            **NEW_HOLDER_FIELDS,
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data["holder_identification_type_token"],
            ["Unknown identification type."],
        )
        self.assertFalse(Person.objects.filter(token=NEW_HOLDER_DNI).exists())

    def test_new_juridic_holder_does_not_need_surname(self):
        """A legal-entity new holder can omit the surname."""

        fields = dict(NEW_HOLDER_FIELDS, holder_surname="", holder_is_juridic=True)

        response = self._post(holder_dni=NEW_HOLDER_DNI, **fields)

        self.assertEqual(response.status_code, 201)
        person = Person.objects.get(token=NEW_HOLDER_DNI)
        self.assertTrue(person.is_juridic)
        self.assertIsNone(person.surname)

    def test_new_holder_invalid_email_returns_400(self):
        """An invalid email for a new holder returns 400."""

        fields = dict(NEW_HOLDER_FIELDS, holder_email="not-an-email")

        response = self._post(holder_dni=NEW_HOLDER_DNI, **fields)

        self.assertEqual(response.status_code, 400)
        self.assertIn("holder_email", response.data)
        self.assertFalse(Person.objects.filter(token=NEW_HOLDER_DNI).exists())

    def test_existing_holder_ignores_invalid_new_holder_fields(self):
        """Invalid personal fields are ignored for an existing holder."""

        response = self._post(
            holder_email="not-an-email", holder_phone="9" * 30
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(self._created_request(response).holder, self.holder)

    def test_new_holder_too_long_phone_returns_400(self):
        """A phone longer than the model allows returns 400 for a new holder."""

        fields = dict(NEW_HOLDER_FIELDS, holder_phone="9" * 21)

        response = self._post(holder_dni=NEW_HOLDER_DNI, **fields)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data["holder_phone"],
            ["Ensure this field has no more than 20 characters."],
        )
        self.assertFalse(Person.objects.filter(token=NEW_HOLDER_DNI).exists())

    def test_existing_token_with_whitespace_is_not_duplicated(self):
        """A stored token with whitespace still matches, so no duplicate is created."""

        legacy = Person.objects.create(token="22222222\tj", name="Llegat")
        person_count = Person.objects.count()

        response = self._post(holder_dni="22222222J", **NEW_HOLDER_FIELDS)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Person.objects.count(), person_count)
        self.assertEqual(self._created_request(response).holder, legacy)

    def test_new_holder_not_created_when_request_is_rejected(self):
        """A request rejected before the transaction creates no Person."""

        response = self._post(
            holder_dni=NEW_HOLDER_DNI,
            property_token="PROP-UNKNOWN",
            **NEW_HOLDER_FIELDS,
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(Person.objects.filter(token=NEW_HOLDER_DNI).exists())

    def test_new_holder_rolled_back_when_creation_fails(self):
        """A downstream failure rolls back the new Person and related rows."""

        request_count = ContractRequest.objects.count()

        with patch.object(
            LogContractRequestStatus.objects,
            "create",
            side_effect=RuntimeError("downstream failure"),
        ):
            with self.assertRaises(RuntimeError):
                self._post(holder_dni=NEW_HOLDER_DNI, **NEW_HOLDER_FIELDS)

        self.assertFalse(Person.objects.filter(token=NEW_HOLDER_DNI).exists())
        self.assertFalse(
            PersonContact.objects.filter(token__startswith=NEW_HOLDER_DNI).exists()
        )
        self.assertFalse(
            PersonPiggyBank.objects.filter(token=NEW_HOLDER_DNI).exists()
        )
        self.assertEqual(ContractRequest.objects.count(), request_count)

    def test_unknown_or_inactive_property_returns_404(self):
        for property_token in ("PROP-UNKNOWN", "PROP-OFF"):
            with self.subTest(property_token=property_token):
                response = self._post(property_token=property_token)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.data, {"error": "Property not found"}
                )

    def test_property_without_supply_point_returns_404(self):
        response = self._post(property_token="PROP-3")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.data, {"error": "Supply point not found"}
        )

    def test_supply_point_of_another_property_returns_404(self):
        response = self._post(
            property_token="PROP-1", supply_point_token="SP-2"
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.data, {"error": "Supply point not found"}
        )

    def test_ambiguous_supply_point_requires_token(self):
        ambiguous = self._post(property_token="PROP-4")
        resolved = self._post(
            property_token="PROP-4", supply_point_token="SP-A"
        )

        self.assertEqual(ambiguous.status_code, 400)
        self.assertEqual(
            ambiguous.data, {"error": "supply_point_token is required"}
        )
        self.assertEqual(resolved.status_code, 201)
        request_obj = self._created_request(resolved)
        self.assertEqual(request_obj.supply_point_default, self.multi_sp_a)

    def test_unknown_or_inactive_procedure_type_returns_404(self):
        for type_token in ("unknown", "industrial"):
            with self.subTest(type_token=type_token):
                response = self._post(
                    procedure_type_token=type_token
                )
                self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    response.data, {"error": "Procedure type not found"}
                )

    def test_unknown_payment_type_returns_404(self):
        response = self._post(payment_type_token="UNKNOWN")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.data, {"error": "Payment type not found"}
        )

    def test_missing_or_blank_fields_return_400(self):
        for field in (
            "holder_dni",
            "property_token",
            "procedure_type_token",
            "payment_type_token",
        ):
            for value in ("", "   "):
                with self.subTest(field=field, value=value):
                    response = self._post(**{field: value})
                    self.assertEqual(response.status_code, 400)

    def test_invalid_iban_returns_400(self):
        for iban in ("X", "ES9121000418450200051333"):
            with self.subTest(iban=iban):
                response = self._post(iban=iban)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data, {"iban": ["Invalid IBAN."]})
        self.assertFalse(PersonBank.objects.exists())
        self.assertFalse(ContractRequest.objects.exists())

    def test_direct_debit_requires_bank_fields(self):
        response = self._post(
            iban="",
            iban_holder_name="",
            iban_holder_dni="",
            iban_holder_swift="",
        )

        self.assertEqual(response.status_code, 400)
        # El SWIFT/BIC no és obligatori: sense IBAN no hi ha res a deduir.
        self.assertEqual(
            set(response.data["error"].keys()),
            {"iban", "iban_holder_name", "iban_holder_dni"},
        )

    def test_direct_debit_without_swift_deduces_bic_from_spanish_iban(self):
        response = self._post(iban_holder_swift="")

        self.assertEqual(response.status_code, 201)
        request_obj = self._created_request(response)
        self.assertEqual(request_obj.payment.IBAN.swift, "CAIXESBBXXX")

    def test_direct_debit_keeps_swift_sent(self):
        response = self._post(iban_holder_swift="BSABESBBXXX")

        self.assertEqual(response.status_code, 201)
        request_obj = self._created_request(response)
        self.assertEqual(request_obj.payment.IBAN.swift, "BSABESBBXXX")

    def test_direct_debit_requires_swift_when_bic_cannot_be_deduced(self):
        response = self._post(
            iban="DE89 3704 0044 0532 0130 00", iban_holder_swift=None
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.data["error"]), {"iban_holder_swift"})
        self.assertFalse(PersonBank.objects.exists())
        self.assertFalse(ContractRequest.objects.exists())

    def test_requires_authentication(self):
        anonymous = APIClient()

        response = anonymous.post(
            reverse("contract-procedure-ov"),
            {
                "holder_dni": "12345678A",
                "property_token": "PROP-1",
                "procedure_type_token": "domestic",
                "payment_type_token": "DIRECT_DEBIT",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 401)

    def test_endpoint_uses_dedicated_throttle(self):
        self.assertEqual(
            ContractProcedureOVView.throttle_classes,
            [ContractProcedureThrottle],
        )
        self.assertEqual(ContractProcedureThrottle.rate, "150/min")

    def test_route_does_not_shadow_existing_procedures_endpoints(self):
        match = resolve(reverse("contract-procedure-ov"))
        self.assertIs(match.func.view_class, ContractProcedureOVView)

        # Les rutes de SEPA del mateix prefix continuen resolent-se a la seva
        # vista i no a la nova.
        sepa_match = resolve(
            reverse("upload-sepa-signed-ov", args=["CONTRACT-1"])
        )
        self.assertNotEqual(sepa_match.url_name, "contract-procedure-ov")


@override_settings(OV_SIGNED_CONTRACT_MAX_BYTES=1024)
class ContractProcedureSepaSignedOVTests(TestCase):
    """`POST /ov/procedures/contract/` amb el mandat SEPA signat en base64
    (`sepa_signed`): es desa com a mandat de la forma de pagament de la
    sol·licitud, i si el document no és vàlid no es crea res."""

    PDF = b"%PDF-1.4 mandat signat de prova"

    @classmethod
    def setUpClass(cls):
        cls._storage_dir = tempfile.mkdtemp()
        cls._storage_override = override_settings(
            DOCUMENT_STORAGE_PATH=cls._storage_dir
        )
        cls._storage_override.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._storage_override.disable()
        shutil.rmtree(cls._storage_dir, ignore_errors=True)

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-contract-procedure-sepa-test", password="not-used"
        )
        ContractRequestStatus.objects.update_or_create(
            token="1", defaults={"name": "Esborrany", "is_default": True}
        )
        procedure_type, _ = ContractRequestType.objects.update_or_create(
            token="domestic", defaults={"name": "Domèstic", "is_active": True}
        )
        PaymentType.objects.update_or_create(
            token="DIRECT_DEBIT", defaults={"name": "Domiciliació bancària"}
        )
        PaymentType.objects.update_or_create(
            token="CASH", defaults={"name": "Efectiu"}
        )
        procedure_type.price_rates.set(
            [PriceRate.objects.create(token="TR-CHOSEN", name="Tarifa", is_active=True)]
        )
        cls.holder = Person.objects.create(
            token="12345678A", name="Anna", surname="Prova"
        )
        _new_holder_identification_types()
        prop = Property.objects.create(token="PROP-1", name="Finca", is_active=True)
        SupplyPoint.objects.create(token="SP-1", property=prop, is_active=True)

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _post(self, **overrides):
        payload = {
            "holder_dni": "12345678A",
            "property_token": "PROP-1",
            "procedure_type_token": "domestic",
            "payment_type_token": "DIRECT_DEBIT",
            "iban": "ES91 2100 0418 4502 0005 1332",
            "iban_holder_name": "Anna Prova",
            "iban_holder_dni": "12345678A",
            "iban_holder_swift": "CAIXESBBXXX",
            "sepa_signed": base64.b64encode(self.PDF).decode(),
        }
        payload.update(overrides)
        return self.client.post(
            reverse("contract-procedure-ov"), payload, format="json"
        )

    def _mandate(self, response):
        contract_request = ContractRequest.objects.get(
            token=response.data["contract_request_token"]
        )
        return GeneralPaymentSepaDocument.objects.get(
            general_payment=contract_request.payment
        )

    def _assert_nothing_created(self, response, expected_status):
        self.assertEqual(response.status_code, expected_status)
        self.assertFalse(ContractRequest.objects.exists())
        self.assertFalse(GeneralPayment.objects.exists())
        self.assertFalse(GeneralPaymentSepaDocument.objects.exists())
        self.assertFalse(Document.objects.exists())

    def test_without_document_works_as_before(self):
        for overrides in ({"sepa_signed": None}, {"sepa_signed": ""}):
            with self.subTest(overrides=overrides):
                ContractRequest.objects.all().delete()
                response = self._post(**overrides)

                self.assertEqual(response.status_code, 201)
                self.assertFalse(GeneralPaymentSepaDocument.objects.exists())

        ContractRequest.objects.all().delete()
        payload_without_fields = self._post()
        self.assertEqual(payload_without_fields.status_code, 201)

    def test_valid_document_is_archived_as_the_request_payment_mandate(self):
        response = self._post(sepa_signed_filename="mandat.pdf")

        self.assertEqual(response.status_code, 201)
        mandate = self._mandate(response)
        self.assertTrue(mandate.checked)
        self.assertEqual(mandate.file.entity, "SEPA")
        self.assertEqual(mandate.file.field, "CONTRACT")
        self.assertEqual(mandate.file.document_name, "mandat.pdf")
        with open(mandate.file.location, "rb") as stored:
            self.assertEqual(stored.read(), self.PDF)
        # La resposta no canvia: no exposa res del document.
        self.assertNotIn("sepa_signed", response.data)

    def test_default_filename_and_sanitized_filename(self):
        cases = (
            ({}, "mandat_sepa_signat.pdf"),
            ({"sepa_signed_filename": None}, "mandat_sepa_signat.pdf"),
            ({"sepa_signed_filename": "  "}, "mandat_sepa_signat.pdf"),
            ({"sepa_signed_filename": "../../etc/mandat"}, "mandat.pdf"),
            ({"sepa_signed_filename": "mandat signat.PDF"}, "mandat_signat.PDF"),
        )
        for overrides, expected in cases:
            with self.subTest(overrides=overrides):
                ContractRequest.objects.all().delete()
                response = self._post(**overrides)

                self.assertEqual(response.status_code, 201)
                document = self._mandate(response).file
                self.assertEqual(document.document_name, expected)
                self.assertTrue(
                    os.path.realpath(document.location).startswith(
                        os.path.realpath(self._storage_dir) + os.sep
                    )
                )

    def test_base64_with_line_breaks_is_accepted(self):
        encoded = base64.encodebytes(self.PDF * 3).decode()
        self.assertIn("\n", encoded)

        response = self._post(sepa_signed=encoded)

        self.assertEqual(response.status_code, 201)
        with open(self._mandate(response).file.location, "rb") as stored:
            self.assertEqual(stored.read(), self.PDF * 3)

    def test_invalid_base64_returns_400_and_creates_nothing(self):
        response = self._post(sepa_signed="no és base64!!")

        self._assert_nothing_created(response, 400)
        self.assertIn("sepa_signed", response.data)

    def test_non_pdf_returns_400_and_creates_nothing(self):
        response = self._post(
            sepa_signed=base64.b64encode(b"PK\x03\x04 un zip").decode()
        )

        self._assert_nothing_created(response, 400)
        self.assertIn("sepa_signed", response.data)

    def test_too_large_document_returns_413_and_creates_nothing(self):
        # Tant si el text en base64 ja passa del límit com si només el passen
        # els bytes descodificats (1025 bytes caben en 1368 caràcters).
        for content in (b"%PDF-" + b"x" * 2000, b"%PDF-" + b"x" * 1020):
            with self.subTest(size=len(content)):
                response = self._post(
                    sepa_signed=base64.b64encode(content).decode()
                )

                self._assert_nothing_created(response, 413)
                self.assertIn("sepa_signed", response.data)

    def test_document_at_the_limit_is_accepted(self):
        content = b"%PDF-" + b"x" * 1019

        response = self._post(sepa_signed=base64.b64encode(content).decode())

        self.assertEqual(response.status_code, 201)

    @override_settings(OV_SIGNED_CONTRACT_MAX_BYTES=10 * 1024 * 1024)
    def test_document_over_django_memory_limit_is_accepted(self):
        # El JSON passa de DATA_UPLOAD_MAX_MEMORY_SIZE (2,5 MiB): el middleware
        # de registre no pot llegir `request.body`, però DRF llegeix el cos
        # igualment i l'alta es crea.
        content = b"%PDF-" + os.urandom(3 * 1024 * 1024)
        self.assertGreater(
            len(base64.b64encode(content)), settings.DATA_UPLOAD_MAX_MEMORY_SIZE
        )

        response = self._post(sepa_signed=base64.b64encode(content).decode())

        self.assertEqual(response.status_code, 201)
        with open(self._mandate(response).file.location, "rb") as stored:
            self.assertEqual(stored.read(), content)

    def test_body_without_content_length_is_limited_by_the_parser(self):
        class TinyParser(LimitedJSONParser):
            def get_max_bytes(self):
                return 20

        parser = TinyParser()
        self.assertEqual(parser.parse(BytesIO(b'{"a": "b"}')), {"a": "b"})
        with self.assertRaises(RequestBodyTooLarge):
            parser.parse(BytesIO(b'{"a": "' + b"x" * 30 + b'"}'))
        with self.assertRaises(ParseError) as raised:
            parser.parse(BytesIO(b"{no json"))
        # Sense el detall de l'excepció de Python.
        self.assertEqual(str(raised.exception.detail), "JSON parse error.")

    def test_view_uses_the_limited_json_parser(self):
        json_parsers = [
            parser
            for parser in ContractProcedureOVView.parser_classes
            if parser.media_type == "application/json"
        ]
        self.assertEqual(len(json_parsers), 1)
        self.assertTrue(issubclass(json_parsers[0], LimitedJSONParser))

    def test_too_large_body_returns_413_before_reading_it(self):
        response = self.client.post(
            reverse("contract-procedure-ov"),
            data=b"{}",
            content_type="application/json",
            CONTENT_LENGTH=str(10 * 1024 * 1024),
        )

        self.assertEqual(response.status_code, 413)
        self.assertFalse(ContractRequest.objects.exists())

    def test_new_holder_not_created_when_document_is_invalid(self):
        response = self._post(
            holder_dni="87654321X",
            holder_name="Nou",
            holder_surname="Titular",
            holder_email="nou@example.com",
            holder_phone="600000000",
            sepa_signed="%%%",
        )

        self._assert_nothing_created(response, 400)
        self.assertFalse(Person.objects.filter(token="87654321X").exists())

    def test_document_with_non_direct_debit_returns_400_and_creates_nothing(self):
        response = self._post(payment_type_token="CASH")

        self._assert_nothing_created(response, 400)
        self.assertIn("sepa_signed", response.data)

    def test_archive_failure_rolls_back_the_request(self):
        with patch(
            "ov.views.upload_document", side_effect=OSError("disc ple")
        ):
            with self.assertRaises(OSError):
                self._post()

        self.assertFalse(ContractRequest.objects.exists())
        self.assertFalse(GeneralPaymentSepaDocument.objects.exists())

    def test_post_log_masks_the_document(self):
        with self.assertLogs("post_requests", level="INFO") as logs:
            response = self._post()

        self.assertEqual(response.status_code, 201)
        output = "\n".join(logs.output)
        self.assertNotIn(base64.b64encode(self.PDF).decode(), output)
        self.assertIn("***REDACTED***", output)


class ContractRequestStatusOVTests(TestCase):
    """`GET /ov/procedures/contract/<contract_request_token>/` — seguiment de
    l'estat d'una sol·licitud d'alta: `contract_token` `null` mentre estigui
    pendent i el token del contracte un cop aprovada i enllaçada."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-contract-request-status-test", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
        ):
            if not ConfigProject.objects.filter(token=token).exists():
                ConfigProject.objects.create(token=token, value=value)
        cls.status, _ = ContractRequestStatus.objects.update_or_create(
            token="1", defaults={"name": "Esborrany", "is_default": True}
        )
        cls.type, _ = ContractRequestType.objects.update_or_create(
            token="domestic", defaults={"name": "Domèstic", "is_active": True}
        )
        cls.person = Person.objects.create(
            token="12345678A", name="Anna", surname="Prova"
        )
        cls.supply_point = SupplyPoint.objects.create(
            token="SP-STATUS", is_active=True
        )
        cls.pending_request = ContractRequest.objects.create(
            token="CR-PENDING",
            status=cls.status,
            type=cls.type,
            person=cls.person,
            supply_point_default=cls.supply_point,
        )
        cls.approved_request = ContractRequest.objects.create(
            token="CR-APPROVED",
            status=cls.status,
            type=cls.type,
            person=cls.person,
            supply_point_default=cls.supply_point,
        )
        cls.contract = Contract.objects.create(
            token="CT-STATUS-1", contract_request=cls.approved_request
        )
        cls.inactive_request = ContractRequest.objects.create(
            token="CR-OFF",
            status=cls.status,
            type=cls.type,
            person=cls.person,
            supply_point_default=cls.supply_point,
            is_active=False,
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _get(self, token):
        return self.client.get(
            reverse("contract-request-status-ov", args=[token])
        )

    def test_pending_request_returns_null_contract_token(self):
        response = self._get("CR-PENDING")

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["contract_token"])
        self.assertEqual(
            response.data["status"], {"token": "1", "name": "Esborrany"}
        )
        self.assertEqual(
            response.data["type"], {"token": "domestic", "name": "Domèstic"}
        )
        self.assertEqual(response.data["supply_point"], {"token": "SP-STATUS"})
        self.assertEqual(
            response.data["person"], {"token": "12345678A", "name": "Anna"}
        )

    def test_approved_request_returns_linked_contract_token(self):
        response = self._get("CR-APPROVED")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["contract_token"], "CT-STATUS-1")

    def test_unknown_request_returns_404(self):
        self.assertEqual(self._get("CR-NOPE").status_code, 404)

    def test_inactive_request_returns_404(self):
        self.assertEqual(self._get("CR-OFF").status_code, 404)



class ContractRequestPdfOVTests(TestCase):
    """`GET /ov/procedures/contract/<contract_request_token>/pdf/` — PDF del
    contracte d'una sol·licitud d'alta per signar-lo fora d'Aqua360: es
    reutilitza el ja generat o es genera (i es desa) amb la plantilla de
    l'enviament a signar."""

    PDF_BYTES = b"%PDF-1.4 contracte generat"

    @classmethod
    def setUpClass(cls):
        cls._media_dir = tempfile.mkdtemp()
        cls._media_override = override_settings(MEDIA_ROOT=cls._media_dir)
        cls._media_override.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._media_override.disable()
        shutil.rmtree(cls._media_dir, ignore_errors=True)

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-contract-request-pdf-test", password="not-used"
        )
        cls.user.groups.add(Group.objects.get_or_create(name="ov")[0])
        cls.other_user = User.objects.create_user(
            username="ov-contract-request-pdf-other", password="not-used"
        )
        cls.status, _ = ContractRequestStatus.objects.update_or_create(
            token="1", defaults={"name": "Esborrany", "is_default": True}
        )
        cls.contract_request = ContractRequest.objects.create(
            token="CR-PDF", status=cls.status
        )
        cls.inactive_request = ContractRequest.objects.create(
            token="CR-PDF-OFF", status=cls.status, is_active=False
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _get(self, token="CR-PDF"):
        return self.client.get(reverse("contract-request-pdf-ov", args=[token]))

    @staticmethod
    def _content(response):
        return b"".join(response.streaming_content)

    @patch("ov.views.generate_contract_pdf_bytes")
    def test_generates_saves_and_returns_pdf_when_missing(self, generate):
        generate.return_value = self.PDF_BYTES

        response = self._get()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn('filename="CR-PDF.pdf"', response["Content-Disposition"])
        self.assertEqual(self._content(response), self.PDF_BYTES)
        # Mateixes opcions que l'enviament a signar (Aqua360 Sign).
        generate.assert_called_once_with(
            self.contract_request, include_requested_at=True
        )
        self.contract_request.refresh_from_db()
        self.assertTrue(self.contract_request.contract_file_template)
        with self.contract_request.contract_file_template.open("rb") as stored:
            self.assertEqual(stored.read(), self.PDF_BYTES)

    @patch("ov.views.generate_contract_pdf_bytes")
    def test_reuses_already_generated_pdf(self, generate):
        self.contract_request.contract_file_template.save(
            "CR-PDF.pdf", ContentFile(b"%PDF-1.4 ja generat")
        )

        response = self._get()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._content(response), b"%PDF-1.4 ja generat")
        generate.assert_not_called()

    @patch("ov.views.generate_contract_pdf_bytes")
    def test_regenerates_when_stored_file_is_missing(self, generate):
        generate.return_value = self.PDF_BYTES
        self.contract_request.contract_file_template.save(
            "CR-PDF.pdf", ContentFile(b"%PDF-1.4 perdut")
        )
        os.remove(self.contract_request.contract_file_template.path)

        response = self._get()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._content(response), self.PDF_BYTES)
        generate.assert_called_once()

    @patch("ov.views.generate_contract_pdf_bytes")
    def test_generation_error_returns_500(self, generate):
        generate.side_effect = ContractPdfGenerationError("plantilla")

        response = self._get()

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.data, {"error": "Contract PDF could not be generated"}
        )
        self.contract_request.refresh_from_db()
        self.assertFalse(self.contract_request.contract_file_template)

    @patch("ov.views.generate_contract_pdf_bytes")
    def test_unexpected_generation_error_returns_same_500(self, generate):
        # P. ex. la plantilla configurada no existeix: peta abans de pisa.
        generate.side_effect = TemplateDoesNotExist("contract_template.html")

        response = self._get()

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.data, {"error": "Contract PDF could not be generated"}
        )

    def test_unknown_request_returns_404(self):
        self.assertEqual(self._get("CR-NOPE").status_code, 404)

    def test_inactive_request_returns_404(self):
        self.assertEqual(self._get("CR-PDF-OFF").status_code, 404)

    def test_user_outside_ov_group_gets_403(self):
        self.client.force_authenticate(self.other_user)
        self.assertEqual(self._get().status_code, 403)

    def test_anonymous_gets_401(self):
        self.client.force_authenticate(None)
        self.assertEqual(self._get().status_code, 401)

class ContractRequestSignedUploadOVTests(TestCase):
    """`POST /ov/procedures/contract/<contract_request_token>/signed/` —
    contracte d'una sol·licitud d'alta signat fora d'Aqua360: es desa com el
    que torna Aqua360 Sign (sol·licitud i, si n'hi ha, contracte) i no canvia
    l'estat de la sol·licitud."""

    PDF_BYTES = b"%PDF-1.4 contracte signat"

    @classmethod
    def setUpClass(cls):
        cls._storage_dir = tempfile.mkdtemp()
        cls._storage_override = override_settings(
            DOCUMENT_STORAGE_PATH=cls._storage_dir,
            DOCUMENT_MANAGER_SERVICES={
                **settings.DOCUMENT_MANAGER_SERVICES,
                "contract": "hdd",
            },
        )
        cls._storage_override.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._storage_override.disable()
        shutil.rmtree(cls._storage_dir, ignore_errors=True)

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-contract-request-signed-test", password="not-used"
        )
        cls.user.groups.add(Group.objects.get_or_create(name="ov")[0])
        cls.other_user = User.objects.create_user(
            username="ov-contract-request-signed-other", password="not-used"
        )
        cls.status, _ = ContractRequestStatus.objects.update_or_create(
            token="1", defaults={"name": "Esborrany", "is_default": True}
        )
        cls.contract_request = ContractRequest.objects.create(
            token="CR-SIGNED", status=cls.status
        )
        cls.inactive_request = ContractRequest.objects.create(
            token="CR-SIGNED-OFF", status=cls.status, is_active=False
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _post(self, token="CR-SIGNED", content=None, name="signat.pdf", **data):
        if content is not None or name is not None:
            data.setdefault(
                "file",
                SimpleUploadedFile(
                    name,
                    self.PDF_BYTES if content is None else content,
                    content_type="application/pdf",
                ),
            )
        return self.client.post(
            reverse("contract-request-signed-ov", args=[token]),
            data,
            format="multipart",
        )

    @staticmethod
    def _stored_bytes(document):
        with open(document.location, "rb") as stored:
            return stored.read()

    def test_saves_signed_pdf_on_request(self):
        response = self._post()

        self.assertEqual(response.status_code, 201)
        self.contract_request.refresh_from_db()
        document = self.contract_request.contract_file
        self.assertIsNotNone(document)
        self.assertEqual(
            response.data,
            {
                "contract_request_token": "CR-SIGNED",
                "document_id": document.id,
                "success": True,
            },
        )
        self.assertEqual(self._stored_bytes(document), self.PDF_BYTES)
        # Només s'afegeix el document: l'estat no canvia ni es registra.
        self.assertEqual(self.contract_request.status, self.status)
        self.assertFalse(
            LogContractRequestStatus.objects.filter(
                object=self.contract_request
            ).exists()
        )

    def test_also_saves_on_contract_if_created(self):
        # El signal `terminate_contract_update_bail` el llegeix en desar el
        # contracte.
        ConfigProject.objects.get_or_create(
            token="contract_terminated_status", defaults={"value": "-1"}
        )
        contract = Contract.objects.create(
            token="C-SIGNED",
            status=ContractStatus.objects.get_or_create(
                token="1", defaults={"name": "Active"}
            )[0],
            contract_request=self.contract_request,
        )

        response = self._post()

        self.assertEqual(response.status_code, 201)
        contract.refresh_from_db()
        self.assertEqual(contract.contract_file_id, response.data["document_id"])

    def test_new_upload_replaces_previous(self):
        first = self._post(content=b"%PDF-1.4 primer").data["document_id"]

        response = self._post(content=b"%PDF-1.4 segon")

        self.assertEqual(response.status_code, 201)
        self.assertNotEqual(response.data["document_id"], first)
        self.contract_request.refresh_from_db()
        self.assertEqual(
            self.contract_request.contract_file_id, response.data["document_id"]
        )
        self.assertEqual(
            self._stored_bytes(self.contract_request.contract_file),
            b"%PDF-1.4 segon",
        )

    def test_missing_file_returns_400(self):
        response = self._post(name=None)

        self.assertEqual(response.status_code, 400)
        self.assertIn("file", response.data)

    def test_non_pdf_extension_returns_400(self):
        response = self._post(name="signat.png")

        self.assertEqual(response.status_code, 400)
        self.assertIn("file", response.data)

    def test_non_pdf_content_returns_400(self):
        response = self._post(content=b"no soc un pdf")

        self.assertEqual(response.status_code, 400)
        self.assertIn("file", response.data)

    @override_settings(OV_SIGNED_CONTRACT_MAX_BYTES=10)
    def test_too_large_file_returns_400(self):
        response = self._post()

        self.assertEqual(response.status_code, 400)
        self.assertIn("file", response.data)
        self.contract_request.refresh_from_db()
        self.assertIsNone(self.contract_request.contract_file)

    @override_settings(OV_SIGNED_CONTRACT_MAX_BYTES=10)
    @patch("ov.views.SignedContractUploadSerializer")
    def test_body_larger_than_limit_returns_413_without_parsing(self, serializer):
        # Més gran que el límit + el marge del multipart: es rebutja per la
        # capçalera, abans de llegir el cos.
        response = self._post(content=b"%PDF-" + b"0" * (70 * 1024))

        self.assertEqual(response.status_code, 413)
        serializer.assert_not_called()
        self.contract_request.refresh_from_db()
        self.assertIsNone(self.contract_request.contract_file)

    def test_unknown_request_returns_404(self):
        self.assertEqual(self._post("CR-NOPE").status_code, 404)

    def test_inactive_request_returns_404(self):
        self.assertEqual(self._post("CR-SIGNED-OFF").status_code, 404)

    def test_user_outside_ov_group_gets_403(self):
        self.client.force_authenticate(self.other_user)
        self.assertEqual(self._post().status_code, 403)

    def test_anonymous_gets_401(self):
        self.client.force_authenticate(None)
        self.assertEqual(self._post().status_code, 401)


class BillingPeriodsViewTests(TestCase):
    """`GET /ov/billing-periods/`: cicles en curs i següent derivats del
    facturador del contracte, no d'un calendari fix."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-billing-periods-test", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
        ):
            ConfigProject.objects.update_or_create(
                token=token, defaults={"value": value}
            )
        cls.holder = Person.objects.create(
            token=HOLDER_TOKEN, name="Test", surname="Holder"
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _contract(self, token, biller=None):
        supply_point = None
        if biller is not None:
            route = Route.objects.create(token=f"R-{token}", biller=biller)
            position = RoutePosition.objects.create(route=route)
            prop = Property.objects.create()
            supply_point = SupplyPoint.objects.create(
                token=f"SP-{token}", property=prop, route_position=position
            )
        return Contract.objects.create(
            token=token, holder=self.holder, supply_point_default=supply_point
        )

    def _get(self, token, today):
        with patch("ov.views.timezone.localdate", return_value=today):
            return self.client.get(
                reverse("billing-periods-ov"),
                {"contract_token": token},
                headers={"accept-language": "es"},
            )

    def test_requires_contract_token(self):
        response = self.client.get(reverse("billing-periods-ov"))

        self.assertEqual(response.status_code, 400)

    def test_unknown_contract_returns_404(self):
        response = self._get("UNKNOWN", date(2026, 5, 1))

        self.assertEqual(response.status_code, 404)

    def test_no_biller_uses_model_defaults(self):
        self._contract("BP-NO-BILLER")

        response = self._get("BP-NO-BILLER", date(2026, 11, 5))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(i["year"], i["period_code"], i["is_current"]) for i in response.data],
            [(2026, "4T", True), (2027, "1T", False)],
        )
        self.assertEqual(response.data[0]["months_label"], "octubre-diciembre")
        self.assertEqual(response.data[1]["year_to"], 2027)

    def test_quarterly_with_custom_initial_month(self):
        biller = Biller.objects.create(period_type="trimestral", initial_month="feb")
        self._contract("BP-FEB", biller)

        response = self._get("BP-FEB", date(2026, 1, 20))

        first, second = response.data
        self.assertEqual(
            (
                first["year_from"],
                first["month_from"],
                first["year_to"],
                first["month_to"],
            ),
            (2025, 11, 2026, 1),
        )
        self.assertTrue(first["is_current"])
        self.assertEqual(
            (second["month_from"], second["month_to"], second["is_current"]),
            (2, 4, False),
        )

    def test_bimonthly_and_semiannual_cycles(self):
        self._contract("BP-BIM", Biller.objects.create(period_type="bimestral"))
        self._contract("BP-SEM", Biller.objects.create(period_type="semestral"))

        bimonthly = self._get("BP-BIM", date(2026, 5, 10)).data
        semiannual = self._get("BP-SEM", date(2026, 5, 10)).data

        self.assertEqual(
            [(i["period_code"], i["month_from"], i["month_to"]) for i in bimonthly],
            [("3B", 5, 6), ("4B", 7, 8)],
        )
        self.assertEqual(
            [(i["period_code"], i["month_from"], i["month_to"]) for i in semiannual],
            [("1S", 1, 6), ("2S", 7, 12)],
        )


class ContractTerminationProcedureOVTests(TestCase):
    """`POST /ov/procedures/contract-termination/` — sol·licitud de baixa:
    només el titular, contracte actiu, sense lectures ni bloqueig per deute,
    estat i tipus per defecte i protecció contra duplicats."""

    URL_NAME = "contract-termination-procedure-ov"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-contract-termination-test", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_termination_cancelled_token", "-1"),
            ("contract_terminated_status", "-1"),
            # Requerit pel senyal existent en desar baixes amb estat pendent.
            ("order_status_completed_token", "3"),
        ):
            ConfigProject.objects.update_or_create(
                token=token, defaults={"value": value}
            )

        # Aïlla el test de qualsevol estat/tipus per defecte preexistent.
        ContractTerminationStatus.objects.update(is_default=False)
        ContractTerminationType.objects.update(is_default=False)
        cls.draft = ContractTerminationStatus.objects.create(
            token="1", name="Esborrany", is_default=True
        )
        cls.pending = ContractTerminationStatus.objects.create(
            token="2", name="Pendent"
        )
        cls.completed = ContractTerminationStatus.objects.create(
            token="3", name="Finalitzat"
        )
        cls.cancelled = ContractTerminationStatus.objects.create(
            token="-1", name="Cancel·lat"
        )
        # Tipus de canvi de nom marcat per defecte: no s'ha d'escollir mai.
        ContractTerminationType.objects.create(
            token="4",
            name="Baixa per canvi de titular",
            is_default=True,
            is_change_of_name=True,
        )
        cls.client_type = ContractTerminationType.objects.create(
            token="1", name="Petició del client", is_default=True
        )
        cls.ex_officio_type = ContractTerminationType.objects.create(
            token="2", name="Baixa d'ofici"
        )
        cls.change_of_name_type = ContractTerminationType.objects.create(
            token="5", name="Canvi de nom antic", is_change_of_name=True
        )

        cls.active_status, _ = ContractStatus.objects.update_or_create(
            token="1", defaults={"name": "Actiu"}
        )
        cls.terminated_status, _ = ContractStatus.objects.update_or_create(
            token="-1", defaults={"name": "Baixa"}
        )

        cls.holder = Person.objects.create(
            token="12345678Z", name="Titular", surname="Prova"
        )
        cls.other = Person.objects.create(
            token="87654321Y", name="Altra", surname="Persona"
        )
        cls.contract = Contract.objects.create(
            token="CT-TERM-1",
            holder=cls.holder,
            status=cls.active_status,
            is_active=True,
        )
        cls.inactive_contract = Contract.objects.create(
            token="CT-TERM-OFF",
            holder=cls.holder,
            status=cls.active_status,
            is_active=False,
        )
        cls.terminated_contract = Contract.objects.create(
            token="CT-TERM-DONE",
            holder=cls.holder,
            status=cls.terminated_status,
            is_active=True,
        )
        cls.no_holder_contract = Contract.objects.create(
            token="CT-TERM-NOHOLDER", status=cls.active_status, is_active=True
        )
        cls.null_status_contract = Contract.objects.create(
            token="CT-TERM-NOSTATUS", holder=cls.holder, is_active=True
        )

    def setUp(self):
        # El throttle (150/min) usa la cache per defecte, que persisteix entre
        # tests: sense netejar-la, la classe sencera esgota el límit.
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _post(self, **overrides):
        payload = {
            "contract_token": self.contract.token,
            "holder_dni": self.holder.token,
            "reason_token": self.client_type.token,
            "observation": "Canvi de domicili",
        }
        payload.update(overrides)
        return self.client.post(reverse(self.URL_NAME), payload, format="json")

    def _assert_not_found_without_side_effects(self, response):
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Contract not found"})
        self.assertFalse(ContractTerminationRequest.objects.exists())
        self.assertFalse(ContractTerminationRequestObservation.objects.exists())

    # --- èxit -------------------------------------------------------------

    def test_creates_draft_termination_request(self):
        response = self._post()

        self.assertEqual(response.status_code, 201)
        termination = ContractTerminationRequest.objects.get(
            token=response.data["contract_termination_token"]
        )
        self.assertEqual(response.data["contract_token"], "CT-TERM-1")
        self.assertEqual(
            response.data["status"], {"token": "1", "name": "Esborrany"}
        )
        self.assertEqual(
            response.data["type"], {"token": "1", "name": "Petició del client"}
        )
        self.assertIsNotNone(response.data["created_at"])
        self.assertEqual(
            set(response.data),
            {
                "contract_termination_token",
                "contract_token",
                "status",
                "type",
                "created_at",
            },
        )
        self.assertEqual(termination.contract, self.contract)
        self.assertEqual(termination.person, self.holder)
        self.assertEqual(termination.status, self.draft)
        self.assertEqual(termination.type, self.client_type)
        self.assertIsNotNone(termination.requested_at)
        self.assertIsNone(termination.approved_at)
        self.assertTrue(termination.is_active)
        self.assertTrue(termination.token)

    def test_does_not_change_contract_state(self):
        self._post()

        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, self.active_status)
        self.assertIsNone(self.contract.termination_date)
        self.assertTrue(self.contract.is_active)

    def test_stores_observation_text(self):
        response = self._post(observation="  Text de la baixa  ")

        termination = ContractTerminationRequest.objects.get(
            token=response.data["contract_termination_token"]
        )
        observation = termination.observations.get()
        self.assertEqual(observation.observation, "Text de la baixa")
        self.assertEqual(observation.status_name, "Esborrany")
        self.assertEqual(observation.user, self.user)
        self.assertTrue(observation.is_active)

    def test_holder_dni_is_normalized(self):
        response = self._post(holder_dni=" 12.345-678 z ")

        self.assertEqual(response.status_code, 201)

    def test_readings_and_extra_fields_are_ignored(self):
        readings_before = Reading.objects.count()

        response = self._post(
            reading=1234,
            readings=[{"reading_value": 99}],
            photo="data:image/png;base64,AAAA",
            termination_date="2030-01-01",
            contact_email="someone@example.com",
        )

        self.assertEqual(response.status_code, 201)
        termination = ContractTerminationRequest.objects.get(
            token=response.data["contract_termination_token"]
        )
        self.assertFalse(termination.readings.exists())
        self.assertFalse(termination.bill_cut_reading)
        self.assertEqual(Reading.objects.count(), readings_before)

    def test_unpaid_invoices_do_not_block_the_request(self):
        unpaid, _ = InvoiceStatus.objects.update_or_create(
            token="-1", defaults={"name": "Vencida"}
        )
        # `bulk_create` evita els senyals de facturació, aliens a aquest test.
        Invoice.objects.bulk_create(
            [Invoice(token="TERM-UNPAID", contract=self.contract, status=unpaid)]
        )

        response = self._post()

        self.assertEqual(response.status_code, 201)
        self.assertFalse(
            Invoice.objects.filter(contract_termination__isnull=False).exists()
        )

    def test_contract_without_status_is_not_treated_as_terminated(self):
        response = self._post(contract_token=self.null_status_contract.token)

        self.assertEqual(response.status_code, 201)

    # --- concurrència i atomicitat ---------------------------------------

    def test_contract_row_is_locked_before_checking_duplicates(self):
        with CaptureQueriesContext(connection) as queries:
            response = self._post()

        self.assertEqual(response.status_code, 201)
        contract_table = Contract._meta.db_table
        locking = [
            q["sql"]
            for q in queries.captured_queries
            if "FOR UPDATE" in q["sql"] and contract_table in q["sql"]
        ]
        self.assertEqual(len(locking), 1)
        lock_index = next(
            i
            for i, q in enumerate(queries.captured_queries)
            if q["sql"] == locking[0]
        )
        termination_table = ContractTerminationRequest._meta.db_table
        duplicate_check_index = next(
            i
            for i, q in enumerate(queries.captured_queries)
            if q["sql"].lstrip().upper().startswith("SELECT")
            and f'FROM "{termination_table}"' in q["sql"]
        )
        self.assertLess(lock_index, duplicate_check_index)

    def test_failure_rolls_back_the_termination_request(self):
        with patch(
            "ov.views.ContractTerminationRequestObservation.objects.create",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(RuntimeError):
                self._post()

        self.assertFalse(ContractTerminationRequest.objects.exists())

    # --- reason_token -----------------------------------------------------

    def test_explicit_reason_token_selects_the_type(self):
        response = self._post(reason_token="2")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            response.data["type"], {"token": "2", "name": "Baixa d'ofici"}
        )
        termination = ContractTerminationRequest.objects.get(
            token=response.data["contract_termination_token"]
        )
        self.assertEqual(termination.type, self.ex_officio_type)
        self.assertEqual(termination.status, self.draft)

    def test_reason_token_accepts_change_of_name_types(self):
        for token in ("5", "4"):
            with self.subTest(token=token):
                ContractTerminationRequest.objects.all().delete()

                response = self._post(reason_token=token)

                self.assertEqual(response.status_code, 201)
                termination = ContractTerminationRequest.objects.get(
                    token=response.data["contract_termination_token"]
                )
                self.assertEqual(termination.type.token, token)
                self.assertTrue(termination.type.is_change_of_name)

    def test_unknown_reason_token_returns_400(self):
        response = self._post(reason_token="NOPE")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data, {"reason_token": ["Unknown termination reason."]}
        )
        self.assertFalse(ContractTerminationRequest.objects.exists())
        self.assertFalse(ContractTerminationRequestObservation.objects.exists())

    def test_omitted_null_or_blank_reason_token_uses_default_type(self):
        # El tipus per defecte de canvi de nom (token "4") no s'escull mai.
        for value in (None, "", "   ", "omit"):
            with self.subTest(reason_token=value):
                ContractTerminationRequest.objects.all().delete()
                payload = {
                    "contract_token": self.contract.token,
                    "holder_dni": self.holder.token,
                    "reason_token": value,
                }
                if value == "omit":
                    payload.pop("reason_token")

                response = self.client.post(
                    reverse(self.URL_NAME), payload, format="json"
                )

                self.assertEqual(response.status_code, 201)
                self.assertEqual(
                    response.data["type"],
                    {"token": "1", "name": "Petició del client"},
                )
                termination = ContractTerminationRequest.objects.get(
                    token=response.data["contract_termination_token"]
                )
                self.assertEqual(termination.type, self.client_type)

    def test_omitted_reason_token_without_default_type_returns_500(self):
        ContractTerminationType.objects.update(is_default=False)

        payload = {
            "contract_token": self.contract.token,
            "holder_dni": self.holder.token,
        }
        response = self.client.post(reverse(self.URL_NAME), payload, format="json")

        self.assertEqual(response.status_code, 500)
        self.assertFalse(ContractTerminationRequest.objects.exists())

    # --- diccionari de tipus de baixa ---------------------------------------

    def test_termination_types_dictionary_lists_all_types(self):
        ContractTerminationType.objects.filter(token="2").update(position=1)
        ContractTerminationType.objects.filter(token="1").update(position=2)

        response = self.client.get(
            reverse("contract-termination-types-dictionary-ov")
        )

        self.assertEqual(response.status_code, 200)
        by_token = {item["token"]: item for item in response.data}
        # També els de canvi de nom: `reason_token` els accepta.
        self.assertTrue({"1", "2", "4", "5"} <= set(by_token))
        self.assertEqual(
            by_token["1"],
            {"token": "1", "name": "Petició del client", "is_default": True},
        )
        # Només el tipus que s'aplica sense `reason_token` és per defecte,
        # encara que el de canvi de nom també el tingui marcat.
        self.assertEqual(
            [item["token"] for item in response.data if item["is_default"]],
            ["1"],
        )
        tokens = [item["token"] for item in response.data]
        self.assertLess(tokens.index("2"), tokens.index("1"))

    def test_termination_types_dictionary_without_default(self):
        ContractTerminationType.objects.update(is_default=False)

        response = self.client.get(
            reverse("contract-termination-types-dictionary-ov")
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(any(item["is_default"] for item in response.data))

    def test_termination_types_dictionary_default_is_by_pk(self):
        # Un tipus de canvi de nom amb el mateix token que el per defecte no
        # es marca per defecte; els tipus sense token no es llisten.
        ContractTerminationType.objects.create(
            token="1", name="Duplicat", is_change_of_name=True
        )
        ContractTerminationType.objects.create(token=None, name="Sense token")
        ContractTerminationType.objects.create(token="", name="Token buit")

        response = self.client.get(
            reverse("contract-termination-types-dictionary-ov")
        )

        self.assertEqual(response.status_code, 200)
        defaults = [item for item in response.data if item["is_default"]]
        self.assertEqual(
            defaults,
            [{"token": "1", "name": "Petició del client", "is_default": True}],
        )
        names = {item["name"] for item in response.data}
        self.assertIn("Duplicat", names)
        self.assertNotIn("Sense token", names)
        self.assertNotIn("Token buit", names)

    def test_termination_types_dictionary_uses_general_throttle(self):
        from rest_framework.permissions import IsAuthenticated
        from ov.permissions import IsOVUser
        from ov.throttles import OVGeneralThrottle
        from ov.views import ContractTerminationTypeDictionaryOVView

        self.assertEqual(
            ContractTerminationTypeDictionaryOVView.throttle_classes,
            [OVGeneralThrottle],
        )
        self.assertEqual(
            ContractTerminationTypeDictionaryOVView.permission_classes,
            [IsAuthenticated, IsOVUser],
        )

    def test_reason_token_does_not_need_a_default_type(self):
        ContractTerminationType.objects.update(is_default=False)

        response = self._post(reason_token="2")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["type"]["token"], "2")

    def test_observation_is_stored_with_explicit_reason_token(self):
        response = self._post(reason_token="2", observation="Detall concret")

        termination = ContractTerminationRequest.objects.get(
            token=response.data["contract_termination_token"]
        )
        self.assertEqual(
            termination.observations.get().observation, "Detall concret"
        )

    # --- 404 uniforme -----------------------------------------------------

    def test_unknown_contract_returns_404(self):
        self._assert_not_found_without_side_effects(
            self._post(contract_token="CT-UNKNOWN")
        )

    def test_inactive_contract_returns_404(self):
        self._assert_not_found_without_side_effects(
            self._post(contract_token=self.inactive_contract.token)
        )

    def test_holder_mismatch_returns_404(self):
        self._assert_not_found_without_side_effects(
            self._post(holder_dni=self.other.token)
        )

    def test_contract_without_holder_returns_404(self):
        self._assert_not_found_without_side_effects(
            self._post(contract_token=self.no_holder_contract.token)
        )

    # --- 409 --------------------------------------------------------------

    def test_terminated_contract_returns_409(self):
        response = self._post(contract_token=self.terminated_contract.token)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data, {"error": "Contract already terminated"})
        self.assertFalse(ContractTerminationRequest.objects.exists())

    def test_open_termination_returns_409_with_its_token(self):
        for open_status in (self.draft, self.pending, None):
            with self.subTest(status=getattr(open_status, "token", None)):
                ContractTerminationRequest.objects.all().delete()
                existing = ContractTerminationRequest.objects.create(
                    token="CTR-OPEN",
                    contract=self.contract,
                    status=open_status,
                    is_active=True,
                )

                response = self._post()

                self.assertEqual(response.status_code, 409)
                self.assertEqual(
                    response.data,
                    {
                        "error": "Contract termination already exists",
                        "contract_termination_token": existing.token,
                    },
                )
                self.assertEqual(ContractTerminationRequest.objects.count(), 1)

    def test_closed_or_inactive_terminations_do_not_block(self):
        for closed_status, is_active in (
            (self.completed, True),
            (self.cancelled, True),
            (self.pending, False),
        ):
            with self.subTest(status=closed_status.token, is_active=is_active):
                ContractTerminationRequest.objects.all().delete()
                ContractTerminationRequest.objects.create(
                    token="CTR-CLOSED",
                    contract=self.contract,
                    status=closed_status,
                    is_active=is_active,
                )

                response = self._post()

                self.assertEqual(response.status_code, 201)

    def test_closed_tokens_fall_back_when_config_is_missing(self):
        ConfigProject.objects.filter(
            token__in=[
                "contract_termination_completed_token",
                "contract_termination_cancelled_token",
            ]
        ).delete()
        ContractTerminationRequest.objects.create(
            token="CTR-CANCELLED",
            contract=self.contract,
            status=self.cancelled,
            is_active=True,
        )

        response = self._post()

        self.assertEqual(response.status_code, 201)

    # --- validació i configuració -----------------------------------------

    def test_missing_or_blank_fields_return_400(self):
        for field in ("contract_token", "holder_dni"):
            for value in (None, "", "   "):
                with self.subTest(field=field, value=value):
                    payload = {
                        "contract_token": self.contract.token,
                        "holder_dni": self.holder.token,
                        "reason_token": self.client_type.token,
                        "observation": "Motiu",
                    }
                    if value is None:
                        payload.pop(field)
                    else:
                        payload[field] = value

                    response = self.client.post(
                        reverse(self.URL_NAME), payload, format="json"
                    )

                    self.assertEqual(response.status_code, 400)
                    self.assertIn(field, response.data)
        self.assertFalse(ContractTerminationRequest.objects.exists())

    def test_dni_with_only_separators_returns_400(self):
        response = self._post(holder_dni="-.-")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data, {"error": "DNI is required"})

    def test_observation_longer_than_1000_chars_returns_400(self):
        response = self._post(observation="x" * 1001)

        self.assertEqual(response.status_code, 400)
        self.assertIn("observation", response.data)

    def test_old_reason_field_is_ignored(self):
        response = self.client.post(
            reverse(self.URL_NAME),
            {
                "contract_token": self.contract.token,
                "holder_dni": self.holder.token,
                "reason": "Motiu antic",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["type"]["token"], "1")
        self.assertFalse(ContractTerminationRequestObservation.objects.exists())

    def test_missing_default_status_returns_500(self):
        ContractTerminationStatus.objects.update(is_default=False)

        response = self._post()

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.data, {"error": "Contract termination could not be created"}
        )
        self.assertFalse(ContractTerminationRequest.objects.exists())

    # --- seguretat i encaminament -----------------------------------------

    def test_requires_authentication(self):
        response = APIClient().post(
            reverse(self.URL_NAME),
            {
                "contract_token": self.contract.token,
                "holder_dni": self.holder.token,
                "observation": "Motiu",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 401)
        self.assertFalse(ContractTerminationRequest.objects.exists())

    def test_endpoint_uses_dedicated_throttle(self):
        self.assertEqual(
            ContractTerminationProcedureOVView.throttle_classes,
            [ContractTerminationProcedureThrottle],
        )
        self.assertEqual(
            ContractTerminationProcedureThrottle.scope,
            "ov_procedures_contract_termination",
        )
        self.assertEqual(ContractTerminationProcedureThrottle.rate, "150/min")

    def test_route_does_not_shadow_other_procedures(self):
        self.assertEqual(
            reverse(self.URL_NAME), "/ov/procedures/contract-termination/"
        )
        self.assertIs(
            resolve(reverse(self.URL_NAME)).func.view_class,
            ContractTerminationProcedureOVView,
        )
        self.assertIs(
            resolve(reverse("contract-procedure-ov")).func.view_class,
            ContractProcedureOVView,
        )

def test_omitted_observation_succeeds(self):
        ContractTerminationRequest.objects.all().delete()
        payload = {
            "contract_token": self.contract.token,
            "holder_dni": self.holder.token,
            "reason_token": self.client_type.token,
        }
        response = self.client.post(
            reverse(self.URL_NAME), payload, format="json"
        )
        self.assertEqual(response.status_code, 201)
        termination = ContractTerminationRequest.objects.get(
            token=response.data["contract_termination_token"]
        )
        self.assertFalse(termination.observations.exists())

class ContractChangeProcedureOVTests(TestCase):
    """`POST /ov/procedures/contract-change/` — canvi de nom: baixa del
    contracte actual i sol·licitud d'alta del nou titular, enllaçades, en una
    sola transacció i amb les tarifes periòdiques heretades."""

    URL_NAME = "contract-change-procedure-ov"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-contract-change-test", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_termination_cancelled_token", "-1"),
            ("contract_terminated_status", "-1"),
            ("contract_active_token", "1"),
            ("order_status_completed_token", "3"),
        ):
            ConfigProject.objects.update_or_create(
                token=token, defaults={"value": value}
            )

        ContractRequestStatus.objects.update(is_default=False)
        cls.request_draft, _ = ContractRequestStatus.objects.update_or_create(
            token="1", defaults={"name": "Esborrany", "is_default": True}
        )
        cls.request_cancelled, _ = ContractRequestStatus.objects.update_or_create(
            token="-1", defaults={"name": "Cancel·lat", "is_default": False}
        )

        ContractTerminationStatus.objects.update(is_default=False)
        cls.termination_draft = ContractTerminationStatus.objects.create(
            token="1", name="Esborrany", is_default=True
        )
        cls.termination_pending = ContractTerminationStatus.objects.create(
            token="2", name="Pendent"
        )
        cls.termination_cancelled = ContractTerminationStatus.objects.create(
            token="-1", name="Cancel·lat"
        )
        cls.change_reason = ContractTerminationType.objects.create(
            token="4",
            name="Baixa per canvi de titular",
            is_change_of_name=True,
            position=4,
        )
        cls.client_reason = ContractTerminationType.objects.create(
            token="1", name="Petició del client", is_default=True, position=1
        )

        cls.procedure_type, _ = ContractRequestType.objects.update_or_create(
            token="change-domestic",
            defaults={"name": "Domèstic", "is_active": True},
        )
        ContractRequestType.objects.update_or_create(
            token="change-off", defaults={"name": "Inactiu", "is_active": False}
        )
        cls.registration_rate = PriceRate.objects.create(
            token="CH-REG", name="Drets d'alta", is_active=True
        )
        cls.change_registration_rate = PriceRate.objects.create(
            token="CH-REG-CN", name="Drets canvi de nom", is_active=True
        )
        cls.order_type = OrderType.objects.create(token="CH-OT", name="Alta")
        cls.change_order_type = OrderType.objects.create(
            token="CH-OT-CN", name="Canvi de nom"
        )
        cls.procedure_type.registration_price_rates.set([cls.registration_rate])
        cls.procedure_type.change_of_name_registration_price_rates.set(
            [cls.change_registration_rate]
        )
        cls.procedure_type.order_types.set([cls.order_type])
        cls.procedure_type.change_of_name_order_types.set([cls.change_order_type])

        cls.direct_debit, _ = PaymentType.objects.update_or_create(
            token="DIRECT_DEBIT", defaults={"name": "Domiciliació bancària"}
        )
        cls.cash, _ = PaymentType.objects.update_or_create(
            token="CASH", defaults={"name": "Efectiu"}
        )

        cls.active_status, _ = ContractStatus.objects.update_or_create(
            token="1", defaults={"name": "Actiu"}
        )
        cls.terminated_status, _ = ContractStatus.objects.update_or_create(
            token="-1", defaults={"name": "Baixa"}
        )

        cls.outgoing_holder = Person.objects.create(
            token="12345678Z", name="Sortint", surname="Prova"
        )
        cls.incoming_holder = Person.objects.create(
            token="87654321Y", name="Entrant", surname="Prova"
        )
        cls.dni_type, cls.nie_type = _new_holder_identification_types()

        cls.supply_point = SupplyPoint.objects.create(
            token="SP-CHANGE", is_active=True
        )
        cls.contract = Contract.objects.create(
            token="CT-CHANGE-1",
            holder=cls.outgoing_holder,
            status=cls.active_status,
            supply_point_default=cls.supply_point,
            is_active=True,
        )
        cls.contract.supply_points.set([cls.supply_point])

        water = PriceRate.objects.create(
            token="CH-WATER", name="Aigua", is_active=True
        )
        old_rate = PriceRate.objects.create(
            token="CH-OLD", name="Antiga", is_active=False
        )
        cls.water = water
        cls.active_cpr = ContractPriceRate.objects.create(
            token="CPR-OUTGOING",
            supply_point=cls.supply_point,
            price_rate=water,
            is_active=True,
            is_bop_reference=True,
        )
        inactive_cpr = ContractPriceRate.objects.create(
            supply_point=cls.supply_point, price_rate=water, is_active=False
        )
        inactive_rate_cpr = ContractPriceRate.objects.create(
            supply_point=cls.supply_point, price_rate=old_rate, is_active=True
        )
        cls.contract.price_rates.set(
            [cls.active_cpr, inactive_cpr, inactive_rate_cpr]
        )

        Variable.objects.create(
            token="VR-HOUSING", name="Habitatges", value="2", contract=cls.contract
        )
        Variable.objects.create(
            token="VR-ACA", name="ACA", value="1", contract=cls.contract
        )

        cls.inactive_contract = Contract.objects.create(
            token="CT-CHANGE-OFF",
            holder=cls.outgoing_holder,
            status=cls.active_status,
            supply_point_default=cls.supply_point,
            is_active=False,
        )
        cls.no_holder_contract = Contract.objects.create(
            token="CT-CHANGE-NOHOLDER",
            status=cls.active_status,
            supply_point_default=cls.supply_point,
            is_active=True,
        )
        cls.terminated_contract = Contract.objects.create(
            token="CT-CHANGE-DONE",
            holder=cls.outgoing_holder,
            status=cls.terminated_status,
            supply_point_default=cls.supply_point,
            is_active=True,
        )
        cls.no_supply_point_contract = Contract.objects.create(
            token="CT-CHANGE-NOSP",
            holder=cls.outgoing_holder,
            status=cls.active_status,
            is_active=True,
        )

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _payload(self, outgoing=None, incoming=None):
        payload = {
            "outgoing": {
                "contract_token": self.contract.token,
                "holder_dni": self.outgoing_holder.token,
                "reason_token": self.change_reason.token,
                "observation": "Venda de l'habitatge",
            },
            "incoming": {
                "holder_dni": self.incoming_holder.token,
                "procedure_type_token": self.procedure_type.token,
                "payment_type_token": "DIRECT_DEBIT",
                "iban": "es91 2100 0418 4502 0005 1332",
                "iban_holder_name": "Entrant Prova",
                "iban_holder_dni": "87654321y",
                "iban_holder_swift": "CAIXESBBXXX",
                "language": "ca",
                "observation": "Nou titular",
            },
        }
        payload["outgoing"].update(outgoing or {})
        payload["incoming"].update(incoming or {})
        return payload

    def _post(self, payload=None, **blocks):
        return self.client.post(
            reverse(self.URL_NAME),
            payload if payload is not None else self._payload(**blocks),
            format="json",
        )

    def _assert_nothing_created(self):
        self.assertFalse(ContractTerminationRequest.objects.exists())
        self.assertFalse(
            ContractRequest.objects.filter(is_change_of_name=True).exists()
        )
        self.assertFalse(PersonBank.objects.exists())
        self.assertFalse(GeneralPayment.objects.exists())

    # --- èxit -------------------------------------------------------------

    def test_creates_linked_termination_and_change_of_name_request(self):
        response = self._post()

        self.assertEqual(response.status_code, 201)
        contract_request = ContractRequest.objects.get(
            token=response.data["contract_request_token"]
        )
        termination = ContractTerminationRequest.objects.get(
            token=response.data["contract_termination_token"]
        )
        self.assertEqual(response.data["contract_token"], "CT-CHANGE-1")
        self.assertEqual(
            response.data["contract_request_status"],
            {"token": "1", "name": "Esborrany"},
        )
        self.assertEqual(
            response.data["contract_termination_status"],
            {"token": "1", "name": "Esborrany"},
        )
        self.assertEqual(
            response.data["termination_type"],
            {"token": "4", "name": "Baixa per canvi de titular"},
        )
        self.assertEqual(
            response.data["procedure_type"],
            {"token": "change-domestic", "name": "Domèstic"},
        )
        self.assertIsNotNone(response.data["created_at"])

        self.assertEqual(termination.contract, self.contract)
        self.assertEqual(termination.person, self.outgoing_holder)
        self.assertEqual(termination.type, self.change_reason)
        self.assertEqual(termination.status, self.termination_draft)
        self.assertIsNotNone(termination.requested_at)

        self.assertTrue(contract_request.is_change_of_name)
        self.assertFalse(contract_request.keep_same_code)
        self.assertEqual(contract_request.person, self.incoming_holder)
        self.assertEqual(contract_request.holder, self.incoming_holder)
        self.assertEqual(contract_request.type, self.procedure_type)
        self.assertEqual(contract_request.status, self.request_draft)
        self.assertEqual(contract_request.supply_point_default, self.supply_point)
        self.assertEqual(
            list(contract_request.supply_points.all()), [self.supply_point]
        )
        self.assertEqual(contract_request.language, "ca")
        self.assertEqual(
            list(contract_request.contract_termination_requests.all()),
            [termination],
        )

    def test_inherits_only_active_consumption_tariffs(self):
        response = self._post()

        contract_request = ContractRequest.objects.get(
            token=response.data["contract_request_token"]
        )
        inherited = list(contract_request.price_rates.all())
        self.assertEqual(len(inherited), 1)
        self.assertEqual(inherited[0].price_rate, self.water)
        self.assertEqual(inherited[0].supply_point, self.supply_point)
        self.assertTrue(inherited[0].is_active)
        self.assertTrue(inherited[0].is_bop_reference)

    def test_inherited_tariffs_are_independent_copies(self):
        response = self._post()

        contract_request = ContractRequest.objects.get(
            token=response.data["contract_request_token"]
        )
        clone = contract_request.price_rates.get()
        self.assertNotEqual(clone.pk, self.active_cpr.pk)
        self.assertFalse(
            self.contract.price_rates.filter(pk=clone.pk).exists()
        )

        # Modificar la còpia no altera la tarifa del contracte anterior.
        clone.is_bop_reference = False
        clone.is_active = False
        clone.save()
        self.active_cpr.refresh_from_db()
        self.assertTrue(self.active_cpr.is_bop_reference)
        self.assertTrue(self.active_cpr.is_active)
        self.assertEqual(self.active_cpr.token, "CPR-OUTGOING")
        self.assertEqual(
            self.contract.price_rates.filter(is_active=True).count(), 2
        )

    def test_editing_inherited_rates_preserves_contract_bop(self):
        from contract.serializers.contract_request_serializer import ContractRequestSaveSerializer
        from contract.utils.contract_service import get_contract_tarifa_bop
        from pricing.models import BillingRange, Publication

        publication = Publication.objects.create(boe_number="BOP-ORIGINAL")
        billing_range = BillingRange.objects.create(publication=publication)
        rate = self.active_cpr.price_rate
        rate.billing_range_active = billing_range
        rate.save()
        self.active_cpr.is_bop_reference = True
        self.active_cpr.save()
        response = self._post()
        request_obj = ContractRequest.objects.get(token=response.data["contract_request_token"])
        serializer = ContractRequestSaveSerializer(request_obj, data={
            "price_rates_ids": [{"price_rate": {"id": rate.pk}, "supply_point": {"id": self.supply_point.pk}}],
        }, partial=True, context={"request": type("Request", (), {"user": self.user})()})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()
        inherited = request_obj.price_rates.get()
        self.assertNotEqual(inherited.pk, self.active_cpr.pk)
        self.assertTrue(inherited.is_bop_reference)
        self.assertEqual(get_contract_tarifa_bop(self.contract), "BOP-ORIGINAL")
        self.assertEqual(get_contract_tarifa_bop(request_obj), "BOP-ORIGINAL")
        replacement_publication = Publication.objects.create(boe_number="BOP-NEW")
        replacement_range = BillingRange.objects.create(publication=replacement_publication)
        inherited.price_rate = PriceRate.objects.create(
            token="NEW-BOP-RATE", billing_range_active=replacement_range,
        )
        inherited.save()
        self.assertEqual(get_contract_tarifa_bop(self.contract), "BOP-ORIGINAL")
        self.assertEqual(get_contract_tarifa_bop(request_obj), "BOP-NEW")
        self.active_cpr.refresh_from_db()
        self.assertTrue(self.active_cpr.is_bop_reference)

    def test_uses_change_of_name_registration_rates_and_order_types(self):
        response = self._post()

        contract_request = ContractRequest.objects.get(
            token=response.data["contract_request_token"]
        )
        self.assertEqual(
            list(contract_request.registration_price_rates.all()),
            [self.change_registration_rate],
        )
        self.assertEqual(
            list(contract_request.order_types.all()), [self.change_order_type]
        )

    def test_copies_transferable_variables(self):
        response = self._post()

        contract_request = ContractRequest.objects.get(
            token=response.data["contract_request_token"]
        )
        self.assertEqual(
            list(contract_request.variables.values_list("name", flat=True)),
            ["Habitatges"],
        )

    def test_creates_payment_with_masked_bank_data_for_direct_debit(self):
        response = self._post()

        contract_request = ContractRequest.objects.get(
            token=response.data["contract_request_token"]
        )
        payment = contract_request.payment
        self.assertEqual(payment.type, self.direct_debit)
        self.assertEqual(payment.IBAN.person, self.incoming_holder)
        self.assertEqual(payment.IBAN.iban, "ES9121000418450200051332")
        self.assertEqual(payment.IBAN.dni, "87654321Y")

    def test_non_direct_debit_does_not_need_bank_data(self):
        response = self._post(
            incoming={
                "payment_type_token": "CASH",
                "iban": None,
                "iban_holder_name": None,
                "iban_holder_dni": None,
                "iban_holder_swift": None,
            }
        )

        self.assertEqual(response.status_code, 201)
        self.assertFalse(PersonBank.objects.exists())
        self.assertEqual(GeneralPayment.objects.get().type, self.cash)

    def test_records_observations_and_status_log(self):
        response = self._post()

        termination = ContractTerminationRequest.objects.get(
            token=response.data["contract_termination_token"]
        )
        observation = termination.observations.get()
        self.assertEqual(observation.observation, "Venda de l'habitatge")
        self.assertEqual(observation.status_name, "Esborrany")
        self.assertEqual(observation.user, self.user)
        log = LogContractRequestStatus.objects.get(
            object__token=response.data["contract_request_token"]
        )
        self.assertEqual(log.current_status, self.request_draft)
        self.assertEqual(log.observation, "Nou titular")
        self.assertEqual(log.user, self.user)

    def test_outgoing_observation_is_optional(self):
        response = self._post(outgoing={"observation": None})

        self.assertEqual(response.status_code, 201)
        self.assertFalse(ContractTerminationRequestObservation.objects.exists())

    def test_does_not_change_the_outgoing_contract(self):
        self._post()

        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, self.active_status)
        self.assertEqual(self.contract.holder, self.outgoing_holder)
        self.assertIsNone(self.contract.termination_date)
        self.assertEqual(self.contract.token, "CT-CHANGE-1")

    # --- 400 niats --------------------------------------------------------

    def test_unknown_reason_token_is_reported_on_outgoing(self):
        response = self._post(outgoing={"reason_token": "NOPE"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data, {"outgoing": {"reason_token": ["Unknown termination reason."]}}
        )
        self._assert_nothing_created()

    def test_unknown_or_inactive_procedure_type_is_reported_on_incoming(self):
        for token in ("NOPE", "change-off"):
            with self.subTest(token=token):
                response = self._post(incoming={"procedure_type_token": token})

                self.assertEqual(response.status_code, 400)
                self.assertIn("procedure_type_token", response.data["incoming"])
        self._assert_nothing_created()

    def test_unknown_payment_type_is_reported_on_incoming(self):
        response = self._post(incoming={"payment_type_token": "NOPE"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("payment_type_token", response.data["incoming"])

    def test_invalid_iban_is_reported_on_incoming(self):
        for iban in (
            "X",
            "ES9121000418450200051333",  # dígit de control incorrecte
            "ES91 2100 0418 4502 0005 133",  # longitud incorrecta
            "ZZ9121000418450200051332",  # país desconegut
            "ES91210004184502000513A2",  # caràcter no numèric
        ):
            with self.subTest(iban=iban):
                response = self._post(incoming={"iban": iban})

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.data, {"incoming": {"iban": ["Invalid IBAN."]}}
                )
        self._assert_nothing_created()

    def test_valid_iban_with_spaces_is_accepted(self):
        response = self._post(
            incoming={"iban": "es91 2100 0418 4502 0005 1332"}
        )

        self.assertEqual(response.status_code, 201)

    def test_direct_debit_requires_bank_fields_on_incoming(self):
        response = self._post(incoming={"iban": "", "iban_holder_name": None})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            set(response.data["incoming"]), {"iban", "iban_holder_name"}
        )
        self._assert_nothing_created()

    def test_direct_debit_without_swift_deduces_bic_on_incoming(self):
        response = self._post(incoming={"iban_holder_swift": None})

        self.assertEqual(response.status_code, 201)
        self.assertEqual(PersonBank.objects.get().swift, "CAIXESBBXXX")

    def test_direct_debit_requires_swift_on_incoming_when_not_deducible(self):
        response = self._post(
            incoming={
                "iban": "DE89 3704 0044 0532 0130 00",
                "iban_holder_swift": "",
            }
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.data["incoming"]), {"iban_holder_swift"})
        self._assert_nothing_created()

    def test_missing_blocks_and_fields_return_nested_errors(self):
        response = self._post(payload={})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.data), {"outgoing", "incoming"})

        for block, field in (
            ("outgoing", "contract_token"),
            ("outgoing", "holder_dni"),
            ("incoming", "holder_dni"),
            ("incoming", "procedure_type_token"),
            ("incoming", "payment_type_token"),
        ):
            with self.subTest(block=block, field=field):
                payload = self._payload()
                payload[block].pop(field)

                response = self._post(payload=payload)

                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.data[block])
        self._assert_nothing_created()

    def test_same_holder_on_both_sides_returns_400(self):
        response = self._post(incoming={"holder_dni": "12345678-z"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("holder_dni", response.data["incoming"])
        self._assert_nothing_created()

    # --- reason_token opcional ---------------------------------------------

    def test_omitted_reason_token_uses_change_of_name_type(self):
        for value in ("omit", None, "", "   "):
            with self.subTest(reason_token=value):
                ContractTerminationRequest.objects.all().delete()
                ContractRequest.objects.filter(is_change_of_name=True).delete()
                payload = self._payload()
                if value == "omit":
                    payload["outgoing"].pop("reason_token")
                else:
                    payload["outgoing"]["reason_token"] = value

                response = self._post(payload=payload)

                self.assertEqual(response.status_code, 201)
                termination = ContractTerminationRequest.objects.get(
                    token=response.data["contract_termination_token"]
                )
                self.assertEqual(termination.type, self.change_reason)
                self.assertTrue(termination.type.is_change_of_name)
                self.assertEqual(response.data["termination_type"]["token"], "4")

    def test_explicit_reason_token_still_wins(self):
        response = self._post(outgoing={"reason_token": "1"})

        self.assertEqual(response.status_code, 201)
        termination = ContractTerminationRequest.objects.get(
            token=response.data["contract_termination_token"]
        )
        self.assertEqual(termination.type, self.client_reason)

    def test_missing_change_of_name_type_returns_500(self):
        ContractTerminationType.objects.filter(is_change_of_name=True).update(
            is_change_of_name=False
        )

        response = self._post(outgoing={"reason_token": None})

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.data, {"error": "Contract change could not be created"}
        )
        self._assert_nothing_created()

    # --- 404 --------------------------------------------------------------

    def test_unknown_incoming_holder_without_personal_data_returns_400(self):
        """An unknown incoming DNI without data returns nested 400 errors."""

        response = self._post(incoming={"holder_dni": NEW_HOLDER_DNI})

        self.assertEqual(response.status_code, 400)
        self.assertNotIn("outgoing", response.data)
        for field in ("holder_name", "holder_surname", "holder_phone", "holder_email"):
            self.assertEqual(
                response.data["incoming"][field], [NEW_HOLDER_REQUIRED]
            )
        self.assertFalse(Person.objects.filter(token=NEW_HOLDER_DNI).exists())
        self._assert_nothing_created()

    def test_existing_incoming_holder_does_not_create_person(self):
        """An existing incoming holder is reused and not modified."""

        person_count = Person.objects.count()

        response = self._post(incoming=NEW_HOLDER_FIELDS)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Person.objects.count(), person_count)
        contract_request = ContractRequest.objects.get(
            token=response.data["contract_request_token"]
        )
        self.assertEqual(contract_request.holder, self.incoming_holder)
        self.incoming_holder.refresh_from_db()
        self.assertEqual(self.incoming_holder.name, "Entrant")

    def test_incoming_holder_contact_is_linked_to_request(self):
        """The incoming holder's contact is bound to the change-of-name request."""

        response = self._post(
            incoming=dict(NEW_HOLDER_FIELDS, holder_dni=NEW_HOLDER_DNI)
        )

        self.assertEqual(response.status_code, 201)
        contact = PersonContact.objects.get(person__token=NEW_HOLDER_DNI)
        contract_request = ContractRequest.objects.get(
            token=response.data["contract_request_token"]
        )
        self.assertEqual(list(contract_request.contacts.all()), [contact])
        self.assertEqual(contract_request.person_contact_email, contact)

    def test_unknown_incoming_holder_with_personal_data_creates_person(self):
        """An unknown incoming DNI with full data creates and links the Person."""

        response = self._post(
            incoming=dict(NEW_HOLDER_FIELDS, holder_dni=NEW_HOLDER_DNI)
        )

        self.assertEqual(response.status_code, 201)
        person = Person.objects.get(token=NEW_HOLDER_DNI)
        self.assertEqual(person.name, "Nova")
        self.assertEqual(person.surname, "Titular Prova")
        self.assertEqual(person.identification_type, self.dni_type)
        self.assertEqual(person.piggy_bank.token, NEW_HOLDER_DNI)
        contact = PersonContact.objects.get(person=person)
        self.assertEqual(contact.phone, "600000000")
        self.assertEqual(contact.email, "titular.nou@example.com")
        self.assertTrue(contact.is_default)

        contract_request = ContractRequest.objects.get(
            token=response.data["contract_request_token"]
        )
        self.assertTrue(contract_request.is_change_of_name)
        self.assertEqual(contract_request.person, person)
        self.assertEqual(contract_request.holder, person)
        self.assertEqual(contract_request.payment.IBAN.person, person)
        termination = ContractTerminationRequest.objects.get(
            token=response.data["contract_termination_token"]
        )
        self.assertEqual(termination.person, self.outgoing_holder)

    def test_existing_incoming_holder_ignores_invalid_email(self):
        """An invalid email is ignored for an existing incoming holder."""

        response = self._post(incoming={"holder_email": "not-an-email"})

        self.assertEqual(response.status_code, 201)
        contract_request = ContractRequest.objects.get(
            token=response.data["contract_request_token"]
        )
        self.assertEqual(contract_request.holder, self.incoming_holder)

    def test_new_incoming_holder_invalid_email_returns_nested_400(self):
        """An invalid email for a new incoming holder returns nested 400."""

        response = self._post(
            incoming=dict(
                NEW_HOLDER_FIELDS,
                holder_dni=NEW_HOLDER_DNI,
                holder_email="not-an-email",
            )
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data["incoming"]["holder_email"],
            ["Enter a valid email address."],
        )
        self._assert_nothing_created()

    def test_unknown_incoming_identification_type_returns_nested_400(self):
        """An unknown identification type returns nested 400 under incoming."""

        response = self._post(
            incoming=dict(
                NEW_HOLDER_FIELDS,
                holder_dni=NEW_HOLDER_DNI,
                holder_identification_type_token="unknown",
            )
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data["incoming"]["holder_identification_type_token"],
            ["Unknown identification type."],
        )
        self._assert_nothing_created()

    def test_new_incoming_holder_not_created_on_contract_404_or_409(self):
        """Contract 404/409 inside the transaction leave no new Person."""

        incoming = dict(NEW_HOLDER_FIELDS, holder_dni=NEW_HOLDER_DNI)
        for outgoing, expected in (
            ({"contract_token": "CT-UNKNOWN"}, 404),
            ({"contract_token": self.terminated_contract.token}, 409),
        ):
            with self.subTest(outgoing=outgoing):
                response = self._post(outgoing=outgoing, incoming=incoming)

                self.assertEqual(response.status_code, expected)
                self.assertFalse(
                    Person.objects.filter(token=NEW_HOLDER_DNI).exists()
                )
                self._assert_nothing_created()

    def test_new_incoming_holder_rolled_back_when_creation_fails(self):
        """A downstream failure rolls back the new incoming holder."""

        with patch(
            "ov.views._create_procedure_payment",
            side_effect=RuntimeError("downstream failure"),
        ):
            with self.assertRaises(RuntimeError):
                self._post(
                    incoming=dict(NEW_HOLDER_FIELDS, holder_dni=NEW_HOLDER_DNI)
                )

        self.assertFalse(Person.objects.filter(token=NEW_HOLDER_DNI).exists())
        self.assertFalse(
            PersonContact.objects.filter(token__startswith=NEW_HOLDER_DNI).exists()
        )
        self.assertFalse(
            PersonPiggyBank.objects.filter(token=NEW_HOLDER_DNI).exists()
        )
        self._assert_nothing_created()

    def test_outgoing_contract_errors_return_uniform_404(self):
        for outgoing in (
            {"contract_token": "CT-UNKNOWN"},
            {"contract_token": self.inactive_contract.token},
            {"contract_token": self.no_holder_contract.token},
            {"holder_dni": "11111111H"},
        ):
            with self.subTest(outgoing=outgoing):
                response = self._post(outgoing=outgoing)

                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.data, {"error": "Contract not found"})
        self._assert_nothing_created()

    # --- 409 --------------------------------------------------------------

    def test_terminated_contract_returns_409(self):
        response = self._post(
            outgoing={"contract_token": self.terminated_contract.token}
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data, {"error": "Contract already terminated"})
        self._assert_nothing_created()

    def test_open_termination_returns_409(self):
        existing = ContractTerminationRequest.objects.create(
            token="CTR-OPEN",
            contract=self.contract,
            status=self.termination_pending,
            is_active=True,
        )

        response = self._post()

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.data,
            {
                "error": "Contract termination already exists",
                "contract_termination_token": existing.token,
            },
        )
        self.assertEqual(ContractTerminationRequest.objects.count(), 1)

    def test_open_contract_request_on_supply_point_returns_409(self):
        existing = ContractRequest.objects.create(
            token="CR-OPEN",
            status=self.request_draft,
            supply_point_default=self.supply_point,
            is_active=True,
        )

        response = self._post()

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.data,
            {
                "error": "Contract request already exists",
                "contract_request_token": existing.token,
            },
        )
        self.assertFalse(ContractTerminationRequest.objects.exists())

    def test_secondary_supply_point_open_request_blocks(self):
        existing = ContractRequest.objects.create(
            token="CR-SECONDARY", status=self.request_draft, is_active=True,
        )
        existing.supply_points.add(self.supply_point)
        response = self._post()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["contract_request_token"], existing.token)
        self.assertFalse(ContractTerminationRequest.objects.exists())

    def test_cancelling_request_cancels_linked_termination(self):
        from rest_framework.test import APIRequestFactory, force_authenticate
        from contract.views.contract_request_view import ContractRequestViewSet
        from contract.models import BailStatus

        response = self._post()
        request_obj = ContractRequest.objects.get(token=response.data["contract_request_token"])
        for token, value in (
            ("contract_request_cancel_token", "-1"),
            ("bail_status_pending_token", "PENDING"),
            ("bail_status_unreturned_token", "UNRETURNED"),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={"value": value})
        BailStatus.objects.get_or_create(token="UNRETURNED")
        request = APIRequestFactory().patch("/", {"status": self.request_cancelled.pk}, format="json")
        force_authenticate(request, user=_ov_user(self.user))
        with patch("contract.views.contract_request_view.ContractRequestSerializer") as read_serializer:
            read_serializer.return_value.data = {}
            result = ContractRequestViewSet.as_view(
                {"patch": "partial_update"}, permission_classes=[]
            )(request, pk=request_obj.pk)
        self.assertEqual(result.status_code, 200)
        termination = request_obj.contract_termination_requests.get()
        self.assertEqual(termination.status, self.termination_cancelled)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, self.active_status)

    def test_cancelling_request_without_linked_termination(self):
        from rest_framework.test import APIRequestFactory, force_authenticate
        from contract.views.contract_request_view import ContractRequestViewSet

        request_obj = ContractRequest.objects.create(
            token="CR-NO-TERMINATION", status=self.request_draft,
        )
        request = APIRequestFactory().patch("/", {"status": self.request_cancelled.pk}, format="json")
        force_authenticate(request, user=_ov_user(self.user))
        with patch("contract.views.contract_request_view.ContractRequestSerializer") as read_serializer:
            read_serializer.return_value.data = {}
            result = ContractRequestViewSet.as_view(
                {"patch": "partial_update"}, permission_classes=[]
            )(request, pk=request_obj.pk)
        self.assertEqual(result.status_code, 200)
        request_obj.refresh_from_db()
        self.assertEqual(request_obj.status, self.request_cancelled)
        self.assertFalse(ContractTerminationRequest.objects.exists())

    def test_linked_termination_processed_without_outgoing_supply_points(self):
        from contract.utils.contract_service import check_contract_terminations

        self.contract.supply_points.clear()
        response = self._post()
        self.assertEqual(response.status_code, 201)
        request_obj = ContractRequest.objects.get(token=response.data["contract_request_token"])
        new_contract = Contract.objects.create(token="NEW-CONTRACT")
        new_contract.supply_points.add(self.supply_point)
        for token, value in (
            ("contract_termination_pending_status", "2"),
            ("contract_termination_draft", "1"),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={"value": value})
        check_contract_terminations(new_contract, request_obj)
        self.contract.refresh_from_db()
        termination = request_obj.contract_termination_requests.get()
        self.assertEqual(termination.status, self.termination_pending)
        # El contracte de sortida no passa a baixa fins que es finalitza la baixa
        self.assertEqual(self.contract.status, self.active_status)

    def test_closed_requests_and_terminations_do_not_block(self):
        ContractRequest.objects.create(
            token="CR-CANCELLED",
            status=self.request_cancelled,
            supply_point_default=self.supply_point,
            is_active=True,
        )
        ContractTerminationRequest.objects.create(
            token="CTR-CANCELLED",
            contract=self.contract,
            status=self.termination_cancelled,
            is_active=True,
        )

        response = self._post()

        self.assertEqual(response.status_code, 201)

    def test_contract_without_supply_point_returns_409(self):
        response = self._post(
            outgoing={"contract_token": self.no_supply_point_contract.token}
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data, {"error": "Contract has no supply point"})
        self._assert_nothing_created()

    # --- concurrència i atomicitat ---------------------------------------

    def test_contract_row_is_locked_before_conflict_checks(self):
        with CaptureQueriesContext(connection) as queries:
            response = self._post()

        self.assertEqual(response.status_code, 201)
        captured = [q["sql"] for q in queries.captured_queries]
        contract_table = Contract._meta.db_table
        termination_table = ContractTerminationRequest._meta.db_table
        lock_index = next(
            i
            for i, sql in enumerate(captured)
            if "FOR UPDATE" in sql and f'FROM "{contract_table}"' in sql
        )
        conflict_index = next(
            i
            for i, sql in enumerate(captured)
            if sql.lstrip().upper().startswith("SELECT")
            and f'FROM "{termination_table}"' in sql
        )
        self.assertLess(lock_index, conflict_index)

    def test_late_failure_rolls_back_every_record(self):
        with patch(
            "ov.views.LogContractRequestStatus.objects.create",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(RuntimeError):
                self._post()

        self._assert_nothing_created()
        self.assertFalse(ContractTerminationRequestObservation.objects.exists())
        self.assertFalse(
            Variable.objects.filter(contract_request__isnull=False).exists()
        )

    def test_missing_default_status_returns_500(self):
        ContractTerminationStatus.objects.update(is_default=False)

        response = self._post()

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.data, {"error": "Contract change could not be created"}
        )
        self._assert_nothing_created()

    # --- seguretat i encaminament -----------------------------------------

    def test_requires_authentication(self):
        response = APIClient().post(
            reverse(self.URL_NAME), self._payload(), format="json"
        )

        self.assertEqual(response.status_code, 401)
        self._assert_nothing_created()

    def test_endpoint_uses_dedicated_throttle(self):
        self.assertEqual(
            ContractChangeProcedureOVView.throttle_classes,
            [ContractChangeProcedureThrottle],
        )
        self.assertEqual(
            ContractChangeProcedureThrottle.scope, "ov_procedures_contract_change"
        )
        self.assertEqual(ContractChangeProcedureThrottle.rate, "150/min")

    def test_route_does_not_shadow_other_procedures(self):
        self.assertEqual(reverse(self.URL_NAME), "/ov/procedures/contract-change/")
        self.assertIs(
            resolve(reverse(self.URL_NAME)).func.view_class,
            ContractChangeProcedureOVView,
        )
        self.assertIs(
            resolve(reverse("contract-procedure-ov")).func.view_class,
            ContractProcedureOVView,
        )


class FutureInvoiceVisibilityOVTests(TestCase):
    """Les factures amb data d'emissió futura no es veuen a l'OV fins aquell
    dia: ni al llistat ni en cap endpoint que les busqui per token o número.
    Les que no tenen data es continuen mostrant."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-future-invoices-test", password="not-used"
        )
        cls.user.groups.add(Group.objects.get_or_create(name="ov")[0])
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_type_invoice_token", "F"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-6"),
        ):
            ConfigProject.objects.update_or_create(
                token=token, defaults={"value": value}
            )
        cls.contract = Contract.objects.create(token="FUT-CONTRACT")
        cls.sent_status = InvoiceStatus.objects.create(token="3", name="Enviada")
        today = timezone.localdate()
        cls.invoices = {}
        for key, issue_date in (
            ("today", today),
            ("past", today - timedelta(days=1)),
            ("future", today + timedelta(days=1)),
            ("no_date", None),
        ):
            cls.invoices[key] = Invoice.objects.create(
                token=f"FUT-INV-{key}",
                serie_final=f"FC/FUT/{key}",
                contract=cls.contract,
                status=cls.sent_status,
                type_final="F",
                issue_date=issue_date,
                total_final=Decimal("10.00"),
                left_to_pay=Decimal("10.00"),
            )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _tokens(self, data):
        return {item["invoice_token"] for item in data}

    def test_list_hides_future_invoices(self):
        response = self.client.get(
            reverse("invoices-ov"), {"contract_token": self.contract.token}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self._tokens(response.data),
            {"FUT-INV-today", "FUT-INV-past", "FUT-INV-no_date"},
        )

    def test_unpayed_hides_future_invoices(self):
        response = self.client.get(
            reverse("unpayed-invoices-ov"),
            {"contract_token": self.contract.token, "statuses": "3"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("FUT-INV-future", self._tokens(response.data))
        self.assertIn("FUT-INV-today", self._tokens(response.data))

    def test_invoice_detail_hides_future_invoice(self):
        for key, expected in (("today", 200), ("future", 400)):
            with self.subTest(key=key):
                response = self.client.get(
                    reverse("invoice-ov"),
                    {
                        "contract_token": self.contract.token,
                        "invoice_token": self.invoices[key].token,
                    },
                )
                self.assertEqual(response.status_code, expected)

    def test_full_detail_hides_future_invoice(self):
        response = self.client.get(
            reverse(
                "invoice-detail-by-token-ov",
                kwargs={"token": self.invoices["future"].token},
            )
        )

        self.assertEqual(response.status_code, 404)

    def test_pdf_hides_future_invoice_by_token_and_number(self):
        future = self.invoices["future"]
        with patch("ov.views.generate_report_invoice_pdf") as generate:
            for invoice_token in (future.token, future.serie_final):
                with self.subTest(invoice_token=invoice_token):
                    response = self.client.get(
                        reverse("invoice-pdf-ov"),
                        {
                            "contract_token": self.contract.token,
                            "invoice_token": invoice_token,
                        },
                    )
                    self.assertEqual(response.status_code, 404)
        generate.assert_not_called()

    def test_batch_download_rejects_future_invoice(self):
        url = (
            reverse("batch-invoice-download-ov")
            + f"?contract_token={self.contract.token}"
        )
        response = self.client.post(
            url,
            {"invoice_tokens": [self.invoices["future"].token]},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("invoice_tokens", response.data)

    def test_quick_pay_does_not_find_future_invoice(self):
        response = self.client.post(
            reverse("quick-pay-ov"),
            {
                "contract_number": self.contract.token,
                "invoice_number": self.invoices["future"].serie_final,
                "amount": "10.00",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 404)

    def test_invoice_paid_does_not_find_future_invoice(self):
        response = self.client.post(
            reverse("invoice-paid-ov"),
            {
                "contract_token": self.contract.token,
                "invoice_token": self.invoices["future"].token,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.invoices["future"].refresh_from_db()
        self.assertEqual(self.invoices["future"].status, self.sent_status)

    def test_last_invoice_date_ignores_future_invoices(self):
        from ov.serializers import ContractSerializer

        Invoice.objects.filter(pk=self.invoices["future"].pk).update(
            created_at=timezone.now() + timedelta(minutes=5)
        )
        expected = (
            Invoice.objects.filter(contract=self.contract)
            .exclude(pk=self.invoices["future"].pk)
            .order_by("-created_at")
            .values_list("created_at", flat=True)
            .first()
        )

        last_invoice_date = ContractSerializer().get_last_invoice_date(self.contract)

        self.assertIsNotNone(last_invoice_date)
        self.assertEqual(last_invoice_date, expected)


class PersonInvoicesOVTests(TestCase):
    """`GET /ov/person-invoices/?dni=` — factures on la persona ha estat
    titular o pagadora segons les dades congelades a la factura, agrupades per
    contracte."""

    URL_NAME = "person-invoices-ov"
    DNI = "11111111H"
    OTHER_DNI = "22222222J"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-person-invoices-test", password="not-used"
        )
        # Compte de servei de l'OV: l'endpoint només l'admet a ell.
        cls.user.groups.add(Group.objects.get_or_create(name="ov")[0])
        cls.internal_user = User.objects.create_user(
            username="ov-person-invoices-internal", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-1"),
        ):
            if not ConfigProject.objects.filter(token=token).exists():
                ConfigProject.objects.create(token=token, value=value)
        cls.contract_status = ContractStatus.objects.create(token="1", name="Alta")
        cls.dropped_status = ContractStatus.objects.create(token="-1", name="Baixa")
        cls.invoice_status = InvoiceStatus.objects.create(token="3", name="Enviada")
        cls.preinvoice_status = InvoiceStatus.objects.create(
            token="1", name="Prefactura"
        )

        street_type = StreetType.objects.create(abbreviation="C", name="Carrer")
        city = City.objects.create(token="CITY-PINV", name="Ciutat")
        street = Street.objects.create(name="Major", type=street_type, city=city)
        number = StreetNumber.objects.create(street=street, number=10)
        country = Country.objects.create(name="Espanya", iso_code="ES")
        address = Address.objects.create(
            token="ADDRESS-PINV",
            street=street,
            street_number=number,
            city=city,
            country=country,
        )
        supply_point = SupplyPoint.objects.create(token="SP-PINV", address=address)

        cls.contract = Contract.objects.create(
            token="CTR-PINV-1",
            status=cls.contract_status,
            supply_point_default=supply_point,
        )
        # Contracte de baixa: les factures hi continuen sortint.
        cls.dropped_contract = Contract.objects.create(
            token="CTR-PINV-2", status=cls.dropped_status
        )

        def invoice(token, contract, issue_date, customer, payer=None, **extra):
            return Invoice.objects.create(
                token=token,
                serie_final=f"F-{token}",
                contract=contract,
                status=extra.pop("status", cls.invoice_status),
                issue_date=issue_date,
                customer_token_final=customer,
                payer_token_final=payer,
                total_final=Decimal("100.00"),
                left_to_pay=Decimal("40.00"),
                **extra,
            )

        # Titular, sense pagador: és titular i pagadora.
        cls.holder_no_payer = invoice(
            "PINV-1", cls.contract, date(2026, 1, 15), cls.DNI
        )
        # Titular amb un altre pagador.
        cls.holder_only = invoice(
            "PINV-2", cls.contract, date(2026, 2, 15), cls.DNI, cls.OTHER_DNI
        )
        # Pagadora d'un altre titular.
        cls.payer_only = invoice(
            "PINV-3", cls.dropped_contract, date(2026, 3, 15), cls.OTHER_DNI, cls.DNI
        )
        # Titular i pagadora explícita alhora.
        cls.both = invoice(
            "PINV-4", cls.contract, date(2026, 4, 15), cls.DNI, cls.DNI
        )
        # Canvi de titular: el contracte és el mateix, però aquesta factura és
        # d'un altre titular i no ha de sortir.
        cls.other_holder = invoice(
            "PINV-5", cls.contract, date(2026, 5, 15), cls.OTHER_DNI
        )
        # Prefactura de la persona: s'exclou.
        cls.preinvoice = invoice(
            "PINV-6",
            cls.contract,
            date(2026, 6, 15),
            cls.DNI,
            status=cls.preinvoice_status,
        )
        # Factura sense contracte (escomesa, reclamació...).
        cls.no_contract = invoice("PINV-7", None, date(2026, 2, 1), cls.DNI)

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _get(self, **params):
        return self.client.get(reverse(self.URL_NAME), params)

    @staticmethod
    def _invoices(response):
        return {
            item["invoice_token"]: item
            for group in response.data["results"]
            for item in group["invoices"]
        }

    @staticmethod
    def _group(response, contract_number):
        for group in response.data["results"]:
            if group["contract_number"] == contract_number:
                return group
        return None

    # --- quines factures ---------------------------------------------------

    def test_returns_invoices_as_holder_and_payer(self):
        response = self._get(dni=self.DNI)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(self._invoices(response)),
            {"PINV-1", "PINV-2", "PINV-3", "PINV-4", "PINV-7"},
        )

    def test_holder_flags(self):
        invoices = self._invoices(self._get(dni=self.DNI))

        self.assertTrue(invoices["PINV-2"]["is_holder"])
        self.assertFalse(invoices["PINV-2"]["is_payer"])

    def test_payer_flags(self):
        invoices = self._invoices(self._get(dni=self.DNI))

        self.assertFalse(invoices["PINV-3"]["is_holder"])
        self.assertTrue(invoices["PINV-3"]["is_payer"])

    def test_holder_and_payer_appears_once_with_both_flags(self):
        response = self._get(dni=self.DNI)
        tokens = [
            item["invoice_token"]
            for group in response.data["results"]
            for item in group["invoices"]
        ]

        self.assertEqual(tokens.count("PINV-4"), 1)
        item = self._invoices(response)["PINV-4"]
        self.assertTrue(item["is_holder"])
        self.assertTrue(item["is_payer"])

    def test_empty_payer_means_holder_is_payer(self):
        item = self._invoices(self._get(dni=self.DNI))["PINV-1"]

        self.assertTrue(item["is_holder"])
        self.assertTrue(item["is_payer"])

    def test_holder_change_uses_invoice_data_not_current_contract(self):
        mine = self._invoices(self._get(dni=self.DNI))
        others = self._invoices(self._get(dni=self.OTHER_DNI))

        self.assertNotIn("PINV-5", mine)
        self.assertIn("PINV-5", others)
        self.assertNotIn("PINV-1", others)

    def test_preinvoices_are_excluded(self):
        self.assertNotIn("PINV-6", self._invoices(self._get(dni=self.DNI)))

    def test_future_dated_invoices_are_hidden(self):
        future = Invoice.objects.create(
            token="PINV-FUTURE",
            serie_final="F-PINV-FUTURE",
            contract=self.contract,
            status=self.invoice_status,
            issue_date=timezone.localdate() + timedelta(days=1),
            customer_token_final=self.DNI,
        )
        today = Invoice.objects.create(
            token="PINV-TODAY",
            serie_final="F-PINV-TODAY",
            contract=self.contract,
            status=self.invoice_status,
            issue_date=timezone.localdate(),
            customer_token_final=self.DNI,
        )

        invoices = self._invoices(self._get(dni=self.DNI))

        self.assertNotIn(future.token, invoices)
        self.assertIn(today.token, invoices)

    def test_invoices_without_contract_are_grouped(self):
        group = self._group(self._get(dni=self.DNI), None)

        self.assertIsNotNone(group)
        self.assertIsNone(group["contract_status"])
        self.assertIsNone(group["supply_address"])
        self.assertEqual(
            [item["invoice_token"] for item in group["invoices"]], ["PINV-7"]
        )

    def test_dni_with_different_format_is_normalized(self):
        response = self._get(dni=" 11.111.111-h ")

        self.assertEqual(response.status_code, 200)
        self.assertIn("PINV-1", self._invoices(response))

    def test_unknown_dni_returns_empty_results(self):
        response = self._get(dni="87654321X")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"results": []})

    # --- forma de la resposta ----------------------------------------------

    def test_group_contains_contract_data(self):
        response = self._get(dni=self.DNI)
        group = self._group(response, "CTR-PINV-1")
        dropped = self._group(response, "CTR-PINV-2")

        self.assertEqual(group["contract_status"], {"token": "1", "name": "Alta"})
        self.assertEqual(group["supply_address"], "C. Major, 10, Ciutat")
        self.assertEqual(dropped["contract_status"], {"token": "-1", "name": "Baixa"})
        self.assertIsNone(dropped["supply_address"])

    def test_invoices_sorted_newest_first_within_group(self):
        group = self._group(self._get(dni=self.DNI), "CTR-PINV-1")

        self.assertEqual(
            [item["invoice_token"] for item in group["invoices"]],
            ["PINV-4", "PINV-2", "PINV-1"],
        )

    def test_amount_is_total_and_pending_is_separate(self):
        item = self._invoices(self._get(dni=self.DNI))["PINV-1"]

        self.assertEqual(item["invoice_amount"], 100.0)
        self.assertEqual(item["pending_amount"], 40.0)
        self.assertEqual(item["invoice_number"], "F-PINV-1")
        self.assertEqual(item["invoice_date"], "2026-01-15")
        self.assertEqual(item["invoice_status"], "Enviada")
        self.assertEqual(item["status"], {"token": "3", "name": "Enviada"})
        self.assertTrue(item["pdf_available"])

    def test_pdf_available_reads_config_once_per_request(self):
        ConfigProject.objects.create(token="ov_pdf_from", value="2026-02-01")

        with CaptureQueriesContext(connection) as queries:
            response = self._get(dni=self.DNI)

        invoices = self._invoices(response)
        self.assertFalse(invoices["PINV-1"]["pdf_available"])
        self.assertTrue(invoices["PINV-2"]["pdf_available"])
        config_queries = [
            q for q in queries.captured_queries if "ov_pdf_from" in q["sql"]
        ]
        self.assertEqual(len(config_queries), 1)
        # Factures + configuració (data dels PDF i token de rebut retornat),
        # sense consultes per factura (N+1). Es descompten les dels
        # middlewares (grups de l'usuari i auditoria).
        data_queries = [
            q["sql"]
            for q in queries.captured_queries
            if q["sql"].startswith('SELECT "') and "auth_" not in q["sql"]
        ]
        self.assertEqual(len(data_queries), 3, data_queries)

    # --- filtre de dates ---------------------------------------------------

    def test_date_from_only(self):
        invoices = self._invoices(self._get(dni=self.DNI, date_from="2026-03-01"))

        self.assertEqual(set(invoices), {"PINV-3", "PINV-4"})

    def test_date_to_only(self):
        invoices = self._invoices(self._get(dni=self.DNI, date_to="2026-02-01"))

        self.assertEqual(set(invoices), {"PINV-1", "PINV-7"})

    def test_date_range_bounds_are_inclusive(self):
        response = self._get(dni=self.DNI, date_from="2026-02-15", date_to="2026-03-15")

        self.assertEqual(set(self._invoices(response)), {"PINV-2", "PINV-3"})

    def test_contracts_without_invoices_in_range_are_omitted(self):
        response = self._get(dni=self.DNI, date_from="2026-03-01", date_to="2026-03-31")

        self.assertEqual(
            [group["contract_number"] for group in response.data["results"]],
            ["CTR-PINV-2"],
        )

    def test_invalid_date_format_returns_400(self):
        for value in ("15/01/2026", "2026-1-5", "2026-02-30", "abc"):
            with self.subTest(value=value):
                self.assertEqual(
                    self._get(dni=self.DNI, date_from=value).status_code, 400
                )
                self.assertEqual(
                    self._get(dni=self.DNI, date_to=value).status_code, 400
                )

    def test_inverted_range_returns_400(self):
        response = self._get(dni=self.DNI, date_from="2026-03-01", date_to="2026-02-01")

        self.assertEqual(response.status_code, 400)

    # --- seguretat i encaminament ------------------------------------------

    def test_missing_dni_returns_400(self):
        self.assertEqual(self._get().status_code, 400)
        self.assertEqual(self._get(dni=" - ").status_code, 400)

    def test_requires_authentication(self):
        response = APIClient().get(reverse(self.URL_NAME), {"dni": self.DNI})

        self.assertEqual(response.status_code, 401)

    def test_internal_user_outside_ov_group_is_forbidden(self):
        client = APIClient()
        client.force_authenticate(self.internal_user)

        response = client.get(reverse(self.URL_NAME), {"dni": self.DNI})

        self.assertEqual(response.status_code, 403)

    def test_endpoint_uses_dedicated_throttle(self):
        self.assertEqual(
            PersonInvoicesOVView.throttle_classes, [PersonInvoicesThrottle]
        )
        self.assertEqual(PersonInvoicesThrottle.scope, "ov_person_invoices_dni")
        self.assertEqual(PersonInvoicesThrottle.rate, "150/min")

    def test_route(self):
        self.assertEqual(reverse(self.URL_NAME), "/ov/person-invoices/")
        self.assertIs(
            resolve(reverse(self.URL_NAME)).func.view_class, PersonInvoicesOVView
        )


class PersonContractsOVTests(TestCase):
    """`GET /ov/person-contracts/?dni=` — contractes actuals i antics d'una
    persona amb el seu paper (titular/pagadora) i si hi està vinculada avui."""

    URL_NAME = "person-contracts-ov"
    DNI = "11111111H"
    OTHER_DNI = "22222222J"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-person-contracts-test", password="not-used"
        )
        cls.user.groups.add(Group.objects.get_or_create(name="ov")[0])
        cls.internal_user = User.objects.create_user(
            username="ov-person-contracts-internal", password="not-used"
        )
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            # Un contracte de baixa amb compte busca fiances per retornar.
            ("bail_status_unreturned_token", "UNRETURNED"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-1"),
        ):
            if not ConfigProject.objects.filter(token=token).exists():
                ConfigProject.objects.create(token=token, value=value)
        ConfigProject.objects.update_or_create(
            token="contract_active_token", defaults={"value": "1"}
        )
        cls.active_status = ContractStatus.objects.create(token="1", name="Alta")
        cls.dropped_status = ContractStatus.objects.create(token="-1", name="Baixa")
        invoice_status = InvoiceStatus.objects.create(token="3", name="Enviada")
        preinvoice_status = InvoiceStatus.objects.create(token="1", name="Prefactura")

        cls.person = Person.objects.create(token=cls.DNI, name="Persona")
        cls.other = Person.objects.create(token=cls.OTHER_DNI, name="Altra")
        payment_type = PaymentType.objects.create(token="DIRECT_DEBIT")
        person_account = GeneralPayment.objects.create(
            type=payment_type,
            IBAN=PersonBank.objects.create(
                person=cls.person, dni=cls.DNI, iban="ES1111111111111111111111"
            ),
        )
        other_account = GeneralPayment.objects.create(
            type=payment_type,
            IBAN=PersonBank.objects.create(
                person=cls.other, dni=cls.OTHER_DNI, iban="ES2222222222222222222222"
            ),
        )

        street_type = StreetType.objects.create(abbreviation="C", name="Carrer")
        city = City.objects.create(token="CITY-PCON", name="Ciutat")
        street = Street.objects.create(name="Major", type=street_type, city=city)
        number = StreetNumber.objects.create(street=street, number=10)
        country = Country.objects.create(name="Espanya", iso_code="ES")
        address = Address.objects.create(
            token="ADDRESS-PCON",
            street=street,
            street_number=number,
            city=city,
            country=country,
        )
        cls.supply_point = SupplyPoint.objects.create(
            token="SP-PCON", address=address
        )

        def contract(token, status, holder, payment=None, **extra):
            return Contract.objects.create(
                token=token, status=status, holder=holder, payment=payment, **extra
            )

        def invoice(token, contract, customer, payer=None, **extra):
            return Invoice.objects.create(
                token=token,
                contract=contract,
                status=extra.pop("status", invoice_status),
                issue_date=extra.pop("issue_date", date(2025, 1, 15)),
                customer_token_final=customer,
                payer_token_final=payer,
                total_final=Decimal("10.00"),
                left_to_pay=Decimal("0.00"),
                **extra,
            )

        # Titular avui, sense compte i sense factures: titular i pagadora.
        cls.holder_now = contract(
            "PCON-01",
            cls.active_status,
            cls.person,
            supply_point_default=cls.supply_point,
        )
        # Titular avui amb el compte d'una altra persona: només titular.
        contract("PCON-02", cls.active_status, cls.person, other_account)
        # Titular del compte d'un contracte d'una altra persona: pagadora.
        contract("PCON-03", cls.active_status, cls.other, person_account)
        # Compte lligat a la fitxa de la persona però amb el DNI d'una altra:
        # el compte és de l'altra persona i aquí no hi surt.
        foreign_dni_account = GeneralPayment.objects.create(
            type=payment_type,
            IBAN=PersonBank.objects.create(
                person=cls.person, dni=cls.OTHER_DNI, iban="ES3333333333333333333333"
            ),
        )
        contract("PCON-93", cls.active_status, cls.other, foreign_dni_account)
        # Titular avui amb un compte sense DNI: com en facturar, és pagadora.
        no_dni_account = GeneralPayment.objects.create(
            type=payment_type,
            IBAN=PersonBank.objects.create(
                person=cls.other, dni="", iban="ES4444444444444444444444"
            ),
        )
        contract("PCON-08", cls.active_status, cls.person, no_dni_account)
        # Titular avui d'un contracte de baixa: no hi està vinculada avui.
        contract("PCON-04", cls.dropped_status, cls.person, person_account)
        # Titular antiga per factures (canvi de titular): titular i pagadora.
        old_holder = contract("PCON-05", cls.active_status, cls.other)
        invoice("PCON-INV-05", old_holder, cls.DNI)
        # Pagadora antiga per factures d'un contracte de baixa.
        old_payer = contract("PCON-06", cls.dropped_status, cls.other)
        invoice("PCON-INV-06", old_payer, cls.OTHER_DNI, cls.DNI)
        # Factura amb pagador buit: la titular és la pagadora.
        empty_payer = contract("PCON-07", cls.dropped_status, cls.other)
        invoice("PCON-INV-07", empty_payer, cls.DNI, "")
        # No hi han de sortir: d'una altra persona, prefactura i factura futura.
        unrelated = contract("PCON-90", cls.active_status, cls.other)
        invoice("PCON-INV-90", unrelated, cls.OTHER_DNI)
        preinvoice = contract("PCON-91", cls.active_status, cls.other)
        invoice("PCON-INV-91", preinvoice, cls.DNI, status=preinvoice_status)
        future = contract("PCON-92", cls.active_status, cls.other)
        invoice(
            "PCON-INV-92",
            future,
            cls.DNI,
            issue_date=timezone.localdate() + timedelta(days=5),
        )

    EXPECTED = {
        "PCON-01": (["holder", "payer"], True),
        "PCON-02": (["holder"], True),
        "PCON-03": (["payer"], True),
        "PCON-04": (["holder", "payer"], False),
        "PCON-05": (["holder", "payer"], False),
        "PCON-06": (["payer"], False),
        "PCON-07": (["holder", "payer"], False),
        "PCON-08": (["holder", "payer"], True),
    }

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _get(self, **params):
        return self.client.get(reverse(self.URL_NAME), params)

    @staticmethod
    def _by_token(response):
        return {item["contract_token"]: item for item in response.data["results"]}

    def test_returns_current_and_past_contracts_with_roles(self):
        response = self._get(dni=self.DNI)

        self.assertEqual(response.status_code, 200)
        items = self._by_token(response)
        self.assertEqual(set(items), set(self.EXPECTED))
        for token, (roles, related_now) in self.EXPECTED.items():
            with self.subTest(token=token):
                self.assertEqual(items[token]["roles"], roles)
                self.assertIs(items[token]["related_now"], related_now)

    def test_contracts_related_now_come_first(self):
        response = self._get(dni=self.DNI)

        tokens = [item["contract_token"] for item in response.data["results"]]
        self.assertEqual(
            tokens,
            [
                "PCON-01",
                "PCON-02",
                "PCON-03",
                "PCON-08",
                "PCON-04",
                "PCON-05",
                "PCON-06",
                "PCON-07",
            ],
        )

    def test_item_contains_contract_data(self):
        item = self._by_token(self._get(dni=self.DNI))["PCON-01"]

        self.assertEqual(item["contract_status"], {"token": "1", "name": "Alta"})
        self.assertEqual(item["supply_point"], "SP-PCON")
        self.assertIsNotNone(item["address"])
        self.assertIn("Major", item["address"])
        self.assertNotIn("start_date", item)

    def test_contract_without_supply_point_has_null_fields(self):
        item = self._by_token(self._get(dni=self.DNI))["PCON-02"]

        self.assertIsNone(item["supply_point"])
        self.assertIsNone(item["address"])

    def test_filter_role_holder(self):
        response = self._get(dni=self.DNI, role="holder")

        self.assertEqual(
            set(self._by_token(response)),
            {"PCON-01", "PCON-02", "PCON-04", "PCON-05", "PCON-07", "PCON-08"},
        )

    def test_filter_role_payer(self):
        response = self._get(dni=self.DNI, role="payer")

        self.assertEqual(
            set(self._by_token(response)),
            {
                "PCON-01",
                "PCON-03",
                "PCON-04",
                "PCON-05",
                "PCON-06",
                "PCON-07",
                "PCON-08",
            },
        )

    def test_filter_related_now(self):
        current = self._get(dni=self.DNI, related_now="true")
        past = self._get(dni=self.DNI, related_now="false")

        self.assertEqual(
            set(self._by_token(current)), {"PCON-01", "PCON-02", "PCON-03", "PCON-08"}
        )
        self.assertEqual(
            set(self._by_token(past)), {"PCON-04", "PCON-05", "PCON-06", "PCON-07"}
        )

    def test_without_active_status_config_nothing_is_related_now(self):
        ConfigProject.objects.filter(token="contract_active_token").delete()

        response = self._get(dni=self.DNI)

        self.assertEqual(len(response.data["results"]), len(self.EXPECTED))
        self.assertFalse(
            any(item["related_now"] for item in response.data["results"])
        )

    def test_invalid_filters_return_400(self):
        self.assertEqual(self._get(dni=self.DNI, role="owner").status_code, 400)
        self.assertEqual(self._get(dni=self.DNI, related_now="yes").status_code, 400)

    def test_pagination(self):
        response = self._get(dni=self.DNI, limit=3, page=3)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 8)
        self.assertEqual(response.data["total_pages"], 3)
        self.assertEqual(response.data["limit"], 3)
        self.assertEqual(
            [item["contract_token"] for item in response.data["results"]],
            ["PCON-06", "PCON-07"],
        )

    def test_invalid_page_returns_400(self):
        self.assertEqual(self._get(dni=self.DNI, page=99).status_code, 400)

    def test_dni_with_different_format_is_normalized(self):
        response = self._get(dni=" 11.111.111-h ")

        self.assertEqual(set(self._by_token(response)), set(self.EXPECTED))

    def test_unknown_dni_returns_empty_results(self):
        response = self._get(dni="87654321X")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 0)
        self.assertEqual(response.data["results"], [])

    def test_missing_dni_returns_400(self):
        self.assertEqual(self._get().status_code, 400)
        self.assertEqual(self._get(dni=" - ").status_code, 400)

    def test_query_count_does_not_grow_with_contracts(self):
        with CaptureQueriesContext(connection) as before:
            self._get(dni=self.DNI)
        for index in range(5):
            Contract.objects.create(
                token=f"PCON-EXTRA-{index}",
                status=self.active_status,
                holder=self.person,
                supply_point_default=self.supply_point,
            )
        cache.clear()
        with CaptureQueriesContext(connection) as after:
            response = self._get(dni=self.DNI)

        self.assertEqual(response.data["count"], len(self.EXPECTED) + 5)
        self.assertEqual(len(after), len(before))

    def test_requires_authentication(self):
        response = APIClient().get(reverse(self.URL_NAME), {"dni": self.DNI})

        self.assertEqual(response.status_code, 401)

    def test_internal_user_outside_ov_group_is_forbidden(self):
        client = APIClient()
        client.force_authenticate(self.internal_user)

        response = client.get(reverse(self.URL_NAME), {"dni": self.DNI})

        self.assertEqual(response.status_code, 403)

    def test_endpoint_uses_dedicated_throttle(self):
        self.assertEqual(
            PersonContractsOVView.throttle_classes, [PersonContractsThrottle]
        )
        self.assertEqual(PersonContractsThrottle.scope, "ov_person_contracts_dni")
        self.assertEqual(PersonContractsThrottle.rate, "150/min")

    def test_route(self):
        self.assertEqual(reverse(self.URL_NAME), "/ov/person-contracts/")
        self.assertIs(
            resolve(reverse(self.URL_NAME)).func.view_class, PersonContractsOVView
        )


class MaskDniTests(TestCase):
    def test_nif_of_nine_chars_shows_four_central_digits(self):
        from ov.serializers import mask_dni

        self.assertEqual(mask_dni("12345678Z"), "***4567**")

    def test_keeps_original_length(self):
        from ov.serializers import mask_dni

        self.assertEqual(mask_dni("X1234567L"), "***3456**")
        self.assertEqual(len(mask_dni("B1234567890")), 11)
        self.assertEqual(mask_dni("B1234567890"), "***3456****")

    def test_shorter_than_nine_is_fully_masked(self):
        from ov.serializers import mask_dni

        self.assertEqual(mask_dni("1234567"), "*******")

    def test_empty_values(self):
        from ov.serializers import mask_dni

        self.assertEqual(mask_dni(None), "")
        self.assertEqual(mask_dni(""), "")


class MaskIbanTests(TestCase):
    def test_shows_six_asterisks_and_last_four(self):
        from ov.serializers import mask_iban

        self.assertEqual(mask_iban("ES9121000418450200051332"), "******1332")

    def test_does_not_depend_on_length(self):
        from ov.serializers import mask_iban

        self.assertEqual(mask_iban("ES12345678901234567890"), "******7890")
        self.assertEqual(mask_iban("AD1200012030200359100100"), "******0100")
        self.assertEqual(mask_iban("MT84MALT011000012345MTLCAST001S"), "******001S")

    def test_cleans_spaces_and_uppercases(self):
        from ov.serializers import mask_iban

        self.assertEqual(mask_iban("es91 2100 0418 4502 0005 1xyz"), "******1XYZ")

    def test_shorter_than_four_is_fixed_asterisks_only(self):
        from ov.serializers import mask_iban

        self.assertEqual(mask_iban("123"), "******")
        self.assertEqual(mask_iban("1234"), "******1234")

    def test_empty_values_are_returned_as_they_are(self):
        from ov.serializers import mask_iban

        self.assertIsNone(mask_iban(None))
        self.assertEqual(mask_iban(""), "")


class InvoiceDirectDebitAccountTests(TestCase):
    """`direct_debit_account` al detall de factura: compte de cobrament
    d'aquella factura, amb el titular resolt pel pagador o pel IBAN."""

    DEBIT = "DEBIT-TEST"
    IBAN_A = "ES9121000418450200051332"
    IBAN_B = "ES7921000813610123456789"
    IBAN_C = "ES6621000418401234567891"
    HOLDER_NIF = "11111111H"
    OTHER_NIF = "22222222J"
    THIRD_NIF = "33333333P"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="ov-dda-test", password="x")
        for token, value in (
            ("direct_debit_token", cls.DEBIT),
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-1"),
        ):
            ConfigProject.objects.update_or_create(
                token=token, defaults={"value": value}
            )
        cls.status = InvoiceStatus.objects.create(token="3", name="Enviada")
        cls.holder = Person.objects.create(
            token=cls.HOLDER_NIF, name="Titular", surname="Prova"
        )
        cls.other = Person.objects.create(
            token=cls.OTHER_NIF, name="Altre", surname="Prova"
        )
        cls.third = Person.objects.create(
            token=cls.THIRD_NIF, name="Tercer", surname="Prova"
        )
        cls.bank_a = PersonBank.objects.create(person=cls.holder, iban=cls.IBAN_A)
        cls.payment_type = PaymentType.objects.create(token=cls.DEBIT, name="SEPA")
        cls.contract_payment = GeneralPayment.objects.create(
            type=cls.payment_type, IBAN=cls.bank_a
        )
        cls.contract = Contract.objects.create(
            token="DDA-1", holder=cls.holder, payment=cls.contract_payment
        )
        cls.seq = 0

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _invoice(self, **extra):
        type(self).seq += 1
        values = dict(
            token=f"DDA-INV-{self.seq}",
            contract=self.contract,
            status=self.status,
            issue_date=date(2026, 1, 15),
            payment_type_token_final=self.DEBIT,
            customer_token_final=self.HOLDER_NIF,
            payment_bank_final=self.IBAN_A,
        )
        values.update(extra)
        return Invoice.objects.create(**values)

    def _account(self, invoice):
        response = self.client.get(
            reverse("invoice-detail-by-token-ov", kwargs={"token": invoice.token})
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("direct_debit_account", response.data)
        return response.data["direct_debit_account"]

    def test_account_never_returns_the_full_iban(self):
        invoice = self._invoice()
        self.assertNotIn(self.IBAN_A, str(self._account(invoice)))

    def test_not_direct_debit_is_null(self):
        invoice = self._invoice(payment_type_token_final="CASH")
        self.assertIsNone(self._account(invoice))

    def test_without_iban_is_null(self):
        invoice = self._invoice(payment_bank_final=None)
        self.assertIsNone(self._account(invoice))

    def test_payer_fields_take_precedence(self):
        invoice = self._invoice(
            payer_final="Pagador Prova", payer_token_final=self.HOLDER_NIF
        )
        self.assertEqual(
            self._account(invoice),
            {
                "iban": "******1332",
                "nombre": "Pagador Prova",
                "dni": self.HOLDER_NIF,
            },
        )

    def test_payer_third_party_masks_dni(self):
        invoice = self._invoice(
            payer_final="Pagador Tercer", payer_token_final=self.THIRD_NIF
        )
        account = self._account(invoice)
        self.assertEqual(account["nombre"], "Pagador Tercer")
        self.assertEqual(account["dni"], "***3333**")

    def test_migrated_invoice_uses_contract_account_when_iban_matches(self):
        invoice = self._invoice()
        with CaptureQueriesContext(connection) as queries:
            account = self._account(invoice)
        self.assertEqual(account["nombre"], "Titular Prova")
        self.assertEqual(account["dni"], self.HOLDER_NIF)
        self.assertFalse(
            [q for q in queries if "coredata_personbank" in q["sql"] and "UPPER" in q["sql"]]
        )

    def test_migrated_invoice_with_iban_different_from_current_account(self):
        PersonBank.objects.create(person=self.holder, iban=self.IBAN_B)
        invoice = self._invoice(payment_bank_final=self.IBAN_B)
        account = self._account(invoice)
        self.assertEqual(account["iban"], "******6789")
        self.assertEqual(account["nombre"], "Titular Prova")
        self.assertEqual(account["dni"], self.HOLDER_NIF)

    def test_iban_is_matched_ignoring_spaces_and_case(self):
        PersonBank.objects.create(person=self.holder, iban="es79 2100 0813 6101 2345 6789")
        invoice = self._invoice(payment_bank_final=self.IBAN_B.lower())
        self.assertEqual(self._account(invoice)["dni"], self.HOLDER_NIF)

    def test_shared_iban_resolved_by_contract_holder(self):
        PersonBank.objects.create(person=self.other, iban=self.IBAN_B)
        PersonBank.objects.create(person=self.holder, iban=self.IBAN_B)
        invoice = self._invoice(payment_bank_final=self.IBAN_B)
        account = self._account(invoice)
        self.assertEqual(account["nombre"], "Titular Prova")
        self.assertEqual(account["dni"], self.HOLDER_NIF)

    def test_shared_iban_resolved_by_invoice_customer(self):
        other_contract = Contract.objects.create(token="DDA-2", holder=self.third)
        PersonBank.objects.create(person=self.holder, iban=self.IBAN_C)
        PersonBank.objects.create(person=self.other, iban=self.IBAN_C)
        invoice = self._invoice(
            contract=other_contract,
            payment_bank_final=self.IBAN_C,
            customer_token_final=self.OTHER_NIF,
        )
        account = self._account(invoice)
        self.assertEqual(account["nombre"], "Altre Prova")
        self.assertEqual(account["dni"], self.OTHER_NIF)

    def test_single_candidate_third_party_masks_dni(self):
        PersonBank.objects.create(person=self.third, iban=self.IBAN_C)
        invoice = self._invoice(payment_bank_final=self.IBAN_C)
        account = self._account(invoice)
        self.assertEqual(account["nombre"], "Tercer Prova")
        self.assertEqual(account["dni"], "***3333**")

    def test_ambiguous_iban_leaves_holder_null(self):
        PersonBank.objects.create(person=self.other, iban=self.IBAN_C)
        PersonBank.objects.create(person=self.third, iban=self.IBAN_C)
        invoice = self._invoice(payment_bank_final=self.IBAN_C)
        self.assertEqual(
            self._account(invoice),
            {"iban": "******7891", "nombre": None, "dni": None},
        )

    def test_unknown_iban_leaves_holder_null(self):
        invoice = self._invoice(payment_bank_final=self.IBAN_C)
        account = self._account(invoice)
        self.assertEqual(account["iban"], "******7891")
        self.assertIsNone(account["nombre"])
        self.assertIsNone(account["dni"])


class DirectDebitTpvOVTests(TestCase):
    """Tiquet 2890: pagament per TPV de factures domiciliades pendents o retornades.

    - `cancel-direct-debit` passa també les factures obertes domiciliades del contracte a
      la forma de pagament nova (excepte abonaments i rebuts en remeses pendents d'enviar).
    - `/ov/invoice/paid/` i `quick-pay` no deixen pagar una factura amb un rebut en una
      remesa pendent d'enviar (409); `/paid/` d'una factura ja pagada respon 200 amb
      `already_paid`.
    """

    PAYMENT_STATUSES = (
        ("payment_status_paid_token", "0", "Pagat"),
        ("payment_status_pending_token", "1", "Pendent"),
        ("payment_status_expired_token", "2", "Vençut"),
        ("payment_status_commitment_token", "3", "Compromís"),
        ("payment_status_endowment_token", "4", "Dotació"),
        ("payment_status_irrecoverable_token", "5", "Irrecuperable"),
        ("payment_status_sent_token", "6", "Enviat"),
        ("payment_status_returned_token", "7", "Retornat"),
        ("payment_status_cancelled_token", "8", "Anul·lat"),
        ("payment_status_piggy_token", "9", "Guardiola"),
        ("payment_status_payoff_token", "10", "Liquidat"),
    )

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="ov-dd-tpv-test", password="not-used")
        cls.user.groups.add(Group.objects.get_or_create(name="ov")[0])

        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("bail_status_returned_token", "-1"),
            ("invoice_type_invoice_token", "F"),
            ("invoice_status_confirmed_token", "2"),
            ("invoice_status_sent_token", "3"),
            ("invoice_status_expired_token", "-1"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_pending_token", "1"),
            ("invoice_status_cancelled_token", "-6"),
            ("invoice_status_dropped_token", "-7"),
            ("invoice_status_payoff_token", "-2"),
            ("invoice_status_irrecoverable_token", "-5"),
            ("invoice_status_part_irrecoverable_token", "-4"),
            # Senyals dels pagaments (marcar-ne un de pagat)
            ("direct_debit_token", "DIRECT_DEBIT"),
            ("commitment_deposit_status_cancelled_token", "-1"),
            ("payment_commitment_status_cancelled_token", "-1"),
            ("payment_commitment_status_paid_token", "1"),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={"value": value})

        cls.payment_statuses = {}
        for config_token, token, name in cls.PAYMENT_STATUSES:
            ConfigProject.objects.update_or_create(token=config_token, defaults={"value": token})
            cls.payment_statuses[config_token], _ = PaymentStatus.objects.get_or_create(
                token=token, defaults={"name": name}
            )
        cls.paid = cls.payment_statuses["payment_status_paid_token"]
        cls.pending = cls.payment_statuses["payment_status_pending_token"]
        cls.returned = cls.payment_statuses["payment_status_returned_token"]

        cls.invoice_statuses = {}
        for token, name in (("2", "Confirmada"), ("3", "Enviada"), ("-1", "Vençuda"), ("0", "Pagada")):
            cls.invoice_statuses[token], _ = InvoiceStatus.objects.get_or_create(
                token=token, defaults={"name": name}
            )

        cls.direct_debit = PaymentType.objects.create(token="DIRECT_DEBIT", name="Domiciliació")
        cls.bank_transfer = PaymentType.objects.create(token="BANK_TRANSFER", name="Transferència")

        cls.holder = Person.objects.create(token="12345678B", name="Test", surname="DdTpv")
        cls.other_contract = Contract.objects.create(token="DD-TPV-OTHER", holder=cls.holder)

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))
        self.contract = Contract.objects.create(
            token="DD-TPV-1",
            holder=self.holder,
            payment=GeneralPayment.objects.create(type=self.direct_debit),
        )
        self._serial = 0

    def _invoice(self, status="3", payment_type="DIRECT_DEBIT", total="20.00",
                 payment_status=None, contract=None, is_active=True):
        self._serial += 1
        total = Decimal(total)
        invoice = Invoice.objects.create(
            token=f"DD-TPV-INV-{self._serial}",
            serie_final=f"FC/202610/{self._serial:06d}",
            contract=contract or self.contract,
            type_final="F",
            total_final=total,
            left_to_pay=total,
            status=self.invoice_statuses[status],
            is_active=is_active,
            payment_type_final=payment_type,
            payment_type_token_final=payment_type,
            payment_bank_final="ES9121000418450200051332",
            issue_date=date(2026, 10, 1),
            due_date=date(2026, 10, 31),
        )
        Payment.objects.create(
            invoice=invoice,
            amount=total,
            status=payment_status or self.pending,
            payment_type=payment_type,
            payment_type_token=payment_type,
            payment_bank="ES9121000418450200051332",
        )
        return invoice

    def _in_remittance(self, invoice, sent):
        remittance = PaymentRemittance.objects.create(
            token=f"REM-{invoice.token}", sent_at=date(2026, 10, 15) if sent else None
        )
        remittance.payments.add(*invoice.payments.all())

    def _cancel(self, **overrides):
        payload = {"period": "2026-4T", "role": "TITULAR"}
        payload.update(overrides)
        return self.client.post(
            reverse("cancel-direct-debit-ov", args=[self.contract.token]), payload, format="json"
        )

    # cancel-direct-debit

    def test_cancel_moves_open_direct_debit_invoices(self):
        pending = self._invoice()
        returned = self._invoice(status="-1", payment_status=self.returned)
        confirmed = self._invoice(status="2")
        sent_remittance = self._invoice()
        self._in_remittance(sent_remittance, sent=True)
        untouched = [
            self._invoice(payment_status=self.paid),
            self._invoice(total="-5.00"),
            self._invoice(status="0"),
            self._invoice(payment_type="BANK_TRANSFER"),
            self._invoice(is_active=False),
            self._invoice(contract=self.other_contract),
        ]
        pending_remittance = self._invoice()
        self._in_remittance(pending_remittance, sent=False)
        untouched.append(pending_remittance)

        response = self._cancel()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["message"], "Direct debit cancelled successfully.")
        moved = [pending, returned, confirmed, sent_remittance]
        self.assertCountEqual(response.data["updated_invoices"], [i.token for i in moved])
        for invoice in moved:
            invoice.refresh_from_db()
            self.assertEqual(invoice.payment_type_token_final, "BANK_TRANSFER")
            self.assertIsNone(invoice.payment_bank_final)
            payment = invoice.payments.get()
            self.assertEqual(payment.payment_type_token, "BANK_TRANSFER")
            self.assertIsNone(payment.payment_bank)
        for invoice in untouched:
            invoice.refresh_from_db()
            self.assertEqual(
                invoice.payment_bank_final, "ES9121000418450200051332", invoice.token
            )

        self.contract.payment.refresh_from_db()
        self.assertEqual(self.contract.payment.type, self.bank_transfer)
        observation = ContractObservation.objects.get(contract=self.contract)
        self.assertIn("(4)", observation.observation)
        self.assertEqual(
            LogInvoiceDataChange.objects.filter(object__in=moved).count(), len(moved)
        )

    def test_already_cancelled_contract_still_moves_open_invoices(self):
        self.contract.payment.type = self.bank_transfer
        self.contract.payment.save()
        invoice = self._invoice()

        response = self._cancel()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["message"], "Direct debit already cancelled.")
        self.assertEqual(response.data["updated_invoices"], [invoice.token])
        invoice.refresh_from_db()
        self.assertEqual(invoice.payment_type_token_final, "BANK_TRANSFER")
        self.assertEqual(ContractObservation.objects.filter(contract=self.contract).count(), 1)

    def test_already_cancelled_without_open_invoices_writes_nothing(self):
        self.contract.payment.type = self.bank_transfer
        self.contract.payment.save()

        response = self._cancel()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["updated_invoices"], [])
        self.assertFalse(ContractObservation.objects.filter(contract=self.contract).exists())

    def test_new_direct_debit_type_does_not_move_invoices(self):
        self.contract.payment.type = self.bank_transfer
        self.contract.payment.save()
        ConfigProject.objects.update_or_create(
            token="ov_cancel_direct_debit_payment_types",
            defaults={"value": "BANK_TRANSFER,DIRECT_DEBIT"},
        )
        invoice = self._invoice()

        response = self._cancel(new_payment_type="DIRECT_DEBIT")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["updated_invoices"], [])
        invoice.refresh_from_db()
        self.assertEqual(invoice.payment_type_token_final, "DIRECT_DEBIT")

    # /ov/invoice/paid/

    def _paid(self, invoice):
        return self.client.post(
            reverse("invoice-paid-ov"),
            {"contract_token": invoice.contract.token, "invoice_token": invoice.token},
            format="json",
        )

    def test_paid_rejects_receipt_in_pending_remittance(self):
        invoice = self._invoice()
        self._in_remittance(invoice, sent=False)

        response = self._paid(invoice)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["reason"], "pending_remittance")
        self.assertEqual(invoice.payments.get().status, self.pending)

    def test_paid_marks_direct_debit_invoice_paid(self):
        invoice = self._invoice(payment_status=self.returned)
        self._in_remittance(invoice, sent=True)

        response = self._paid(invoice)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["already_paid"])
        payment = invoice.payments.get()
        self.assertEqual(payment.status, self.paid)
        self.assertEqual(payment.payment_type, "TPV ONLINE")

    def test_paid_on_already_paid_invoice_returns_200_with_flag(self):
        invoice = self._invoice(status="0", payment_status=self.paid)
        # Ja cobrat: encara que el rebut sigui en una remesa pendent, no és cap conflicte
        self._in_remittance(invoice, sent=False)

        response = self._paid(invoice)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["already_paid"])

    def test_paid_ignores_inactive_receipt_in_pending_remittance(self):
        invoice = self._invoice(status="0", payment_status=self.paid)
        inactive = Payment.objects.create(
            invoice=invoice, amount=Decimal("20.00"), status=self.pending, is_active=False
        )
        remittance = PaymentRemittance.objects.create(token="REM-INACTIVE")
        remittance.payments.add(inactive)

        response = self._paid(invoice)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["already_paid"])
        inactive.refresh_from_db()
        self.assertEqual(inactive.status, self.pending)

    # /ov/invoice/paid/ i pagaments agrupats

    def _joined(self, *invoices, status_token="1", is_active=True):
        for config_token, token, name in (
            ("joined_payment_status_paid_token", "0", "Pagat"),
            ("joined_payment_status_pending_token", "1", "Pendent"),
            ("joined_payment_status_cancelled_token", "2", "Anul·lat"),
        ):
            ConfigProject.objects.update_or_create(token=config_token, defaults={"value": token})
            JoinedPaymentStatus.objects.get_or_create(token=token, defaults={"name": name})
        joined = JoinedPayment.objects.create(
            token="JOINED-1",
            contract=self.contract,
            status=JoinedPaymentStatus.objects.get(token=status_token),
            payment_type=self.bank_transfer,
            payment_type_name=self.bank_transfer.name,
            payment_type_token=self.bank_transfer.token,
            is_active=is_active,
        )
        for invoice in invoices:
            joined.payments.add(*invoice.payments.all())
        return joined

    def test_paid_closes_joined_payment_when_all_its_receipts_are_paid(self):
        first, second = self._invoice(), self._invoice()
        joined = self._joined(first, second)

        self.assertEqual(self._paid(first).status_code, 200)
        joined.refresh_from_db()
        self.assertEqual(joined.status.token, "1")

        self.assertEqual(self._paid(second).status_code, 200)
        joined.refresh_from_db()
        self.assertEqual(joined.status.token, "0")
        self.assertEqual(joined.payment_date, timezone.now().date())
        log = LogJoinedPaymentStatusChange.objects.get(object=joined)
        self.assertEqual(log.previous_status.token, "1")
        self.assertEqual(log.current_status.token, "0")
        self.assertEqual(log.user, self.user)
        # Només un registre: el tancament de l'agrupat no se'n duplica
        self.assertEqual(LogJoinedPaymentStatusChange.objects.filter(object=joined).count(), 1)

    def test_paid_ignores_inactive_receipts_when_closing_joined_payment(self):
        invoice = self._invoice()
        inactive = Payment.objects.create(
            invoice=invoice, amount=Decimal("5.00"), status=self.pending, is_active=False
        )
        joined = self._joined(invoice)
        joined.payments.add(inactive)

        self.assertEqual(self._paid(invoice).status_code, 200)

        joined.refresh_from_db()
        self.assertEqual(joined.status.token, "0")

    def test_paid_on_already_paid_invoice_closes_stale_joined_payment(self):
        invoice = self._invoice(status="0", payment_status=self.paid)
        joined = self._joined(invoice)

        response = self._paid(invoice)

        self.assertTrue(response.data["already_paid"])
        joined.refresh_from_db()
        self.assertEqual(joined.status.token, "0")

    def test_paid_does_not_reopen_cancelled_or_inactive_joined_payment(self):
        invoice = self._invoice()
        cancelled = self._joined(invoice, status_token="2")
        inactive = JoinedPayment.objects.create(
            token="JOINED-2", contract=self.contract, status=cancelled.status, is_active=False
        )
        inactive.payments.add(*invoice.payments.all())
        inactive.status = JoinedPaymentStatus.objects.get(token="1")
        inactive.save()

        self.assertEqual(self._paid(invoice).status_code, 200)

        cancelled.refresh_from_db()
        inactive.refresh_from_db()
        self.assertEqual(cancelled.status.token, "2")
        self.assertEqual(inactive.status.token, "1")
        self.assertFalse(LogJoinedPaymentStatusChange.objects.exists())

    # /ov/invoice/quick-pay/

    def _quick_pay(self, invoice):
        return self.client.post(
            reverse("quick-pay-ov"),
            {
                "contract_number": invoice.contract.token,
                "invoice_number": invoice.serie_final,
                "amount": str(invoice.total_final),
            },
            format="json",
        )

    def test_quick_pay_allows_direct_debit_invoice(self):
        invoice = self._invoice(payment_status=self.returned)

        response = self._quick_pay(invoice)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["payable"])

    def test_quick_pay_rejects_receipt_in_pending_remittance(self):
        invoice = self._invoice()
        self._in_remittance(invoice, sent=False)

        response = self._quick_pay(invoice)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["reason"], "pending_remittance")


class InvoiceReturnOVTests(TestCase):
    """`is_returned` i `last_return` a les factures de l'OV: si el banc ha
    retornat el rebut domiciliat. `is_returned` mentre algun rebut actiu
    continuï retornat; `last_return`, el darrer retorn dels rebuts actius
    (moviments de retorn o, sense moviments, la data i el motiu del rebut)."""

    DNI = "11111111H"

    @classmethod
    def setUpTestData(cls):
        from billing.models import RejectMotive

        cls.user = User.objects.create_user(
            username="ov-invoice-return-test", password="not-used"
        )
        cls.user.groups.add(Group.objects.get_or_create(name="ov")[0])
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-6"),
            ("payment_status_paid_token", "0"),
            ("payment_status_returned_token", "-2"),
        ):
            ConfigProject.objects.update_or_create(
                token=token, defaults={"value": value}
            )
        cls.paid = PaymentStatus.objects.get_or_create(
            token="0", defaults={"name": "Pagat"}
        )[0]
        cls.returned = PaymentStatus.objects.get_or_create(
            token="-2", defaults={"name": "Retornat"}
        )[0]
        cls.direct_debit = PaymentType.objects.get_or_create(token="DIRECT_DEBIT")[0]
        cls.am04 = RejectMotive.objects.create(token="AM04", name="Fons insuficients")
        cls.md01 = RejectMotive.objects.create(token="MD01", name="Sense mandat")
        cls.ac04 = RejectMotive.objects.create(token="AC04", name="Compte cancel·lat")

        cls.holder = Person.objects.create(
            token=HOLDER_TOKEN, name="Test", surname="Holder"
        )
        cls.contract = Contract.objects.create(
            token=PLAIN_TOKEN,
            holder=cls.holder,
            status=ContractStatus.objects.create(token="1", name="Alta"),
        )
        cls.expired = InvoiceStatus.objects.create(token="-1", name="Vençuda")

        # Sense cap retorn
        cls._invoice("RET-NONE", 0, cls.paid)
        # Retornat dues vegades i encara retornat: mana el darrer moviment
        payment = cls._invoice("RET-OPEN", 1, cls.returned)
        cls._return(payment, date(2026, 1, 10), cls.am04)
        cls._return(payment, date(2026, 2, 10), cls.md01)
        # Retornat i tornat a cobrar: ja no està retornat, però consta el retorn
        payment = cls._invoice("RET-REPAID", 2, cls.paid)
        cls._return(payment, date(2026, 1, 20), cls.ac04)
        # Rebut retornat inactiu (substituït): no compta
        payment = cls._invoice("RET-INACTIVE", 3, cls.returned, is_active=False)
        cls._return(payment, date(2026, 1, 5), cls.am04)
        # Moviment de retorn desactivat d'un rebut pagat: no compta
        payment = cls._invoice("RET-MOVE-OFF", 4, cls.paid)
        cls._return(payment, date(2026, 1, 6), cls.am04, is_active=False)
        # Dades antigues: rebut retornat sense moviments, amb data i motiu
        cls._invoice(
            "RET-LEGACY",
            5,
            cls.returned,
            reject_date=date(2025, 12, 1),
            reject=cls.am04,
        )
        # Moviment de retorn sense data: es conserva el motiu
        payment = cls._invoice("RET-NODATE", 6, cls.returned)
        cls._return(payment, None, cls.md01)
        # Un moviment amb data i un sense: mana el que té data
        payment = cls._invoice("RET-MIXED", 7, cls.returned)
        cls._return(payment, date(2026, 1, 15), cls.am04)
        cls._return(payment, None, cls.md01)

        cls.expected = {
            "RET-NONE": (False, None),
            "RET-OPEN": (
                True,
                {"date": "2026-02-10", "reason": {"code": "MD01", "name": "Sense mandat"}},
            ),
            "RET-REPAID": (
                False,
                {
                    "date": "2026-01-20",
                    "reason": {"code": "AC04", "name": "Compte cancel·lat"},
                },
            ),
            "RET-INACTIVE": (False, None),
            "RET-MOVE-OFF": (False, None),
            "RET-LEGACY": (
                True,
                {
                    "date": "2025-12-01",
                    "reason": {"code": "AM04", "name": "Fons insuficients"},
                },
            ),
            "RET-NODATE": (
                True,
                {"date": None, "reason": {"code": "MD01", "name": "Sense mandat"}},
            ),
            "RET-MIXED": (
                True,
                {
                    "date": "2026-01-15",
                    "reason": {"code": "AM04", "name": "Fons insuficients"},
                },
            ),
        }

    @classmethod
    def _invoice(cls, token, offset, payment_status, is_active=True, **payment_fields):
        invoice = Invoice.objects.create(
            token=token,
            serie_final=f"F-{token}",
            contract=cls.contract,
            status=cls.expired,
            issue_date=date(2026, 1, 1) + timedelta(days=offset),
            due_date=date(2026, 1, 31),
            customer_token_final=cls.DNI,
            payment_type_token_final="DIRECT_DEBIT",
            total_final=Decimal("50.00"),
            left_to_pay=Decimal("50.00"),
        )
        return Payment.objects.create(
            token=f"PAY-{token}",
            invoice=invoice,
            contract=cls.contract,
            status=payment_status,
            amount=Decimal("50.00"),
            payment_type_token="DIRECT_DEBIT",
            is_active=is_active,
            **payment_fields,
        )

    @classmethod
    def _return(cls, payment, movement_date, motive, is_active=True):
        PaymentMovement.objects.create(
            payment=payment,
            movement_date=movement_date,
            payment_type=cls.direct_debit,
            previous_status=cls.paid,
            current_status=cls.returned,
            reject_motive=motive,
            is_positive=False,
            is_active=is_active,
        )

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _assert_items(self, items):
        by_token = {item["invoice_token"]: item for item in items}
        self.assertEqual(set(by_token), set(self.expected))
        for token, (is_returned, last_return) in self.expected.items():
            self.assertIs(by_token[token]["is_returned"], is_returned, token)
            self.assertEqual(by_token[token]["last_return"], last_return, token)

    def test_list(self):
        response = self.client.get(
            reverse("invoices-ov"), {"contract_token": PLAIN_TOKEN}
        )
        self.assertEqual(response.status_code, 200)
        self._assert_items(response.data)

    def test_list_json_body(self):
        response = self.client.get(
            reverse("invoices-ov"), {"contract_token": PLAIN_TOKEN}
        )
        items = {item["invoice_token"]: item for item in response.json()}
        self.assertEqual(
            items["RET-OPEN"]["last_return"],
            {"date": "2026-02-10", "reason": {"code": "MD01", "name": "Sense mandat"}},
        )

    def test_unpaid_invoices(self):
        response = self.client.get(
            reverse("unpayed-invoices-ov"),
            {"contract_token": PLAIN_TOKEN, "statuses": "-1"},
        )
        self.assertEqual(response.status_code, 200)
        self._assert_items(response.data)

    def test_person_invoices(self):
        response = self.client.get(reverse("person-invoices-ov"), {"dni": self.DNI})
        self.assertEqual(response.status_code, 200)
        self._assert_items(response.data["results"][0]["invoices"])

    def test_single_invoice_and_full_detail(self):
        for token, (is_returned, last_return) in self.expected.items():
            single = self.client.get(
                reverse("invoice-ov"),
                {"contract_token": PLAIN_TOKEN, "invoice_token": token},
            )
            detail = self.client.get(
                reverse("invoice-detail-by-token-ov", kwargs={"token": token})
            )
            for response in (single, detail):
                self.assertEqual(response.status_code, 200, token)
                self.assertIs(response.data["is_returned"], is_returned, token)
                self.assertEqual(response.data["last_return"], last_return, token)

    def test_list_queries_do_not_grow_with_invoices(self):
        url = reverse("invoices-ov")
        params = {"contract_token": PLAIN_TOKEN}
        with CaptureQueriesContext(connection) as before:
            self.client.get(url, params)
        for index in range(3):
            payment = self._invoice(f"RET-EXTRA-{index}", 10 + index, self.returned)
            self._return(payment, date(2026, 3, 1), self.am04)
        with CaptureQueriesContext(connection) as after:
            response = self.client.get(url, params)

        self.assertEqual(len(response.data), len(self.expected) + 3)
        self.assertEqual(len(after.captured_queries), len(before.captured_queries))

    def test_without_returned_status_config_nothing_is_returned(self):
        ConfigProject.objects.filter(token="payment_status_returned_token").delete()

        response = self.client.get(
            reverse("invoices-ov"), {"contract_token": PLAIN_TOKEN}
        )

        self.assertEqual(response.status_code, 200)
        for item in response.data:
            self.assertIs(item["is_returned"], False)
            self.assertIsNone(item["last_return"])


class UpdateIbanDirectDebitOVTests(TestCase):
    """`update-iban` posa el compte nou i passa el contracte a domiciliació
    (`direct_debit_token`), amb historial, mandat i còpia de la forma de
    pagament si és compartida."""

    OLD_IBAN = "ES1111111111111111111111"
    NEW_IBAN = "ES2222222222222222222222"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="ov-update-iban-test", password="not-used")
        cls.user.groups.add(Group.objects.get_or_create(name="ov")[0])
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("direct_debit_token", "DIRECT_DEBIT"),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={"value": value})
        cls.status = ContractStatus.objects.create(token="1", name="Activo")
        cls.direct_debit = PaymentType.objects.create(token="DIRECT_DEBIT", name="Domiciliación")
        cls.cash = PaymentType.objects.create(token="CASH", name="Efectivo")
        cls.holder = Person.objects.create(token=HOLDER_TOKEN, name="Test", surname="Holder")

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))
        self.old_bank = PersonBank.objects.create(
            person=self.holder, dni=HOLDER_TOKEN, iban=self.OLD_IBAN, is_active=True
        )
        self.payment = GeneralPayment.objects.create(token="GP-IBAN", type=self.cash)
        self.contract = Contract.objects.create(
            token=PLAIN_TOKEN, status=self.status, holder=self.holder, payment=self.payment
        )

    def _post(self, iban=NEW_IBAN, nif=HOLDER_TOKEN):
        return self.client.post(
            f"{reverse('update-iban-ov')}?contract_token={self.contract.token}",
            {
                "iban": iban,
                "nif": nif,
                "iban_holder_name": "Test Holder",
                "iban_holder_dni": HOLDER_TOKEN,
            },
            format="json",
        )

    def test_response_returns_the_iban_masked(self):
        response = self._post()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["data"]["iban"], "******2222")
        self.assertNotIn(self.NEW_IBAN, response.content.decode())

        response = self.client.get(
            reverse("billing-data-ov"), {"contract_token": self.contract.token}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["iban"], "******2222")
        self.assertNotIn(self.NEW_IBAN, response.content.decode())

    def _logs(self, field_name):
        from contract.models import ContractLog

        return ContractLog.objects.filter(contract=self.contract, field_name=field_name)

    def test_cash_contract_becomes_direct_debit(self):
        response = self._post()

        self.assertEqual(response.status_code, 200, response.data)
        self.contract.refresh_from_db()
        payment = self.contract.payment
        self.assertEqual(payment.pk, self.payment.pk)
        self.assertEqual(payment.type, self.direct_debit)
        self.assertEqual(payment.IBAN.iban, self.NEW_IBAN)
        self.assertTrue(payment.mandate_id)
        self.assertTrue(payment.mandate_logs.filter(new_mandate_id=payment.mandate_id).exists())
        change = ContractDataChange.objects.get(contract=self.contract)
        self.assertEqual(change.previous_payment_type, self.cash)
        self.assertEqual(change.new_payment_type, self.direct_debit)
        self.assertEqual(change.new_payment, payment.IBAN)
        self.assertIsNone(change.new_general_payment)
        self.assertEqual(self._logs("payment_type").get().new_value, "DIRECT_DEBIT")
        self.assertEqual(self._logs("payment_IBAN").get().new_value, self.NEW_IBAN)

    def test_shared_payment_is_copied_for_this_contract_only(self):
        self.payment.IBAN = self.old_bank
        self.payment.save()
        other = Contract.objects.create(
            token="OTHER-1", status=self.status, holder=self.holder, payment=self.payment
        )

        response = self._post()

        self.assertEqual(response.status_code, 200, response.data)
        self.contract.refresh_from_db()
        other.refresh_from_db()
        self.old_bank.refresh_from_db()
        self.assertNotEqual(self.contract.payment_id, self.payment.pk)
        self.assertEqual(self.contract.payment.type, self.direct_debit)
        self.assertEqual(self.contract.payment.IBAN.iban, self.NEW_IBAN)
        # L'altre contracte continua igual i el compte vell, actiu
        self.assertEqual(other.payment_id, self.payment.pk)
        self.assertEqual(other.payment.type, self.cash)
        self.assertEqual(other.payment.IBAN, self.old_bank)
        self.assertTrue(self.old_bank.is_active)
        change = ContractDataChange.objects.get(contract=self.contract)
        self.assertEqual(change.new_general_payment, self.contract.payment)

    def test_same_iban_already_direct_debit_changes_nothing(self):
        self.payment.type = self.direct_debit
        self.payment.IBAN = self.old_bank
        self.payment.mandate_id = "M-1"
        self.payment.save()

        response = self._post(iban=self.OLD_IBAN.lower())

        self.assertEqual(response.status_code, 200, response.data)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.IBAN, self.old_bank)
        self.assertEqual(self.payment.mandate_id, "M-1")
        self.assertEqual(PersonBank.objects.filter(person=self.holder).count(), 1)
        self.assertFalse(ContractDataChange.objects.filter(contract=self.contract).exists())

    def test_same_iban_on_cash_only_changes_type_and_keeps_signed_mandate(self):
        self.payment.IBAN = self.old_bank
        self.payment.save()
        GeneralPaymentSepaDocument.objects.create(general_payment=self.payment, checked=True)

        response = self._post(iban=self.OLD_IBAN)

        self.assertEqual(response.status_code, 200, response.data)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.type, self.direct_debit)
        self.assertEqual(self.payment.IBAN, self.old_bank)
        self.assertTrue(self.payment.mandate_id)
        self.assertTrue(GeneralPaymentSepaDocument.objects.filter(general_payment=self.payment).exists())
        self.assertFalse(self._logs("payment_IBAN").exists())
        self.assertEqual(self._logs("payment_type").count(), 1)

    def test_new_iban_retires_old_signed_mandate_and_renews_mandate_id(self):
        from billing.utils.payment_service import generate_mandate_id

        self.payment.type = self.direct_debit
        self.payment.IBAN = self.old_bank
        self.payment.mandate_id = generate_mandate_id(self.payment, self.contract.token)
        self.payment.save()
        self.payment.mandate_logs.create(new_mandate_id=self.payment.mandate_id)
        previous_mandate = self.payment.mandate_id
        document = Document.objects.create(
            document_name="mandat.pdf", entity="SEPA", entity_id=self.payment.pk, service="hdd"
        )
        GeneralPaymentSepaDocument.objects.create(
            general_payment=self.payment, file=document, checked=True
        )

        response = self._post()

        self.assertEqual(response.status_code, 200, response.data)
        self.payment.refresh_from_db()
        self.old_bank.refresh_from_db()
        self.assertEqual(self.payment.IBAN.iban, self.NEW_IBAN)
        self.assertNotEqual(self.payment.mandate_id, previous_mandate)
        self.assertFalse(self.old_bank.is_active)
        self.assertFalse(response.data["data"]["has_sepa_document"])
        self.assertFalse(GeneralPaymentSepaDocument.objects.filter(general_payment=self.payment).exists())
        self.assertTrue(Document.objects.filter(pk=document.pk).exists())
        self.assertFalse(self._logs("payment_type").exists())

    def test_contract_without_payment_gets_direct_debit_payment(self):
        self.contract.payment = None
        self.contract.save()

        response = self._post()

        self.assertEqual(response.status_code, 200, response.data)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.payment.type, self.direct_debit)
        self.assertEqual(self.contract.payment.IBAN.iban, self.NEW_IBAN)

    def test_nif_mismatch_returns_400_and_changes_nothing(self):
        response = self._post(nif="00000000T")

        self.assertEqual(response.status_code, 400)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.type, self.cash)
        self.assertEqual(PersonBank.objects.filter(person=self.holder).count(), 1)

    def test_missing_direct_debit_config_returns_500_and_changes_nothing(self):
        ConfigProject.objects.filter(token="direct_debit_token").delete()

        response = self._post()

        self.assertEqual(response.status_code, 500)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.type, self.cash)
        self.assertIsNone(self.payment.IBAN)

    def test_signed_mandate_can_be_uploaded_after_update(self):
        with tempfile.TemporaryDirectory() as storage, override_settings(
            DOCUMENT_STORAGE_PATH=storage
        ):
            self.assertEqual(self._post().status_code, 200)
            response = self.client.post(
                reverse("upload-sepa-signed-ov", kwargs={"contract_token": PLAIN_TOKEN}),
                {
                    "sepa": SimpleUploadedFile(
                        "sepa.pdf", b"%PDF-1.4 test", content_type="application/pdf"
                    ),
                    "iban": self.NEW_IBAN,
                },
                format="multipart",
            )

        self.assertEqual(response.status_code, 201, response.data)
        self.contract.refresh_from_db()
        self.assertTrue(
            GeneralPaymentSepaDocument.objects.filter(general_payment=self.contract.payment).exists()
        )


class OVBlockedDniTests(TestCase):
    """Els DNI genèrics (99999999R) es rebutgen a tots els endpoints de l'OV
    que reben un DNI, abans de cap consulta, encara que hi hagi dades."""

    BLOCKED_VARIANTS = ("99999999R", " 99.999.999-r ")

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-blocked-dni-test", password="not-used"
        )
        cls.user.groups.add(Group.objects.get_or_create(name="ov")[0])
        # Una fitxa amb el DNI genèric: no s'ha de poder consultar.
        Person.objects.create(token="99999999R", name="Generic", surname="Dni")
        ConfigProject.objects.get_or_create(
            token="contract_terminated_status", defaults={"value": "-1"}
        )

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    def _assert_query_blocked(self, url, extra=None):
        for dni in self.BLOCKED_VARIANTS:
            with self.subTest(url=url, dni=dni):
                cache.clear()
                response = self.client.get(url, {**(extra or {}), "dni": dni})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data, {"error": "DNI not allowed"})

    def test_query_endpoints_reject_blocked_dni(self):
        contract = {"contract_token": "ANY"}
        cases = [
            (reverse("contracts-ov"), None),
            (reverse("person-data-ov"), None),
            (reverse("person-invoices-ov"), None),
            (reverse("person-contracts-ov"), None),
            (
                reverse("payment-receipt-ov"),
                {"contract_token": "ANY", "payment_token": "ANY"},
            ),
            (reverse("consumptions-ov"), contract),
            (reverse("consumption-download-ov", args=[1]), contract),
            (reverse("contract-ov"), contract),
            (reverse("contract-detail-by-token-ov", args=["ANY"]), None),
        ]
        for url, extra in cases:
            self._assert_query_blocked(url, extra)

    def test_other_dni_is_not_blocked(self):
        response = self.client.get(reverse("person-data-ov"), {"dni": "87654321X"})

        self.assertEqual(response.status_code, 404)

    def _assert_field_blocked(self, url, payload, path, query=None):
        if query:
            url = f"{url}?{query}"
        response = self.client.post(url, payload, format="json")
        self.assertEqual(response.status_code, 400)
        errors = response.data
        for key in path:
            errors = errors[key]
        self.assertEqual([str(error) for error in errors], ["DNI not allowed."])

    def test_consumptions_download_rejects_blocked_dni(self):
        self._assert_field_blocked(
            reverse("consumptions-download-ov"),
            {"contract_token": "ANY", "dni": " 99.999.999-r "},
            ["dni"],
        )

    def test_update_iban_rejects_blocked_dni(self):
        Contract.objects.create(token="OV-BLOCKED-DNI")
        for field in ("nif", "iban_holder_dni"):
            with self.subTest(field=field):
                cache.clear()
                payload = {
                    "iban": "ES9121000418450200051332",
                    "nif": "87654321X",
                    "iban_holder_name": "Nom",
                    "iban_holder_dni": "87654321X",
                    field: "99999999R",
                }
                self._assert_field_blocked(
                    reverse("update-iban-ov"),
                    payload,
                    ["error", field],
                    query="contract_token=OV-BLOCKED-DNI",
                )

    def test_contract_procedure_rejects_blocked_dni(self):
        for field in ("holder_dni", "iban_holder_dni"):
            with self.subTest(field=field):
                self._assert_field_blocked(
                    reverse("contract-procedure-ov"),
                    {"holder_dni": "87654321X", field: "99999999R"},
                    [field],
                )
        self.assertEqual(Person.objects.filter(token="87654321X").count(), 0)

    def test_contract_termination_rejects_blocked_dni(self):
        self._assert_field_blocked(
            reverse("contract-termination-procedure-ov"),
            {"contract_token": "ANY", "holder_dni": "99999999R", "reason_token": "1"},
            ["holder_dni"],
        )

    def test_contract_change_rejects_blocked_dni(self):
        cases = [
            ("outgoing", "holder_dni"),
            ("incoming", "holder_dni"),
            ("incoming", "iban_holder_dni"),
        ]
        for block, field in cases:
            with self.subTest(block=block, field=field):
                payload = {
                    "outgoing": {"contract_token": "ANY", "holder_dni": "87654321X"},
                    "incoming": {"holder_dni": "12345678Z"},
                }
                payload[block][field] = "99999999R"
                self._assert_field_blocked(
                    reverse("contract-change-procedure-ov"),
                    payload,
                    [block, field],
                )


class OVEndpointThrottleRatesTests(SimpleTestCase):
    """Els endpoints de l'OV amb límit propi fan servir la taxa comuna; el general no canvia."""

    def test_dedicated_throttles_use_common_rate(self):
        from ov import throttles

        dedicated = [
            throttles.DniEnumerationThrottle,
            throttles.PersonDataThrottle,
            throttles.QuickPayThrottle,
            throttles.SepaDocumentThrottle,
            throttles.CancelDirectDebitThrottle,
            throttles.PaymentReceiptThrottle,
            throttles.ReturnRequestThrottle,
            throttles.ContractProcedureThrottle,
            throttles.ContractTerminationProcedureThrottle,
            throttles.ContractChangeProcedureThrottle,
            throttles.PersonInvoicesThrottle,
            throttles.PersonContractsThrottle,
            throttles.IbanUpdateThrottle,
            throttles.InvoicePaidThrottle,
            throttles.CreateReadingThrottle,
        ]
        for throttle_class in dedicated:
            with self.subTest(throttle=throttle_class.__name__):
                throttle = throttle_class()
                self.assertEqual(throttle.rate, "150/min")
                self.assertEqual((throttle.num_requests, throttle.duration), (150, 60))
        # Cada endpoint manté el seu comptador
        scopes = [throttle_class.scope for throttle_class in dedicated]
        self.assertEqual(len(scopes), len(set(scopes)))

    def test_general_throttle_keeps_its_rate(self):
        from ov.throttles import OVGeneralThrottle

        self.assertEqual(OVGeneralThrottle().rate, settings.OV_GENERAL_THROTTLE_RATE)


class SupplyPointTypeOVTests(TestCase):
    """El tipus del punt de subministrament (`{token, name}` o `null`) a
    `/ov/addresses/` i, com a `supply_point_type`, a les respostes de
    contracte i de factures de persona."""

    DNI = "11111111H"

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-sp-type-test", password="not-used"
        )
        cls.user.groups.add(Group.objects.get_or_create(name="ov")[0])
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-1"),
        ):
            if not ConfigProject.objects.filter(token=token).exists():
                ConfigProject.objects.create(token=token, value=value)
        ConfigProject.objects.update_or_create(
            token="contract_active_token", defaults={"value": "1"}
        )
        cls.status = ContractStatus.objects.create(token="1", name="Alta")
        invoice_status = InvoiceStatus.objects.create(token="3", name="Enviada")
        cls.person = Person.objects.create(token=cls.DNI, name="Persona")

        street_type = StreetType.objects.create(abbreviation="C", name="Carrer")
        city = City.objects.create(token="CITY-SPT", name="Ciutat")
        street = Street.objects.create(name="Major", type=street_type, city=city)
        country = Country.objects.create(name="Espanya", iso_code="ES")

        def address(token, number):
            return Address.objects.create(
                token=token,
                street=street,
                street_number=StreetNumber.objects.create(
                    street=street, number=number
                ),
                city=city,
                country=country,
            )

        cls.sp_type = SupplyPointType.objects.create(
            token="TYPE-DOM", name="Domestic"
        )
        cls.typed_sp = SupplyPoint.objects.create(
            token="SP-SPT-1", address=address("ADDR-SPT-1", 1), type=cls.sp_type
        )
        cls.untyped_sp = SupplyPoint.objects.create(
            token="SP-SPT-2", address=address("ADDR-SPT-2", 2)
        )

        def contract(token, supply_point, mandate):
            return Contract.objects.create(
                token=token,
                status=cls.status,
                holder=cls.person,
                supply_point_default=supply_point,
                payment=GeneralPayment.objects.create(mandate_id=mandate),
            )

        cls.typed_contract = contract("CTR-SPT-1", cls.typed_sp, "111111000001")
        cls.untyped_contract = contract("CTR-SPT-2", cls.untyped_sp, "111111000002")
        cls.no_sp_contract = Contract.objects.create(
            token="CTR-SPT-3", status=cls.status, holder=cls.person
        )
        for number, current in (
            ("1", cls.typed_contract),
            ("2", cls.untyped_contract),
        ):
            Invoice.objects.create(
                token=f"INV-SPT-{number}",
                serie_final=f"F-SPT-{number}",
                contract=current,
                status=invoice_status,
                issue_date=date(2025, 1, 15),
                customer_token_final=cls.DNI,
                total_final=Decimal("10.00"),
                left_to_pay=Decimal("0.00"),
            )

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))

    EXPECTED = {"token": "TYPE-DOM", "name": "Domestic"}

    def test_helper_returns_type_or_none(self):
        from ov.serializers import supply_point_type_data

        self.assertEqual(supply_point_type_data(self.typed_contract), self.EXPECTED)
        self.assertIsNone(supply_point_type_data(self.untyped_contract))
        self.assertIsNone(supply_point_type_data(self.no_sp_contract))

    def test_addresses_include_type_or_null(self):
        response = self.client.get(reverse("addresses-ov"), {"search": "Major"})

        self.assertEqual(response.status_code, 200)
        types = {
            sp["token"]: sp["type"]
            for item in response.data["results"]
            for sp in item["supply_points"]
        }
        self.assertEqual(
            types, {"SP-SPT-1": self.EXPECTED, "SP-SPT-2": None}
        )

    def test_contract_detail_includes_type(self):
        for contract, expected in (
            (self.typed_contract, self.EXPECTED),
            (self.untyped_contract, None),
            (self.no_sp_contract, None),
        ):
            response = self.client.get(
                reverse("contract-ov"), {"contract_token": contract.token}
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["supply_point_type"], expected)

    def test_contract_by_token_includes_type(self):
        for contract, expected in (
            (self.typed_contract, self.EXPECTED),
            (self.untyped_contract, None),
        ):
            response = self.client.get(
                reverse("contract-detail-by-token-ov", kwargs={"token": contract.token})
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["supply_point_type"], expected)

    def test_contract_by_nic_includes_type(self):
        for nic, expected in (
            ("111111000001", self.EXPECTED),
            ("111111000002", None),
        ):
            response = self.client.get(
                reverse("contract-by-nic-ov", kwargs={"nic": nic})
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["supply_point_type"], expected)

    def test_contracts_list_includes_type(self):
        response = self.client.get(reverse("contracts-ov"), {"dni": self.DNI})

        self.assertEqual(response.status_code, 200)
        types = {
            item["token"]: item["supply_point_type"]
            for item in response.data["results"]
        }
        self.assertEqual(
            types,
            {"CTR-SPT-1": self.EXPECTED, "CTR-SPT-2": None, "CTR-SPT-3": None},
        )

    def test_person_contracts_includes_type(self):
        response = self.client.get(reverse("person-contracts-ov"), {"dni": self.DNI})

        self.assertEqual(response.status_code, 200)
        types = {
            item["contract_token"]: item["supply_point_type"]
            for item in response.data["results"]
        }
        self.assertEqual(
            types,
            {"CTR-SPT-1": self.EXPECTED, "CTR-SPT-2": None, "CTR-SPT-3": None},
        )

    def test_person_invoices_includes_type_per_contract(self):
        response = self.client.get(reverse("person-invoices-ov"), {"dni": self.DNI})

        self.assertEqual(response.status_code, 200)
        types = {
            group["contract_number"]: group["supply_point_type"]
            for group in response.data["results"]
        }
        self.assertEqual(types, {"CTR-SPT-1": self.EXPECTED, "CTR-SPT-2": None})


# --- Signatura de les peticions (X-OV-Client / X-OV-Signature) --------------------------------
# Les mateixes proves d'una família de vistes, ara amb el mode estricte i el client que signa.

@override_settings(OV_SECURITY_MODE="true", OV_SHARED_SECRET=SIGNING_SECRET)
class SignedDictionaryEndpointsTests(SignedOVMixin, DictionaryEndpointsTests):
    pass


@override_settings(OV_SECURITY_MODE="true", OV_SHARED_SECRET=SIGNING_SECRET)
class SignedQuickPayOVTests(SignedOVMixin, QuickPayOVTests):
    pass


@override_settings(OV_SECURITY_MODE="true", OV_SHARED_SECRET=SIGNING_SECRET)
class SignedContractProcedureOVTests(SignedOVMixin, ContractProcedureOVTests):
    pass


class OVSignaturePermissionTests(TestCase):
    """IsOVUser amb OV_SECURITY_MODE: false no mira res, debug mai bloqueja, true és estricte."""

    URL_NAME = "contract-statuses-dictionary-ov"

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="ov-sig-user", password="x")
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))
        self.url = reverse(self.URL_NAME)

    def _get(self, headers=None, client=None):
        return (client or self.client).get(self.url, **(headers or {}))

    def _bad_requests(self):
        now = int(time.time())
        return {
            "sense capçaleres": {},
            "signatura incorrecta": _signature_headers("GET", self.url, secret="un altre"),
            "caducada": _signature_headers("GET", self.url, ts=now - 300),
            "client mal format": _signature_headers("GET", self.url, client="client no vàlid!"),
            "mètode diferent": _signature_headers("POST", self.url),
            "ruta diferent": _signature_headers("GET", "/ov/altra/"),
        }

    @override_settings(OV_SECURITY_MODE="true", OV_SHARED_SECRET=SIGNING_SECRET)
    def test_true_rejects_invalid_requests(self):
        for name, headers in self._bad_requests().items():
            with self.subTest(name), self.assertLogs("ov.signature", "WARNING"):
                self.assertEqual(self._get(headers).status_code, 403)

    @override_settings(OV_SECURITY_MODE="true", OV_SHARED_SECRET=SIGNING_SECRET)
    def test_true_accepts_valid_and_previous_secret(self):
        self.assertEqual(self._get(_signature_headers("GET", self.url)).status_code, 200)
        with override_settings(OV_SHARED_SECRET="nou", OV_SHARED_SECRET_PREVIOUS=SIGNING_SECRET):
            self.assertEqual(self._get(_signature_headers("GET", self.url)).status_code, 200)

    def test_normalize_path(self):
        self.assertEqual(normalize_path("/api" + self.url), self.url)
        self.assertEqual(normalize_path("/ov/contract/A?B/"), "/ov/contract/A?B/")

    @override_settings(OV_SECURITY_MODE="true", OV_SHARED_SECRET=SIGNING_SECRET)
    def test_true_applies_to_superuser(self):
        admin = User.objects.create_superuser("ov-sig-admin", "a@example.com", "x")
        client = APIClient()
        client.force_authenticate(admin)
        self.assertEqual(self._get(client=client).status_code, 403)
        self.assertEqual(
            self._get(_signature_headers("GET", self.url), client=client).status_code, 200
        )

    @override_settings(OV_SECURITY_MODE="true", OV_SHARED_SECRET=SIGNING_SECRET)
    def test_true_still_requires_ov_group(self):
        other = APIClient()
        other.force_authenticate(User.objects.create_user("ov-sig-other", password="x"))
        self.assertEqual(
            self._get(_signature_headers("GET", self.url), client=other).status_code, 403
        )

    @override_settings(OV_SECURITY_MODE="true", OV_SHARED_SECRET=SIGNING_SECRET)
    def test_true_logs_are_minimal(self):
        with self.assertLogs("ov.signature", "INFO") as logs:
            self._get(_signature_headers("GET", self.url))
            self._get()
        self.assertEqual(
            [r.getMessage() for r in logs.records],
            ["ov.signature: ok", "ov.signature: rejected"],
        )

    @override_settings(OV_SECURITY_MODE="debug", OV_SHARED_SECRET=SIGNING_SECRET)
    def test_debug_never_blocks_and_is_explicit(self):
        for name, headers in self._bad_requests().items():
            with self.subTest(name), self.assertLogs("ov.signature", "WARNING") as logs:
                self.assertEqual(self._get(headers).status_code, 200)
            self.assertNotIn(SIGNING_SECRET, " ".join(logs.output))

    @override_settings(OV_SECURITY_MODE="false", OV_SHARED_SECRET=SIGNING_SECRET)
    def test_false_ignores_headers(self):
        with self.assertNoLogs("ov.signature"):
            for headers in self._bad_requests().values():
                self.assertEqual(self._get(headers).status_code, 200)

    @override_settings(
        OV_SECURITY_MODE="true", OV_SHARED_SECRET=SIGNING_SECRET, OV_GENERAL_THROTTLE_RATE="10/min"
    )
    def test_throttle_per_client_below_account_ceiling(self):
        # 10/min al compte => 2/min per abonat (OV_CLIENT_THROTTLE_RATIO = 0.2)
        def call(client):
            return self._get(_signature_headers("GET", self.url, client=client)).status_code

        self.assertEqual([call("198.51.100.1") for _ in range(3)], [200, 200, 429])
        self.assertEqual([call("198.51.100.2") for _ in range(3)], [200, 200, 429])

    def _account_history(self):
        account = self.user.pk
        return caches["default"].get(f"throttle_ov_general_{account}", [])

    def _client_history(self, client):
        account = self.user.pk
        return caches["default"].get(f"throttle_ov_general_{account}:{client}", [])

    @override_settings(
        OV_SECURITY_MODE="true", OV_SHARED_SECRET=SIGNING_SECRET, OV_GENERAL_THROTTLE_RATE="10/min"
    )
    def test_rejected_requests_consume_no_quota(self):
        def call(client):
            return self._get(_signature_headers("GET", self.url, client=client))

        # Sostre de l'abonat (2): el compte no compta la rebutjada i l'espera és la de la finestra
        responses = [call("198.51.100.1") for _ in range(3)]
        self.assertEqual(responses[-1].status_code, 429)
        self.assertGreater(int(responses[-1]["Retry-After"]), 50)
        self.assertEqual(len(self._account_history()), 2)
        # Sostre del compte (10): l'abonat rebutjat no gasta la seva quota
        for n in range(2, 6):
            self.assertEqual([call(f"198.51.100.{n}").status_code for _ in range(2)], [200, 200])
        self.assertEqual(call("198.51.100.9").status_code, 429)
        self.assertEqual(self._client_history("198.51.100.9"), [])
        self.assertEqual(len(self._account_history()), 10)

    @override_settings(
        OV_SECURITY_MODE="debug", OV_SHARED_SECRET=SIGNING_SECRET, OV_GENERAL_THROTTLE_RATE="10/min"
    )
    def test_debug_has_no_per_client_limit(self):
        # En debug només compta el compte (10/min): un abonat pot passar de 2 peticions
        def call():
            return self._get(_signature_headers("GET", self.url, client="198.51.100.1")).status_code

        self.assertEqual([call() for _ in range(11)], [200] * 10 + [429])
