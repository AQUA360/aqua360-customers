"""Segona validació de les consultes de contracte de l'OV (capçalera X-OV-Document).

Totes les dades són inventades.
"""

import hashlib
import hmac
import time
from datetime import date
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from billing.models import (
    GeneralPayment,
    Invoice,
    InvoiceStatus,
    Payment,
    PaymentStatus,
    Reading,
)
from contract.models import (
    Contract,
    ContractLog,
    ContractObservation,
    ContractStatus,
    PaymentType,
)
from coredata.models import ConfigProject, Person, PersonBank, PersonContact
from coredata.utils.person_dni_utils import normalize_person_dni
from ov.blocked_dni import OV_BLOCKED_DNIS
from ov.document_check import document_allowed
from ov.signature import compute_signature
from ov.tests import (
    SIGNING_CLIENT,
    SIGNING_SECRET,
    SignedAPIClient,
    SignedOVMixin,
    _ov_user,
)
from ov.urls import urlpatterns
from service.models import Company, Exploitation, Meter, SupplyPoint

HOLDER_DNI = "DOCTITULAR"
ACCOUNT_DNI = "DOCCOMPTE"  # `PersonBank.dni` del compte actual
PAYER_DNI = "DOCPAGADOR"  # persona del compte actual
HISTORIC_DNI = "DOCHISTORIC"  # només congelat a una factura i al seu pagament
OTHER_DNI = "DOCALTRE"  # propietari i llogater: no compten
BLOCKED_DNI = next(iter(OV_BLOCKED_DNIS))

TOKEN = "DOC-CONTRACT"
NIC = "000000000001"
MISSING = "NO-EXISTEIX"
MISSING_NIC = "000000000002"


def fake_iban(account):
    """IBAN inventat amb dígits de control correctes, generat en executar la prova."""
    bban = f"{account:020d}"
    return f"ES{98 - int(bban + '142800') % 97:02d}{bban}"


IBAN = fake_iban(1)
NEW_IBAN = fake_iban(2)


def document_hash(dni, secret=SIGNING_SECRET):
    return hmac.new(
        secret.encode(), normalize_person_dni(dni).encode(), hashlib.sha256
    ).hexdigest()


# Rutes (per nom d'`ov/urls.py`) sense segona validació. Una ruta nova s'ha de
# classificar aquí o a `DocumentCheckTestCase.cases()`.
EXEMPT = {
    "person-data-ov",
    "person-invoices-ov",
    "person-contracts-ov",
    "contracts-ov",
    "invoice-paid-ov",
    "quick-pay-ov",
    "invoice-return-request-ov",
    "create-reading-ov",
    "contract-procedure-ov",
    "contract-request-status-ov",
    "contract-request-pdf-ov",
    "contract-request-signed-ov",
    "contract-termination-procedure-ov",
    "contract-change-procedure-ov",
    "upload-sepa-signed-ov",
    "contract-statuses-dictionary-ov",
    "payment-types-dictionary-ov",
    "invoice-statuses-dictionary-ov",
    "procedure-tariffs-dictionary-ov",
    "contract-request-types-dictionary-ov",
    "contract-termination-types-dictionary-ov",
    "properties-ov",
    "addresses-ov",
    "supply-cuts-ov",
}


class DocumentCheckTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="ov-document-test", password="x")
        for token, value in (
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
            ("contract_active_token", "1"),
            ("direct_debit_token", "DIRECT_DEBIT"),
            ("payment_status_paid_token", "0"),
            ("invoice_status_paid_token", "0"),
            ("invoice_status_cancelled_token", "-6"),
            ("invoice_type_invoice_token", "F"),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={"value": value})

        status, _ = ContractStatus.objects.get_or_create(token="1", defaults={"name": "Alta"})
        direct_debit, _ = PaymentType.objects.get_or_create(
            token="DIRECT_DEBIT", defaults={"name": "Domiciliació"}
        )
        PaymentType.objects.get_or_create(
            token="BANK_TRANSFER", defaults={"name": "Transferència"}
        )
        company = Company.objects.create(name="Aigua de prova", vat="CIF-PROVA")
        exploitation = Exploitation.objects.create(
            token="EXP-DOC", name="Explotació de prova", company=company, is_active=True
        )

        cls.holder = Person.objects.create(token=HOLDER_DNI, name="Persona", surname="Titular")
        payer = Person.objects.create(token=PAYER_DNI, name="Persona", surname="Pagadora")
        other = Person.objects.create(token=OTHER_DNI, name="Persona", surname="Altra")
        cls.bank = PersonBank.objects.create(
            person=payer, dni=ACCOUNT_DNI, iban=IBAN, is_active=True
        )
        cls.payment_method = GeneralPayment.objects.create(
            token="GP-DOC", type=direct_debit, IBAN=cls.bank, mandate_id=NIC
        )
        meter = Meter.objects.create(code="MTR-DOC")
        supply_point = SupplyPoint.objects.create(token="SP-DOC", meter=meter)
        cls.contract = Contract.objects.create(
            token=TOKEN,
            holder=cls.holder,
            owner=other,
            tenant=other,
            payment=cls.payment_method,
            supply_point_default=supply_point,
        )
        Contract.objects.filter(pk=cls.contract.pk).update(status=status)

        cls.reading = Reading.objects.create(
            meter=meter,
            contract=cls.contract,
            reading_date=date(2026, 1, 10),
            reading_value=100,
            real_consumption=10,
        )
        invoice_status, _ = InvoiceStatus.objects.get_or_create(
            token="3", defaults={"name": "Enviada"}
        )

        def invoice(token, contract=cls.contract, customer=None, payer_dni=None):
            return Invoice.objects.create(
                token=token,
                serie_final=f"SERIE-{token}",
                contract=contract,
                exploitation=exploitation,
                status=invoice_status,
                type_final="F",
                issue_date=date(2026, 1, 15),
                billing_period_year=2026,
                billing_period_month=1,
                total_final=Decimal("40.00"),
                left_to_pay=Decimal("0.00"),
                customer_token_final=customer,
                payer_token_final=payer_dni,
            )

        cls.invoice = invoice("INV-DOC")
        cls.invoice.readings.add(cls.reading)
        cls.historic_invoice = invoice("INV-HIST", customer=HISTORIC_DNI)
        cls.orphan_invoice = invoice("INV-ORPHAN", contract=None, payer_dni=HISTORIC_DNI)
        cls.empty_orphan_invoice = invoice("INV-ORPHAN-EMPTY", contract=None)

        paid, _ = PaymentStatus.objects.get_or_create(token="0", defaults={"name": "Pagat"})

        def payment(token, related_invoice, payer_dni):
            return Payment.objects.create(
                token=token,
                invoice=related_invoice,
                contract=cls.contract,
                payment_type_token="CASH",
                status=paid,
                amount=Decimal("40.00"),
                payment_date=date(2026, 1, 20),
                payer_token_final=payer_dni,
            )

        cls.payment = payment("PAY-DOC", cls.invoice, None)
        cls.historic_payment = payment("PAY-HIST", cls.invoice, HISTORIC_DNI)

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(_ov_user(self.user))
        for target, value in (
            ("ov.views.generate_report_invoice_pdf", lambda *a, **k: (None, None, BytesIO(b"%PDF"))),
            (
                "billing.utils.payment_proof_service.render_payment_proof_pdf",
                lambda *a, **k: (BytesIO(b"%PDF"), "justificant.pdf"),
            ),
        ):
            patcher = patch(target, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def request(self, method, url, body=None, document=None, fmt="json"):
        cache.clear()
        extra = {} if document is None else {"HTTP_X_OV_DOCUMENT": document}
        if method == "get":
            return self.client.get(url, **extra)
        return self.client.post(url, body, format=fmt, **extra)

    @staticmethod
    def url(name, kwargs=None, **query):
        url = reverse(name, kwargs=kwargs)
        if query:
            url += "?" + "&".join(f"{k}={v}" for k, v in query.items())
        return url

    def cases(self, token=TOKEN, invoice="INV-DOC", nic=NIC, payment="PAY-DOC"):
        """Totes les rutes protegides: ``(nom, mètode) -> (url, cos, codi si es permet)``.

        Amb ``token=MISSING`` (i la resta) dona la petició d'un recurs inexistent.
        """
        url = self.url
        by_contract = {"contract_token": token}
        by_invoice = {"contract_token": token, "invoice_token": invoice}
        reading = self.reading.pk
        procedure = {"contract_token": token}
        return {
            ("contract-ov", "get"): (url("contract-ov", **by_contract), None, 200),
            ("contract-detail-by-token-ov", "get"): (
                url("contract-detail-by-token-ov", {"token": token}), None, 200,
            ),
            ("contract-by-nic-ov", "get"): (url("contract-by-nic-ov", {"nic": nic}), None, 200),
            ("billing-data-ov", "get"): (url("billing-data-ov", **by_contract), None, 200),
            ("billing-data-ov", "post"): (
                url("billing-data-ov", **by_contract), {"paper_invoice": True}, 200,
            ),
            ("update-iban-ov", "post"): (
                url("update-iban-ov", **by_contract),
                {
                    "iban": NEW_IBAN,
                    "nif": HOLDER_DNI,
                    "iban_holder_name": "Persona Titular",
                    "iban_holder_dni": HOLDER_DNI,
                },
                200,
            ),
            ("contact-data-ov", "get"): (url("contact-data-ov", **by_contract), None, 200),
            ("invoices-ov", "get"): (url("invoices-ov", **by_contract), None, 200),
            ("batch-invoice-download-ov", "post"): (
                url("batch-invoice-download-ov", **by_contract),
                {"invoice_tokens": [invoice]},
                200,
            ),
            ("invoice-ov", "get"): (url("invoice-ov", **by_invoice), None, 200),
            ("invoice-detail-by-token-ov", "get"): (
                url("invoice-detail-by-token-ov", {"token": invoice}), None, 200,
            ),
            ("unpayed-invoices-ov", "get"): (
                url("unpayed-invoices-ov", statuses="3", **by_contract), None, 200,
            ),
            ("billed-consumptions-ov", "get"): (
                url("billed-consumptions-ov", **by_contract), None, 200,
            ),
            ("invoice-pdf-ov", "get"): (url("invoice-pdf-ov", **by_invoice), None, 200),
            ("payment-receipt-ov", "get"): (
                url("payment-receipt-ov", payment_token=payment, dni=HOLDER_DNI, **by_contract),
                None,
                200,
            ),
            ("consumptions-ov", "get"): (url("consumptions-ov", **by_contract), None, 200),
            ("consumption-download-ov", "get"): (
                url("consumption-download-ov", {"id": reading}, **by_contract), None, 200,
            ),
            ("consumptions-download-ov", "post"): (
                url("consumptions-download-ov"), {"contract_token": token, "format": "csv"}, 200,
            ),
            ("billing-periods-ov", "get"): (url("billing-periods-ov", **by_contract), None, 200),
            ("meter-detail-by-token-ov", "get"): (
                url("meter-detail-by-token-ov", {"token": token}), None, 200,
            ),
            # Sense mandat arxivat: permès vol dir «SEPA document not found»
            ("sepa-signed-ov", "get"): (url("sepa-signed-ov", procedure), None, 404),
            ("cancel-direct-debit-ov", "post"): (
                url("cancel-direct-debit-ov", procedure),
                {"period": "2026-1T", "role": "TITULAR"},
                200,
            ),
        }

    def missing_cases(self):
        return self.cases(token=MISSING, invoice=MISSING, nic=MISSING_NIC, payment=MISSING)

    def allowed(self, case, document):
        """Executa una petició i en desfà els canvis."""
        (_, method), (url, body, _) = case
        with transaction.atomic():
            response = self.request(method, url, body, document)
            transaction.set_rollback(True)
        return response

    @staticmethod
    def signature(response):
        content = (
            b"".join(response.streaming_content) if response.streaming else response.content
        )
        return response.status_code, content

    def snapshot(self):
        payment = GeneralPayment.objects.get(pk=self.payment_method.pk)
        return (
            (payment.type_id, payment.IBAN_id, payment.mandate_id),
            Contract.objects.get(pk=self.contract.pk).payment_id,
            GeneralPayment.objects.count(),
            PersonBank.objects.count(),
            PersonContact.objects.count(),
            ContractLog.objects.count(),
            ContractObservation.objects.count(),
            list(Invoice.objects.order_by("pk").values_list("payment_type_id", flat=True)),
        )


class RouteCoverageTests(DocumentCheckTestCase):
    def test_every_route_is_classified(self):
        protected = {name for name, _ in self.cases()}
        names = {pattern.name for pattern in urlpatterns}
        self.assertEqual(len(names), len(urlpatterns))
        self.assertEqual(protected & EXEMPT, set())
        self.assertEqual(protected | EXEMPT, names, "Ruta d'ov/urls.py sense classificar")

    def test_every_method_of_a_protected_route_is_covered(self):
        cases = self.cases()
        for pattern in urlpatterns:
            if pattern.name in EXEMPT:
                continue
            view = pattern.callback.view_class
            implemented = {
                m for m in ("get", "post", "put", "patch", "delete") if hasattr(view, m)
            }
            covered = {method for name, method in cases if name == pattern.name}
            self.assertEqual(implemented, covered, pattern.name)


@override_settings(
    OV_DOCUMENT_CHECK_MODE="true", OV_SHARED_SECRET=SIGNING_SECRET, OV_SECURITY_MODE="false"
)
class StrictModeTests(DocumentCheckTestCase):
    def test_holder_and_payer_are_allowed_on_every_route(self):
        for dni in (HOLDER_DNI, ACCOUNT_DNI, PAYER_DNI):
            for key, case in self.cases().items():
                with self.subTest(route=key, dni=dni):
                    response = self.allowed((key, case), document_hash(dni))
                    self.assertEqual(response.status_code, case[2], getattr(response, "data", None))
                    if key[0] == "sepa-signed-ov":
                        self.assertEqual(response.data["error"], "SEPA document not found")

    def test_rejection_equals_missing_token_on_every_route(self):
        bad = {
            "sense capçalera": None,
            "d'una altra persona": document_hash(OTHER_DNI),
            "amb un altre secret": document_hash(HOLDER_DNI, "un altre"),
            "buida": "",
            "curta": "abc",
            "no hexadecimal": "z" * 64,
            "no ASCII": "é" * 64,
            "amb salt de línia": document_hash(HOLDER_DNI) + "\n",
            "del DNI buit": document_hash(""),
        }
        before = self.snapshot()
        missing = self.missing_cases()
        for key, (url, body, _) in self.cases().items():
            method = key[1]
            missing_url, missing_body, _ = missing[key]
            expected = self.signature(
                self.request(method, missing_url, missing_body, document_hash(HOLDER_DNI))
            )
            self.assertIn(expected[0], (400, 404), key)
            for name, document in bad.items():
                with self.subTest(route=key, document=name):
                    response = self.request(method, url, body, document)
                    self.assertEqual(self.signature(response), expected)
        self.assertEqual(self.snapshot(), before)

    def test_invalid_input_does_not_reveal_the_contract(self):
        """Cossos i paràmetres incorrectes: el rebuig va abans de qualsevol validació."""
        url = self.url
        requests = [
            ("post", "billing-data-ov", None, {}, {}, "json"),
            ("post", "update-iban-ov", None, {}, {}, "json"),
            ("post", "update-iban-ov", None, {}, "{no-json", None),
            ("post", "cancel-direct-debit-ov", "path", {}, {}, "json"),
            ("post", "cancel-direct-debit-ov", "path", {}, "{no-json", None),
            ("post", "batch-invoice-download-ov", None, {}, {}, "json"),
            ("post", "batch-invoice-download-ov", None, {}, "{no-json", None),
            ("post", "batch-invoice-download-ov", None, {}, {"invoice_tokens": [MISSING]}, "json"),
            ("get", "unpayed-invoices-ov", None, {}, None, "json"),
            ("get", "unpayed-invoices-ov", None, {"statuses": "no-existeix"}, None, "json"),
            ("get", "invoices-ov", None, {"date_from": "x"}, None, "json"),
            ("get", "consumptions-ov", None, {"date_from": "x"}, None, "json"),
            ("get", "consumptions-ov", None, {"page": "999"}, None, "json"),
        ]
        before = self.snapshot()
        for method, name, where, query, body, fmt in requests:
            responses = []
            for token, document in ((MISSING, document_hash(HOLDER_DNI)), (TOKEN, "0" * 64)):
                if where == "path":
                    target = url(name, {"contract_token": token}, **query)
                else:
                    target = url(name, contract_token=token, **query)
                cache.clear()
                extra = {"HTTP_X_OV_DOCUMENT": document}
                if fmt is None:
                    response = self.client.post(
                        target, body, content_type="application/json", **extra
                    )
                else:
                    response = self.request(method, target, body, document, fmt)
                responses.append(self.signature(response))
            with self.subTest(route=name, query=query, body=body):
                self.assertEqual(responses[0], responses[1])
        self.assertEqual(self.snapshot(), before)

    def test_blocked_and_empty_candidates_never_match(self):
        url = self.url("contract-ov", contract_token=TOKEN)
        for value in (BLOCKED_DNI, f"{BLOCKED_DNI[:2]}.{BLOCKED_DNI[2:].lower()}", "", " - . "):
            Person.objects.filter(pk=self.holder.pk).update(token=value)
            PersonBank.objects.filter(pk=self.bank.pk).update(dni=value)
            Person.objects.filter(pk=self.bank.person_id).update(token=value)
            with self.subTest(value=value):
                response = self.request("get", url, document=document_hash(value))
                self.assertEqual(response.status_code, 404)

    def test_null_candidates_do_not_hide_the_valid_ones(self):
        url = self.url("contract-ov", contract_token=TOKEN)
        PersonBank.objects.filter(pk=self.bank.pk).update(dni=None)
        holder_dni = Person.objects.get(pk=self.holder.pk).token
        response = self.request("get", url, document=document_hash(holder_dni))
        self.assertEqual(response.status_code, 200)

        payer_dni = Person.objects.get(pk=self.bank.person_id).token
        Person.objects.filter(pk=self.holder.pk).update(token=None)
        response = self.request("get", url, document=document_hash(payer_dni))
        self.assertEqual(response.status_code, 200)

    def test_stored_dni_is_normalized_and_hash_accepts_uppercase(self):
        Person.objects.filter(pk=self.holder.pk).update(token="doc.titu-lar")
        url = self.url("contract-ov", contract_token=TOKEN)
        document = document_hash(HOLDER_DNI)
        for value in (document, document.upper()):
            self.assertEqual(self.request("get", url, document=value).status_code, 200)

    def test_previous_secret_is_accepted_and_no_secret_rejects(self):
        url = self.url("contract-ov", contract_token=TOKEN)
        document = document_hash(HOLDER_DNI)
        with override_settings(OV_SHARED_SECRET="nou", OV_SHARED_SECRET_PREVIOUS=SIGNING_SECRET):
            self.assertEqual(self.request("get", url, document=document).status_code, 200)
        with override_settings(OV_SHARED_SECRET="", OV_SHARED_SECRET_PREVIOUS=""):
            with self.assertLogs("ov.document", "ERROR"):
                response = self.request("get", url, document=document_hash(HOLDER_DNI, ""))
            self.assertEqual(response.status_code, 404)

    def test_historic_dni_only_opens_its_invoices_and_payments(self):
        document = document_hash(HISTORIC_DNI)
        allowed = self.cases(invoice="INV-HIST")
        del allowed[("payment-receipt-ov", "get")]
        invoice_routes = {
            "invoice-ov",
            "invoice-detail-by-token-ov",
            "invoice-pdf-ov",
            "batch-invoice-download-ov",
        }
        for key, case in allowed.items():
            with self.subTest(route=key):
                response = self.allowed((key, case), document)
                if key[0] in invoice_routes:
                    self.assertEqual(response.status_code, 200)
                elif key[0] == "sepa-signed-ov":
                    self.assertEqual(response.data["error"], "Contract not found")
                else:
                    self.assertIn(response.status_code, (400, 404))
        # Una factura sense aquest DNI congelat continua tancada
        for key, case in self.cases(invoice="INV-DOC").items():
            if key[0] in invoice_routes:
                with self.subTest(route=key, invoice="INV-DOC"):
                    self.assertIn(self.allowed((key, case), document).status_code, (400, 404))

    def _consumption_requests(self, dni, reading):
        """Les tres rutes de consums, amb el filtre `dni` (``None``: sense)."""
        query = {"contract_token": TOKEN}
        body = {"contract_token": TOKEN, "format": "csv"}
        if dni is not None:
            query["dni"] = body["dni"] = dni
        return (
            ("get", self.url("consumptions-ov", **query), None),
            (
                "get",
                self.url("consumption-download-ov", {"id": reading.pk}, format="csv", **query),
                None,
            ),
            ("post", self.url("consumptions-download-ov"), body),
        )

    def _historic_reading(self):
        """Lectura facturada a l'antic titular, amb un altre antic pagador."""
        reading = Reading.objects.create(
            meter=self.reading.meter,
            contract=self.contract,
            reading_date=date(2025, 1, 10),
            reading_value=50,
            real_consumption=5,
        )
        self.historic_invoice.readings.add(reading)
        Invoice.objects.filter(pk=self.historic_invoice.pk).update(
            payer_token_final="DOCANTICPAGADOR"
        )
        return reading

    def test_historic_dni_reads_its_own_consumptions(self):
        reading = self._historic_reading()
        for dni, filtered in (
            (HISTORIC_DNI, HISTORIC_DNI),
            (HISTORIC_DNI, "doc-histor.ic"),
            ("DOCANTICPAGADOR", "DOCANTICPAGADOR"),
        ):
            listing, one, many = self._consumption_requests(filtered, reading)
            with self.subTest(dni=filtered):
                response = self.request(*listing, document=document_hash(dni))
                self.assertEqual(response.status_code, 200)
                self.assertEqual([r["id"] for r in response.data["results"]], [reading.pk])
                for method, url, body in (one, many):
                    status, content = self.signature(
                        self.request(method, url, body, document_hash(dni))
                    )
                    self.assertEqual(status, 200, content)
                    rows = content.decode().strip().splitlines()[1:]
                    self.assertEqual([row.split(",")[0] for row in rows], [str(reading.pk)])
        # La lectura d'un altre període continua tancada
        _, one, _ = self._consumption_requests(HISTORIC_DNI, self.reading)
        response = self.request(*one, document=document_hash(HISTORIC_DNI))
        self.assertEqual(response.status_code, 404)

    def test_historic_dni_filter_requires_its_own_document(self):
        reading = self._historic_reading()
        for label, dni, filtered in (
            ("hash d'un altre DNI", OTHER_DNI, HISTORIC_DNI),
            ("hash d'un altre de la mateixa factura", "DOCANTICPAGADOR", HISTORIC_DNI),
            ("filtre d'un altre DNI", HISTORIC_DNI, "DOCANTICPAGADOR"),
            ("sense filtre", HISTORIC_DNI, None),
            ("filtre buit", HISTORIC_DNI, " - "),
            ("DNI que no és en cap factura", OTHER_DNI, OTHER_DNI),
        ):
            for method, url, body in self._consumption_requests(filtered, reading):
                with self.subTest(label, route=url):
                    response = self.request(method, url, body, document_hash(dni))
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(response.data, {"error": "Contract not found"})

    def test_payment_receipt_accepts_the_frozen_payer_of_that_payment(self):
        document = document_hash(HISTORIC_DNI)
        for payment, expected in (("PAY-HIST", 200), ("PAY-DOC", 404)):
            url = self.url(
                "payment-receipt-ov",
                contract_token=TOKEN,
                payment_token=payment,
                dni=HOLDER_DNI,
            )
            with self.subTest(payment=payment):
                response = self.request("get", url, document=document)
                self.assertEqual(response.status_code, expected)

    def test_payment_receipt_keeps_the_dni_check(self):
        url = self.url(
            "payment-receipt-ov", contract_token=TOKEN, payment_token="PAY-DOC", dni=OTHER_DNI
        )
        response = self.request("get", url, document=document_hash(HOLDER_DNI))
        self.assertEqual(response.status_code, 404)

    def test_batch_requires_the_historic_dni_in_every_invoice(self):
        url = self.url("batch-invoice-download-ov", contract_token=TOKEN)
        response = self.request(
            "post", url, {"invoice_tokens": ["INV-HIST", "INV-DOC"]}, document_hash(HISTORIC_DNI)
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Contract not found"})

    def test_invoice_without_contract(self):
        for token, document, expected in (
            ("INV-ORPHAN", document_hash(HISTORIC_DNI), 200),
            ("INV-ORPHAN", document_hash(HOLDER_DNI), 404),
            ("INV-ORPHAN-EMPTY", document_hash(""), 404),
        ):
            url = self.url("invoice-detail-by-token-ov", {"token": token})
            with self.subTest(token=token, expected=expected):
                response = self.request("get", url, document=document)
                self.assertEqual(response.status_code, expected)

    def test_actions_write_when_allowed(self):
        before = self.snapshot()
        url, body, _ = self.cases()[("cancel-direct-debit-ov", "post")]
        response = self.request("post", url, body, document_hash(PAYER_DNI))
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(self.snapshot(), before)

    def test_logs_carry_no_dni_nor_hash(self):
        url = self.url("contract-ov", contract_token=TOKEN)
        document = document_hash(HOLDER_DNI)
        with self.assertLogs("ov.document", "INFO") as logs:
            self.request("get", url, document=document)
            self.request("get", url, document="0" * 64)
        self.assertEqual(
            [r.getMessage() for r in logs.records],
            ["ov.document: ok", "ov.document: rejected"],
        )


@override_settings(OV_SHARED_SECRET=SIGNING_SECRET, OV_SECURITY_MODE="false")
class PermissiveModeTests(DocumentCheckTestCase):
    @override_settings(OV_DOCUMENT_CHECK_MODE="false")
    def test_false_changes_nothing(self):
        with self.assertNoLogs("ov.document"):
            for document in (None, "0" * 64, "é"):
                for key, case in self.cases().items():
                    with self.subTest(route=key, document=document):
                        self.assertEqual(self.allowed((key, case), document).status_code, case[2])

    @override_settings(OV_DOCUMENT_CHECK_MODE="debug")
    def test_debug_logs_but_never_blocks(self):
        for document in (None, "0" * 64, "é" * 64):
            for key, case in self.cases().items():
                with self.subTest(route=key, document=document):
                    with self.assertLogs("ov.document", "WARNING") as logs:
                        response = self.allowed((key, case), document)
                    self.assertEqual(response.status_code, case[2])
                    output = " ".join(logs.output)
                    for secret_value in (
                        HOLDER_DNI,
                        SIGNING_SECRET,
                        TOKEN,
                        NIC,
                        "000000",
                        document_hash(HOLDER_DNI)[:6],
                    ):
                        self.assertNotIn(secret_value, output)

    @override_settings(OV_DOCUMENT_CHECK_MODE="false")
    def test_false_does_not_even_load_the_contract(self):
        invoice = Invoice.objects.get(pk=self.invoice.pk)
        with self.assertNumQueries(0):
            self.assertTrue(document_allowed(None, lambda: invoice.contract, [(invoice,)]))

    def test_debug_answers_like_false_to_a_malformed_body(self):
        url = self.url("batch-invoice-download-ov", contract_token=TOKEN)
        responses = []
        for mode in ("false", "debug"):
            cache.clear()
            with override_settings(OV_DOCUMENT_CHECK_MODE=mode):
                response = self.client.post(
                    url, "{no-json", content_type="application/json",
                    HTTP_X_OV_DOCUMENT="0" * 64,
                )
            responses.append(self.signature(response))
        self.assertEqual(responses[0], responses[1])

    @override_settings(OV_DOCUMENT_CHECK_MODE="debug")
    def test_debug_logs_ok(self):
        url = self.url("contract-ov", contract_token=TOKEN)
        with self.assertLogs("ov.document", "INFO") as logs:
            self.request("get", url, document=document_hash(HOLDER_DNI))
        self.assertIn("OK", logs.output[0])


class DocumentSigningClient(SignedAPIClient):
    """Signa amb el format nou quan la petició porta X-OV-Document."""

    def generic(self, method, path, *args, **extra):
        document = extra.get("HTTP_X_OV_DOCUMENT")
        if document is not None:
            ts = int(time.time())
            signature = compute_signature(
                SIGNING_SECRET, method, path.split("?", 1)[0], SIGNING_CLIENT, ts, document
            )
            extra.setdefault("HTTP_X_OV_CLIENT", SIGNING_CLIENT)
            extra.setdefault("HTTP_X_OV_SIGNATURE", f"{ts}.{signature}")
        return super().generic(method, path, *args, **extra)


@override_settings(
    OV_SECURITY_MODE="true", OV_DOCUMENT_CHECK_MODE="true", OV_SHARED_SECRET=SIGNING_SECRET
)
class BothChecksTests(SignedOVMixin, DocumentCheckTestCase):
    """Signatura i document estrictes alhora."""

    def setUp(self):
        super().setUp()
        self.client = DocumentSigningClient()
        self.client.force_authenticate(_ov_user(self.user))

    def test_every_route_with_new_signature(self):
        for key, case in self.cases().items():
            with self.subTest(route=key):
                response = self.allowed((key, case), document_hash(HOLDER_DNI))
                self.assertEqual(response.status_code, case[2])

    def test_old_signature(self):
        url = self.url("contract-ov", contract_token=TOKEN)
        old = SignedAPIClient()
        old.force_authenticate(self.user)
        response = old.get(url, HTTP_X_OV_DOCUMENT=document_hash(HOLDER_DNI))
        self.assertEqual(response.status_code, 403)
        response = old.get(url)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data, {"error": "Contract not found"})


@override_settings(OV_SECURITY_MODE="true", OV_SHARED_SECRET=SIGNING_SECRET)
class DocumentSignatureTests(TestCase):
    """X-OV-Signature cobrint X-OV-Document."""

    DOCUMENT = "a" * 64

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(
            _ov_user(User.objects.create_user(username="ov-document-sig", password="x"))
        )
        self.url = reverse("contract-statuses-dictionary-ov")

    def status(self, signed_document, header):
        ts = int(time.time())
        signature = compute_signature(
            SIGNING_SECRET, "GET", self.url, SIGNING_CLIENT, ts, signed_document
        )
        headers = {
            "HTTP_X_OV_CLIENT": SIGNING_CLIENT,
            "HTTP_X_OV_SIGNATURE": f"{ts}.{signature}",
        }
        if header is not None:
            headers["HTTP_X_OV_DOCUMENT"] = header
        cache.clear()
        return self.client.get(self.url, **headers).status_code

    def test_accepted_formats_by_mode(self):
        doc = self.DOCUMENT
        for mode, old_with_header in (("false", 200), ("debug", 200), ("true", 403)):
            with self.subTest(mode=mode), override_settings(OV_DOCUMENT_CHECK_MODE=mode):
                self.assertEqual(self.status(None, None), 200)
                self.assertEqual(self.status(doc, doc), 200)
                self.assertEqual(self.status(None, doc), old_with_header)
                # Capçalera canviada o treta després de signar
                self.assertEqual(self.status(doc, "b" * 64), 403)
                self.assertEqual(self.status(doc, None), 403)

    def test_debug_warns_when_the_signature_does_not_cover_the_document(self):
        doc = self.DOCUMENT
        with override_settings(OV_DOCUMENT_CHECK_MODE="debug"):
            with self.assertLogs("ov.signature", "WARNING") as logs:
                self.assertEqual(self.status(None, doc), 200)
            output = " ".join(logs.output)
            self.assertIn("format antic", output)
            self.assertNotIn(doc[:6], output)
            self.assertNotIn(SIGNING_SECRET, output)
            with self.assertNoLogs("ov.signature", "WARNING"):
                self.status(doc, doc)
                self.status(None, None)
        for mode in ("false", "true"):
            with override_settings(OV_DOCUMENT_CHECK_MODE=mode), self.assertLogs(
                "ov.signature", "INFO"
            ) as logs:
                self.status(None, doc)
            self.assertNotIn("format antic", " ".join(logs.output))

    def test_message_format(self):
        expected = hmac.new(
            b"s", b"GET\n/ov/x/\nc\n1\nvalor", hashlib.sha256
        ).hexdigest()
        self.assertEqual(compute_signature("s", "get", "/ov/x/", "c", 1, "valor"), expected)
