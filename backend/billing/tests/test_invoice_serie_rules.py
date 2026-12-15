from datetime import date
from decimal import Decimal
from unittest import mock

from django.test import TestCase

from billing.filter.invoice_filter import InvoiceFilter
from billing.models import Invoice, InvoiceSequence, InvoiceSerie, InvoiceStatus, PaymentStatus
from billing.utils.confirm_invoice_service import confirm_invoice
from billing.models import InvoiceLineItem, InvoiceSerieRule, InvoiceType
from billing.utils.invoice_serie_origin import get_bail_origin, is_serie_by_origin_disabled
from billing.utils.invoice_serie_rules import get_invoice_business_kind, get_serie_for_invoice
from billing.utils.payment_service import disconnect_payment_signals, reconnect_payment_signals
from contract.models import PaymentType
from coredata.models import ConfigProject
from pricing.models import Product, ProductOrigin
from billing.serializers.value_objects_serializer import InvoiceSerieRuleSerializer

TODAY = date(2026, 12, 2)


@mock.patch('billing.utils.confirm_invoice_service.timezone.localdate', return_value=TODAY)
@mock.patch('integrations.outbound.webhooks.events.emit_invoice_issued')
@mock.patch('billing.views.invoice_pdf_view.generate_report_invoice_pdf')
@mock.patch('billing.utils.invoice_service.check_piggy_bank', return_value=0)
class TestInvoiceSerieRules(TestCase):
    """La sèrie (i el comptador) d'una factura la trien les regles de sèrie."""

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
            'origin_reading_token': 'aigua', 'origin_other_token': 'altres',
            'invoice_return_price_rate_token': 'RET-FEE',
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
        self.fa = InvoiceSerie.objects.create(token='FAA', name='Altra')
        PaymentType.objects.create(token='BALANCE', name='Saldo')
        self.confirmed = InvoiceStatus.objects.get(token='2')
        self.bail_origin = ProductOrigin.objects.create(token='fianca', name='Fiança')
        self.other_origin = ProductOrigin.objects.create(token='altres', name='Altres')
        self.water_origin = ProductOrigin.objects.create(token='aigua', name='Aigua')
        self.type_invoice = InvoiceType.objects.create(token='F', name='Factura')
        self.type_budget = InvoiceType.objects.create(token='P', name='Pressupost')

    def _invoice(self, token, origin=None, invoice_type=None, **extra):
        return Invoice.objects.create(
            token=token, status=self.confirmed, issue_date=date(2026, 10, 15),
            due_date=date(2027, 1, 15), total_final=Decimal('10.00'),
            left_to_pay=Decimal('10.00'), payment_type_token_final='BANK_TRANSFER',
            type_final='F', origin=origin, type=invoice_type, **extra,
        )

    def _confirm(self, *invoices):
        for invoice in invoices:
            confirm_invoice(invoice)
            invoice.refresh_from_db()

    def test_regla_per_origen_numera_amb_la_seva_serie_i_comptador(self, *mocks):
        InvoiceSerieRule.objects.create(serie=self.fdf, origin=self.bail_origin, position=1)
        first = self._invoice('F-1', self.bail_origin)
        second = self._invoice('F-2', self.bail_origin)
        ordinary = self._invoice('F-3', self.other_origin)
        self._confirm(first, second, ordinary)

        self.assertEqual(first.serie_final, 'FDF/202612/000001')
        self.assertEqual(second.serie_final, 'FDF/202612/000002')
        self.assertEqual((first.serie, first.serie_token_final), (self.fdf, 'FDF'))
        self.assertEqual(ordinary.serie_final, 'FC/202612/000001')
        self.assertEqual(ordinary.serie_token_final, 'FC')

    def test_no_reinicia_comptadors_existents(self, *mocks):
        InvoiceSequence.objects.create(prefix='FC/202612/F', last_number=0)
        InvoiceSequence.objects.create(prefix='FDF/202612/F', last_number=41)
        InvoiceSerieRule.objects.create(serie=self.fdf, origin=self.bail_origin, position=1)
        invoice = self._invoice('F-1', self.bail_origin)
        self._confirm(invoice)
        self.assertEqual(invoice.serie_final, 'FDF/202612/000042')
        # Quan es treu la regla, el comptador de la sèrie es manté.
        InvoiceSerieRule.objects.all().delete()
        self.assertEqual(InvoiceSequence.objects.get(prefix='FDF/202612/F').last_number, 42)

    def test_regla_per_tipus_de_factura(self, *mocks):
        InvoiceSerieRule.objects.create(serie=self.fa, invoice_type=self.type_budget, position=1)
        budget = self._invoice('F-1', self.other_origin, self.type_budget)
        invoice = self._invoice('F-2', self.other_origin, self.type_invoice)
        self._confirm(budget, invoice)
        self.assertEqual(budget.serie_final, 'FAA/202612/000001')
        self.assertEqual(invoice.serie_final, 'FC/202612/000001')

    def test_regla_per_tipus_de_negoci(self, *mocks):
        InvoiceSerieRule.objects.create(serie=self.fa, business_kind='consumption', position=1)
        InvoiceSerieRule.objects.create(serie=self.fdf, business_kind='bail', position=2)
        water = self._invoice('F-1', self.water_origin)
        bail = self._invoice('F-2', self.bail_origin)
        other = self._invoice('F-3', self.other_origin)
        self._confirm(water, bail, other)
        self.assertEqual(water.serie_final, 'FAA/202612/000001')
        self.assertEqual(bail.serie_final, 'FDF/202612/000001')
        self.assertEqual(other.serie_final, 'FC/202612/000001')

    def test_despeses_d_impagats_es_reconeixen_per_la_tarifa(self, *mocks):
        from pricing.models import PriceRate
        rate = PriceRate.objects.create(token='RET-FEE', name='Despesa devolució')
        invoice = self._invoice('F-1', self.other_origin)
        InvoiceLineItem.objects.create(invoice=invoice, price_rate=rate, name='x')
        self.assertEqual(get_invoice_business_kind(invoice), 'unpaid_fee')
        plain = self._invoice('F-2', self.other_origin)
        self.assertEqual(get_invoice_business_kind(plain), 'other')

    def test_criteris_combinats_s_apliquen_a_la_vegada(self, *mocks):
        InvoiceSerieRule.objects.create(
            serie=self.fa, business_kind='consumption', invoice_type=self.type_budget, position=1)
        only_kind = self._invoice('F-1', self.water_origin, self.type_invoice)
        both = self._invoice('F-2', self.water_origin, self.type_budget)
        self._confirm(only_kind, both)
        self.assertEqual(only_kind.serie_final, 'FC/202612/000001')
        self.assertEqual(both.serie_final, 'FAA/202612/000001')

    def test_regla_per_producte_amb_diverses_linies_guanya_la_prioritat(self, *mocks):
        water = Product.objects.create(token='W', name='Aigua')
        fee = Product.objects.create(token='Q', name='Quota')
        InvoiceSerieRule.objects.create(serie=self.fdf, product=fee, position=2)
        InvoiceSerieRule.objects.create(serie=self.fa, product=water, position=1)
        invoice = self._invoice('F-1', self.water_origin)
        InvoiceLineItem.objects.create(invoice=invoice, product=fee, name='q')
        InvoiceLineItem.objects.create(invoice=invoice, product=water, name='w')
        # Encaixen les dues regles; guanya la de posició més baixa.
        self.assertEqual(get_serie_for_invoice(invoice), self.fa)
        InvoiceSerieRule.objects.filter(product=water).update(position=3)
        self.assertEqual(get_serie_for_invoice(invoice), self.fdf)
        no_lines = self._invoice('F-2', self.water_origin)
        self.assertIsNone(get_serie_for_invoice(no_lines))

    def test_regles_inactives_s_ignoren(self, *mocks):
        InvoiceSerieRule.objects.create(
            serie=self.fdf, origin=self.bail_origin, position=1, is_active=False)
        invoice = self._invoice('F-1', self.bail_origin)
        self._confirm(invoice)
        self.assertEqual(invoice.serie_final, 'FC/202612/000001')

    def test_amb_l_indicador_actiu_s_ignoren_les_regles(self, *mocks):
        ConfigProject.objects.create(token='invoice_serie_by_origin_disabled', value='true')
        InvoiceSerieRule.objects.create(serie=self.fdf, origin=self.bail_origin, position=1)
        invoice = self._invoice('F-1', self.bail_origin)
        self._confirm(invoice)
        self.assertEqual(invoice.serie_final, 'FC/202612/000001')

    def test_anul_lades_mantenen_la_seva_serie(self, *mocks):
        InvoiceSerieRule.objects.create(serie=self.fdf, origin=self.bail_origin, position=1)
        invoice = self._invoice('F-2', self.bail_origin, is_suppressed=True)
        self._confirm(invoice)
        self.assertEqual(invoice.serie_final, 'FR/202612/000001')

    def test_origen_fianca_nomes_existeix_si_la_instal_lacio_el_crea(self, *mocks):
        self.assertEqual(get_bail_origin(), self.bail_origin)
        self.bail_origin.delete()
        self.assertIsNone(get_bail_origin())

    def test_esborrar_un_criteri_esborra_la_regla(self, *mocks):
        rule = InvoiceSerieRule.objects.create(serie=self.fdf, origin=self.other_origin, position=1)
        self.other_origin.delete()
        self.assertFalse(InvoiceSerieRule.objects.filter(id=rule.id).exists())

    def test_serializer_exigeix_almenys_un_criteri(self, *mocks):
        empty = InvoiceSerieRuleSerializer(data={'serie': self.fdf.id, 'position': 1})
        self.assertFalse(empty.is_valid())
        valid = InvoiceSerieRuleSerializer(
            data={'serie': self.fdf.id, 'position': 1, 'business_kind': 'bail'})
        self.assertTrue(valid.is_valid(), valid.errors)

    def test_api_de_regles_bloquejada_amb_l_indicador(self, *mocks):
        from rest_framework import serializers
        from billing.views.invoice_serie_rule_view import InvoiceSerieRuleViewSet
        view = InvoiceSerieRuleViewSet()
        view._ensure_enabled()
        ConfigProject.objects.create(token='invoice_serie_by_origin_disabled', value='true')
        with self.assertRaises(serializers.ValidationError):
            view._ensure_enabled()


