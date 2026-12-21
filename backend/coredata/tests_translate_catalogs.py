import importlib
import json

from django.conf import settings
from django.test import TestCase, override_settings

from billing.models import InvoiceWarning
from contract.models import BailStatus

script = importlib.import_module("coredata.opscripts.0009_translate_catalogs_to_spanish")


class TranslateCatalogsToSpanishTests(TestCase):
    def setUp(self):
        InvoiceWarning.objects.update_or_create(
            token="pending_termination",
            defaults={"name": "Contracte amb baixa pendent", "description": "desc ca", "color": "#ef4444"},
        )
        InvoiceWarning.objects.update_or_create(
            token="terminated_contract",
            defaults={"name": "Nom canviat per l'usuari", "color": "#ef4444"},
        )
        BailStatus.objects.update_or_create(token="-1", defaults={"name": "Cancelled", "color": "red"})

    @override_settings(LANGUAGE="es")
    def test_translates_untouched_rows_only(self):
        script.run()
        self.assertEqual(
            InvoiceWarning.objects.get(token="pending_termination").name, "Contrato con baja pendiente"
        )
        self.assertEqual(
            InvoiceWarning.objects.get(token="terminated_contract").name, "Nom canviat per l'usuari"
        )
        self.assertEqual(BailStatus.objects.get(token="-1").name, "Cancelado")

    @override_settings(LANGUAGE="es")
    def test_is_idempotent(self):
        script.run()
        script.run()
        self.assertEqual(
            InvoiceWarning.objects.get(token="pending_termination").name, "Contrato con baja pendiente"
        )

    @override_settings(LANGUAGE="ca")
    def test_does_nothing_in_catalan(self):
        script.run()
        self.assertEqual(
            InvoiceWarning.objects.get(token="pending_termination").name, "Contracte amb baixa pendent"
        )
        self.assertEqual(BailStatus.objects.get(token="-1").name, "Cancelled")

    def test_fixtures_have_bail_status_cancelled(self):
        for language in ("ca", "es"):
            path = settings.BASE_DIR / "initial_data" / language / "contract.BailStatus.json"
            with open(path, encoding="utf-8") as fixture_file:
                tokens = [entry["fields"]["token"] for entry in json.load(fixture_file)]
            self.assertIn("-1", tokens)
