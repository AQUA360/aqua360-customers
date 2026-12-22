import json
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from billing.models import InvoiceStatus
from coredata.models import ConfigProject
from watchdog.config_project_fixture import load_config_project_fixture_entries
from watchdog.services import DataIntegrityService
from watchdog.status_config import STATUS_CONFIG, check_status_config, status_config_keys

ALL_KEYS = [key for prefix in STATUS_CONFIG for key in status_config_keys(prefix)]


def clear_status_config():
    # Les migracions de dades ja creen algunes claus i estats: es parteix de zero
    ConfigProject.objects.filter(token__in=ALL_KEYS).delete()
    for model, _names in STATUS_CONFIG.values():
        model.objects.all().delete()


class StatusConfigTests(TestCase):
    def setUp(self):
        clear_status_config()
        for prefix, (model, names) in STATUS_CONFIG.items():
            for index, key in enumerate(status_config_keys(prefix)):
                model.objects.create(token=str(index), name=names[index])
                ConfigProject.objects.create(token=key, value=str(index))

    def _set_value(self, key, value):
        ConfigProject.objects.filter(token=key).update(value=value)

    def test_map_has_all_keys(self):
        self.assertEqual(len(ALL_KEYS), 25)

    def test_complete_configuration(self):
        with self.assertNumQueries(5):
            self.assertEqual(check_status_config(), [])
        out = StringIO()
        call_command("check_status_config", stdout=out)
        self.assertIn("OK", out.getvalue())

    def test_missing_key(self):
        ConfigProject.objects.filter(token="payment_status_paid_token").delete()
        self.assertEqual(check_status_config(), ["Falta el ConfigProject 'payment_status_paid_token'"])

    def test_repeated_key_checks_every_value(self):
        ConfigProject.objects.create(token="payment_status_paid_token", value="99")
        self.assertEqual(
            check_status_config(),
            [
                "ConfigProject 'payment_status_paid_token' repetit (2 files)",
                "ConfigProject 'payment_status_paid_token': no existeix cap PaymentStatus amb token '99'",
            ],
        )

    def test_empty_value(self):
        for value in ("", "   ", None):
            with self.subTest(value=value):
                self._set_value("joined_payment_status_paid_token", value)
                self.assertEqual(
                    check_status_config(),
                    ["ConfigProject 'joined_payment_status_paid_token' té el valor buit"],
                )

    def test_unknown_status(self):
        self._set_value("commitment_deposit_status_paid_token", "99")
        self.assertEqual(
            check_status_config(),
            ["ConfigProject 'commitment_deposit_status_paid_token': no existeix cap CommitmentDepositStatus amb token '99'"],
        )

    def test_repeated_status(self):
        model = STATUS_CONFIG["payment_commitment_status"][0]
        model.objects.create(token="0", name="Duplicat")
        self.assertEqual(
            check_status_config(),
            ["ConfigProject 'payment_commitment_status_pending_token': hi ha 2 PaymentCommitmentStatus amb token '0'"],
        )

    def test_repeated_status_without_key_is_ignored(self):
        model = STATUS_CONFIG["payment_status"][0]
        model.objects.create(token="99", name="Extra")
        model.objects.create(token="99", name="Extra")
        self.assertEqual(check_status_config(), [])

    def test_command_fails_and_does_not_write(self):
        ConfigProject.objects.filter(token="payment_status_sent_token").delete()
        out = StringIO()
        with CaptureQueriesContext(connection) as queries:
            with self.assertRaises(CommandError):
                call_command("check_status_config", stdout=out)
        self.assertIn("payment_status_sent_token", out.getvalue())
        self.assertTrue(queries.captured_queries)
        for query in queries.captured_queries:
            self.assertTrue(query["sql"].startswith("SELECT"), query["sql"])

    def test_watchdog_includes_the_check(self):
        ConfigProject.objects.filter(token="payment_status_sent_token").delete()
        service = DataIntegrityService()
        # La resta de comprovacions necessiten tota la configuració del projecte
        others = [
            name for name in dir(service)
            if name.startswith("check_") and name != "check_status_config_tokens"
        ]
        with patch.multiple(service, **{name: lambda: [] for name in others}):
            results = service.run_all_checks()
        self.assertEqual(
            results["Configuració d'estats de pagaments i compromisos"],
            ["Falta el ConfigProject 'payment_status_sent_token'"],
        )

    def test_sniff_finishes_with_missing_key(self):
        ConfigProject.objects.filter(token="payment_status_paid_token").delete()
        out = StringIO()
        call_command("watchdog", "sniff", "--json", stdout=out)
        results = json.loads(out.getvalue())
        self.assertEqual(
            results["Configuració d'estats de pagaments i compromisos"],
            ["Falta el ConfigProject 'payment_status_paid_token'"],
        )

    def test_checks_report_repeated_key_or_status(self):
        service = DataIntegrityService()
        checks = (
            service.check_all_confirmed_invoices_with_paid_payments,
            service.check_payments_without_movements,
            service.check_invoices_with_inconsistent_status,
        )
        # Claus d'estat de factura que també llegeixen aquestes comprovacions
        for name in ("confirmed", "paid", "cancelled", "payoff"):
            ConfigProject.objects.update_or_create(
                token=f"invoice_status_{name}_token", defaults={"value": name}
            )
            InvoiceStatus.objects.create(token=name, name=name)

        ConfigProject.objects.create(token="payment_status_paid_token", value="0")
        for check in checks:
            with self.subTest(repeated="key", check=check.__name__):
                self.assertTrue(check()[0].startswith("Error de configuració: "))

        ConfigProject.objects.filter(token="payment_status_paid_token").delete()
        ConfigProject.objects.create(token="payment_status_paid_token", value="0")
        STATUS_CONFIG["payment_status"][0].objects.create(token="0", name="Duplicat")
        # La de pagaments sense moviments filtra per token: un estat repetit no la fa petar
        for check in (checks[0], checks[2]):
            with self.subTest(repeated="status", check=check.__name__):
                self.assertTrue(check()[0].startswith("Error de configuració: "))


class StatusConfigInitialDataTests(TestCase):
    """Les dades inicials d'una instal·lació nova han de complir el mapa."""

    def test_initial_data(self):
        for language in ("ca", "es"):
            with self.subTest(language=language):
                clear_status_config()
                base = Path(settings.BASE_DIR) / "initial_data" / language
                for model, _names in STATUS_CONFIG.values():
                    rows = json.loads((base / f"billing.{model.__name__}.json").read_text(encoding="utf-8"))
                    model.objects.bulk_create(
                        model(token=row["fields"]["token"], name=row["fields"]["name"]) for row in rows
                    )
                entries = load_config_project_fixture_entries(
                    fixture_path=base / "config_project" / "local" / "ConfigProject.json"
                )
                ConfigProject.objects.bulk_create(
                    ConfigProject(token=entry["token"], value=entry["value"])
                    for entry in entries
                    if entry["token"] in ALL_KEYS
                )
                self.assertEqual(check_status_config(), [])