class TestSerieRulesPersonalized(TestCase):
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

    def test_migracio_de_vincles_origen_serie_a_regles(self):
        import importlib
        migration = importlib.import_module('pricing.migrations.0153_move_origin_serie_to_rules')
        serie = InvoiceSerie.objects.create(token='FDF', name='Devolució fiança')
        origin = ProductOrigin.objects.create(token='fianca', name='Fiança')

        class FakeOrigin:
            id, name, invoice_serie_id = origin.id, origin.name, serie.id

        class FakeOrigins:
            def exclude(self, **kwargs):
                return self

            def order_by(self, *args):
                return [FakeOrigin()]

        class FakeApps:
            def get_model(self, app, name):
                if name == 'ProductOrigin':
                    return type('M', (), {'objects': FakeOrigins()})
                return InvoiceSerieRule

        # El model real ja no té el camp: s'omet `origin` com a instància i es passa l'id.
        with mock.patch.object(InvoiceSerieRule.objects, 'get_or_create') as get_or_create:
            migration.origin_series_to_rules(FakeApps(), None)
        kwargs = get_or_create.call_args.kwargs
        self.assertEqual(kwargs['serie_id'], serie.id)
        self.assertEqual(kwargs['defaults']['position'], 1)

    def test_migracio_no_crea_res_si_no_hi_ha_fitxer_personalitzat(self):
        self._run_migration(personalized=False)
        self.assertFalse(ConfigProject.objects.filter(token='invoice_serie_by_origin_disabled').exists())

    def test_api_dels_comptadors_es_nomes_de_lectura_i_llista_els_desfasats(self):
        from billing.views.invoice_sequence_view import InvoiceSequenceViewSet
        self.assertEqual(set(m for m in ('post', 'put', 'patch', 'delete')
                             if hasattr(InvoiceSequenceViewSet, m)), set())
        item = {'prefix': 'FC/202612', 'last_number': 1, 'max_number': 5,
                'max_serie_final': 'FC/202612/000005', 'sequence': object()}
        with mock.patch('watchdog.services.find_desynced_invoice_sequences', return_value=[item]):
            response = InvoiceSequenceViewSet().desynced(request=None)
        self.assertEqual(response.data, [{
            'prefix': 'FC/202612', 'last_number': 1, 'max_number': 5,
            'max_serie_final': 'FC/202612/000005'}])


