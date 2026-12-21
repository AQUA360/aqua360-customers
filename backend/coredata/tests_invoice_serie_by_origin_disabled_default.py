import importlib

from django.apps import apps
from django.test import TestCase

from coredata.models import ConfigProject

TOKEN = 'invoice_serie_by_origin_disabled'
migration = importlib.import_module('coredata.migrations.0172_invoice_serie_by_origin_disabled_default')


class TestInvoiceSerieByOriginDisabledDefault(TestCase):
    def test_crea_el_token_a_false_si_no_existeix(self):
        ConfigProject.objects.filter(token=TOKEN).delete()
        migration.create_default(apps, None)
        self.assertEqual(ConfigProject.objects.get(token=TOKEN).value, 'false')

    def test_no_toca_el_valor_si_ja_existeix(self):
        ConfigProject.objects.update_or_create(token=TOKEN, defaults={'value': 'true'})
        migration.create_default(apps, None)
        self.assertEqual(ConfigProject.objects.get(token=TOKEN).value, 'true')
        self.assertEqual(ConfigProject.objects.filter(token=TOKEN).count(), 1)
