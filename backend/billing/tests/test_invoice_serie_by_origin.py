from datetime import date
from decimal import Decimal
from unittest import mock

from django.test import TestCase

from billing.filter.invoice_filter import InvoiceFilter
from billing.models import Invoice, InvoiceSequence, InvoiceSerie, InvoiceStatus, PaymentStatus
from billing.utils.confirm_invoice_service import confirm_invoice
from billing.utils.invoice_serie_origin import get_bail_origin, get_serie_for_origin, is_serie_by_origin_disabled
from billing.utils.payment_service import disconnect_payment_signals, reconnect_payment_signals
from contract.models import PaymentType
from coredata.models import ConfigProject
from pricing.models import ProductOrigin
from pricing.serializers.value_objects_serializer import ProductOriginSerializer

TODAY = date(2026, 12, 2)


@mock.patch('billing.utils.confirm_invoice_service.timezone.localdate', return_value=TODAY)
@mock.patch('integrations.outbound.webhooks.events.emit_invoice_issued')
@mock.patch('billing.views.invoice_pdf_view.generate_report_invoice_pdf')
@mock.patch('billing.utils.invoice_service.check_piggy_bank', return_value=0)
class TestInvoiceSerieByOrigin(TestCase):
    """La sèrie (i el comptador) d'una factura pot dependre del seu origen."""

    def setUp(self):
        disconnect_payment_signals()
        self.addCleanup(reconnect_payment_signals)
        config = {
            'invoice_status_confirmed_token': '2', 'invoice_status_payoff_token': '0P',
            'invoice_status_pending_token': '1', 'invoice_status_paid_token': '0',
            'invoice_status_cancelled_token': '-6', 'status_payoff': '0P',
            'direct_debit_token': 'DIRECT_DEBIT', 'payment_status_pending_token': '1',
            'payment_status_paid_token': '0', 'payment_status_cancelled_token': '-6',
            'token_ordinary_invoice_serie': 'FC', 'token_returned_invoice_serie': 'FR',
            'token_refactored_invoice_serie': 'FRF', 'invoice_type_invoice_token': 'F',
        }
        for token, value in config.items():
            ConfigProject.objects.create(token=token, value=value)
        for token in ('2', '0P', '1', '0'):
            InvoiceStatus.objects.create(token=token, name=token)
        for token in ('1', '0'):
            PaymentStatus.objects.create(token=token, name=token)
        InvoiceSerie.objects.create(token='FC', name='Ordinària')
        InvoiceSerie.objects.create(token='FR', name='Retornada')
        self.fdf = InvoiceSerie.objects.create(token='FDF', name='Devolució fiança')
        PaymentType.objects.create(token='BALANCE', name='Saldo')
        self.confirmed = InvoiceStatus.objects.get(token='2')
        self.bail_origin = ProductOrigin.objects.create(
            token='fianca', name='Fiança', invoice_serie=self.fdf)
        self.other_origin = ProductOrigin.objects.create(token='altres', name='Altres')

    def _invoice(self, token, origin, **extra):
        return Invoice.objects.create(
            token=token, status=self.confirmed, issue_date=date(2026, 10, 15),
            due_date=date(2027, 1, 15), total_final=Decimal('10.00'),
            left_to_pay=Decimal('10.00'), payment_type_token_final='BANK_TRANSFER',
            type_final='F', origin=origin, **extra,
        )

    def test_origen_amb_serie_numera_amb_la_seva_serie_i_comptador(self, *mocks):
        first = self._invoice('F-1', self.bail_origin)
        second = self._invoice('F-2', self.bail_origin)
        ordinary = self._invoice('F-3', self.other_origin)
        for invoice in (first, second, ordinary):
            confirm_invoice(invoice)
            invoice.refresh_from_db()

        self.assertEqual(first.serie_final, 'FDF/202612/000001')
        self.assertEqual(second.serie_final, 'FDF/202612/000002')
        self.assertEqual(first.serie_token_final, 'FDF')
        self.assertEqual(first.serie, self.fdf)
        # Les ordinàries tenen el seu propi comptador.
        self.assertEqual(ordinary.serie_final, 'FC/202612/000001')
        self.assertEqual(ordinary.serie_token_final, 'FC')

    def test_sense_origen_o_sense_serie_segueix_l_ordinaria(self, *mocks):
        no_origin = self._invoice('F-4', None)
        confirm_invoice(no_origin)
        no_origin.refresh_from_db()
        self.assertEqual(no_origin.serie_final, 'FC/202612/000001')

    def test_amb_l_indicador_actiu_s_ignora_el_vincle(self, *mocks):
        ConfigProject.objects.create(token='invoice_serie_by_origin_disabled', value='true')
        invoice = self._invoice('F-5', self.bail_origin)
        confirm_invoice(invoice)
        invoice.refresh_from_db()
        self.assertEqual(invoice.serie_final, 'FC/202612/000001')
        self.assertIsNone(get_serie_for_origin(self.bail_origin))

    def test_anul_lades_mantenen_la_seva_serie(self, *mocks):
        invoice = self._invoice('F-6', self.bail_origin, is_suppressed=True)
        confirm_invoice(invoice)
        invoice.refresh_from_db()
        self.assertEqual(invoice.serie_final, 'FR/202612/000001')

    def test_origen_fianca_nomes_existeix_si_la_instal_lacio_el_crea(self, *mocks):
        self.assertEqual(get_bail_origin(), self.bail_origin)
        self.bail_origin.delete()
        self.assertIsNone(get_bail_origin())

    def test_serializer_no_deixa_canviar_el_vincle_si_esta_desactivat(self, *mocks):
        ConfigProject.objects.create(token='invoice_serie_by_origin_disabled', value='true')
        serializer = ProductOriginSerializer(
            self.other_origin, data={'invoice_serie': self.fdf.id}, partial=True)
        self.assertFalse(serializer.is_valid())
        self.assertIn('invoice_serie', serializer.errors)
        # Desar el mateix valor (o altres camps) no es bloqueja.
        same = ProductOriginSerializer(
            self.bail_origin, data={'name': 'Fiança 2', 'invoice_serie': self.fdf.id}, partial=True)
        self.assertTrue(same.is_valid(), same.errors)

    def test_serializer_deixa_canviar_el_vincle_si_no_esta_desactivat(self, *mocks):
        serializer = ProductOriginSerializer(
            self.other_origin, data={'invoice_serie': self.fdf.id}, partial=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_filtre_per_tipus_fianca(self, *mocks):
        bail = self._invoice('F-7', self.bail_origin)
        self._invoice('F-8', self.other_origin)
        filtered = InvoiceFilter().filter_invoice_kinds(Invoice.objects.all(), 'invoice_kinds', 'bail')
        self.assertEqual(list(filtered), [bail])


class TestSerieByOriginPersonalized(TestCase):
    """Amb numeració pròpia de la instal·lació (fitxer personalitzat), la sèrie per
    origen queda desactivada i cap comptador no es toca."""

    def setUp(self):
        from billing.utils import invoice_serie_origin
        invoice_serie_origin.has_personalized_serie_final.cache_clear()
        self.addCleanup(invoice_serie_origin.has_personalized_serie_final.cache_clear)

    def test_amb_fitxer_personalitzat_queda_desactivat_sense_configproject(self):
        with mock.patch('billing.utils.invoice_serie_origin.importlib.util.find_spec', return_value=object()):
            self.assertTrue(is_serie_by_origin_disabled())

    def test_sense_fitxer_personalitzat_no_esta_desactivat(self):
        self.assertFalse(is_serie_by_origin_disabled())

    def _run_migration(self, personalized):
        import importlib
        from django.apps import apps
        migration = importlib.import_module('pricing.migrations.0152_disable_serie_by_origin_custom_numbering')
        with mock.patch.object(migration.importlib.util, 'find_spec',
                               return_value=object() if personalized else None):
            migration.disable_if_personalized(apps, None)

    def test_migracio_marca_l_indicador_si_hi_ha_fitxer_personalitzat(self):
        InvoiceSequence.objects.create(prefix='FC/202612', last_number=42)
        self._run_migration(personalized=True)
        self._run_migration(personalized=True)  # idempotent
        self.assertEqual(ConfigProject.objects.get(token='invoice_serie_by_origin_disabled').value, 'true')
        self.assertEqual(InvoiceSequence.objects.get(prefix='FC/202612').last_number, 42)

    def test_migracio_no_crea_res_si_no_hi_ha_fitxer_personalitzat(self):
        self._run_migration(personalized=False)
        self.assertFalse(ConfigProject.objects.filter(token='invoice_serie_by_origin_disabled').exists())

    def test_api_dels_comptadors_es_nomes_de_lectura(self):
        from billing.views.invoice_sequence_view import InvoiceSequenceViewSet
        self.assertEqual(set(m for m in ('post', 'put', 'patch', 'delete')
                             if hasattr(InvoiceSequenceViewSet, m)), set())