class TestInvoiceSerieCreation(TestCase):
    """Es poden crear sèries noves; el token és el prefix del número de factura."""

    def _serializer(self, data, instance=None):
        from billing.serializers.value_objects_serializer import InvoiceSerieSerializer
        return InvoiceSerieSerializer(instance, data=data, partial=instance is not None)

    def test_crea_una_serie_nova(self):
        serializer = self._serializer({'token': ' FDF ', 'name': 'Devolució fiança', 'position': 3})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serie = serializer.save()
        self.assertEqual(serie.token, 'FDF')

    def test_rebutja_token_amb_separador_o_espais(self):
        for token in ('FD/F', 'FD F', '  '):
            serializer = self._serializer({'token': token, 'name': 'x'})
            self.assertFalse(serializer.is_valid(), token)
            self.assertIn('token', serializer.errors)

    def test_rebutja_token_duplicat_pero_deixa_desar_la_mateixa_serie(self):
        existing = InvoiceSerie.objects.create(token='FDF', name='Devolució fiança')
        self.assertFalse(self._serializer({'token': 'FDF', 'name': 'Altra'}).is_valid())
        same = self._serializer({'token': 'FDF', 'name': 'Nou nom'}, instance=existing)
        self.assertTrue(same.is_valid(), same.errors)
