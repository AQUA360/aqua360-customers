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

    def test_les_linies_inactives_no_trien_la_serie(self, *mocks):
        fee = Product.objects.create(token='Q2', name='Quota 2')
        InvoiceSerieRule.objects.create(serie=self.fdf, product=fee, position=1)
        invoice = self._invoice('F-3', self.water_origin)
        line = InvoiceLineItem.objects.create(invoice=invoice, product=fee, name='q')
        self.assertEqual(get_serie_for_invoice(invoice), self.fdf)
        InvoiceLineItem.objects.filter(pk=line.pk).update(is_active=False)  # com fa destroy()
        self.assertIsNone(get_serie_for_invoice(invoice))

    def test_regles_inactives_s_ignoren(self, *mocks):
        InvoiceSerieRule.objects.create(
            serie=self.fdf, origin=self.bail_origin, position=1, is_active=False)
        invoice = self._invoice('F-1', self.bail_origin)
        self._confirm(invoice)
        self.assertEqual(invoice.serie_final, 'FC/202612/000001')

    def test_amb_l_indicador_actiu_s_ignoren_les_regles(self, *mocks):
        ConfigProject.objects.update_or_create(token='invoice_serie_by_origin_disabled', defaults={'value': 'true'})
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
        ConfigProject.objects.update_or_create(token='invoice_serie_by_origin_disabled', defaults={'value': 'true'})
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
        migration = importlib.import_module('pricing.migrations.0153_disable_serie_by_origin_custom_numbering')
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
        migration = importlib.import_module('pricing.migrations.0154_move_origin_serie_to_rules')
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

    def _run_defaults(self):
        import importlib
        from django.apps import apps
        migration = importlib.import_module('billing.migrations.0360_default_invoice_serie_rules')
        migration.create_defaults(apps, None)

    def _prepare_installation(self):
        serie, _ = InvoiceSerie.objects.get_or_create(token='FC', defaults={'name': 'Ordinària'})
        ConfigProject.objects.update_or_create(token='token_ordinary_invoice_serie', defaults={'value': 'FC'})
        ProductOrigin.objects.get_or_create(token='aigua', defaults={'name': 'Aigua'})
        return serie

    def test_migracio_crea_l_origen_fianca_i_una_regla_per_tipus_de_negoci(self):
        serie = self._prepare_installation()
        self._run_defaults()
        self._run_defaults()  # idempotent
        self.assertEqual(ProductOrigin.objects.filter(token='fianca').count(), 1)
        rules = list(InvoiceSerieRule.objects.order_by('position'))
        self.assertEqual([r.business_kind for r in rules],
                         ['consumption', 'registration', 'connection', 'supply', 'other', 'unpaid_fee', 'bail'])
        self.assertTrue(all(r.serie_id == serie.id and r.is_active for r in rules))

    def test_migracio_no_afegeix_regles_si_ja_n_hi_ha(self):
        serie = self._prepare_installation()
        InvoiceSerieRule.objects.create(name='pròpia', serie=serie, business_kind='bail')
        self._run_defaults()
        self.assertEqual(InvoiceSerieRule.objects.count(), 1)

    def test_migracio_no_crea_res_amb_l_indicador_actiu(self):
        self._prepare_installation()
        ConfigProject.objects.update_or_create(token='invoice_serie_by_origin_disabled', defaults={'value': 'true'})
        self._run_defaults()
        self.assertFalse(ProductOrigin.objects.filter(token='fianca').exists())
        self.assertFalse(InvoiceSerieRule.objects.exists())

    def test_migracio_no_crea_res_en_una_instal_lacio_nova(self):
        ProductOrigin.objects.all().delete()
        self._run_defaults()
        self.assertFalse(ProductOrigin.objects.exists())
        self.assertFalse(InvoiceSerieRule.objects.exists())

    def test_migracio_no_crea_res_si_no_hi_ha_fitxer_personalitzat(self):
        self._run_migration(personalized=False)
        self.assertFalse(ConfigProject.objects.filter(token='invoice_serie_by_origin_disabled', value='true').exists())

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


class TestSerieRulesConfirmationAndHistory(TestCase):
    """Els canvis que poden afectar la numeració demanen confirmació (el servidor la
    exigeix) i tots els canvis queden a l'historial."""

    URL = '/billing/invoice-serie-rule/'

    def setUp(self):
        from django.contrib.auth.models import User
        from rest_framework.test import APIClient
        # Només el compte `customers` pot escriure sèries i regles (CustomersAccountWritePermission)
        self.user = User.objects.create_superuser('customers', 'a@example.com', 'x')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.fc = InvoiceSerie.objects.create(token='FC', name='Ordinària')
        self.fdf = InvoiceSerie.objects.create(token='FDF', name='Fiança')
        self.origin = ProductOrigin.objects.create(token='aigua', name='Aigua')

    def test_canviar_la_posicio_d_una_regla_activa_demana_confirmacio_pero_el_nom_no(self):
        rule = self._create()
        response = self.client.patch(f'{self.URL}{rule.id}/', {'position': 5}, format='json')
        self.assertEqual(response.status_code, 409)
        rule.refresh_from_db()
        self.assertEqual(rule.position, 1)
        self.assertEqual(self.client.patch(f'{self.URL}{rule.id}/', {'name': 'Un altre nom'}, format='json').status_code, 200)

    def test_es_compara_per_identificador_no_per_nom(self):
        from billing.utils.invoice_serie_rule_audit import affects_numbering, diff_snapshots, rule_snapshot
        other = ProductOrigin.objects.create(token='altres', name='Aigua')  # mateix nom, un altre origen
        rule = self._create()
        before = rule_snapshot(rule)
        rule.origin = other
        after = rule_snapshot(rule)
        self.assertEqual(before['origin'], after['origin'])
        self.assertTrue(affects_numbering(before, after))
        change = [c for c in diff_snapshots(before, after) if c['field'] == 'origin']
        self.assertEqual(len(change), 1)
        self.assertNotEqual(change[0]['old'], change[0]['new'])

    def test_reordenar_desa_l_ordre_sencer_que_es_registra(self):
        rules = [self._create(name=f'R{i}', position=i) for i in (1, 2, 3)]
        response = self.client.post(self.URL + 'update-positions/?confirm=1', [rules[2].id], format='json')
        self.assertEqual(response.status_code, 200, response.content)
        ordered = list(InvoiceSerieRule.objects.order_by('position', 'id').values_list('id', flat=True))
        self.assertEqual(ordered, [rules[2].id, rules[0].id, rules[1].id])
        self.assertEqual(sorted(InvoiceSerieRule.objects.values_list('position', flat=True)), [1, 2, 3])

    def test_un_altre_superusuari_pot_llegir_pero_no_escriure(self):
        from django.contrib.auth.models import User
        other = User.objects.create_superuser('altre', 'o@example.com', 'x')
        self.client.force_authenticate(other)
        self.assertEqual(self.client.get(self.URL).status_code, 200)
        self.assertEqual(self.client.get('/billing/invoice-serie/').status_code, 200)
        self.assertEqual(self.client.post(self.URL, self._rule(), format='json').status_code, 403)
        self.assertEqual(self.client.post('/billing/invoice-serie/', {'token': 'ZZ', 'name': 'x'}, format='json').status_code, 403)
        self.assertEqual(self.client.put(f'/billing/invoice-serie/{self.fc.id}/', {'number_format': '{NUM}'}, format='json').status_code, 403)
        self.assertFalse(InvoiceSerieRule.objects.exists())
        self.fc.refresh_from_db()
        self.assertFalse(self.fc.number_format)

    def _rule(self, **extra):
        data = {'name': 'Aigua', 'serie': self.fdf.id, 'origin': self.origin.id, 'position': 1}
        data.update(extra)
        return data

    def _create(self, **extra):
        response = self.client.post(self.URL + '?confirm=1', self._rule(**extra), format='json')
        self.assertEqual(response.status_code, 201, response.content)
        return InvoiceSerieRule.objects.get(pk=response.json()['id'])

    def _logs(self, action=None):
        from billing.models import InvoiceSerieRuleLog
        logs = InvoiceSerieRuleLog.objects.all()
        return logs.filter(action=action) if action else logs

    def test_crear_sense_confirmar_avisa_i_no_crea_ni_registra_res(self):
        response = self.client.post(self.URL, self._rule(), format='json')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['code'], 'confirmation_required')
        self.assertIn('a partir d', response.json()['detail'])
        self.assertFalse(InvoiceSerieRule.objects.exists())
        self.assertFalse(self._logs().exists())

    def test_crear_confirmat_registra_qui_i_que(self):
        rule = self._create()
        log = self._logs('rule_created').get()
        self.assertEqual(log.user, self.user)
        self.assertEqual(log.rule, rule)
        self.assertTrue(log.affects_numbering)
        self.assertIn('sèrie FDF', log.description)

    def test_canviar_la_serie_demana_confirmacio_i_no_desa_sense_ella(self):
        rule = self._create()
        response = self.client.patch(f'{self.URL}{rule.id}/', {'serie': self.fc.id}, format='json')
        self.assertEqual(response.status_code, 409)
        rule.refresh_from_db()
        self.assertEqual(rule.serie_id, self.fdf.id)
        self.assertFalse(self._logs('rule_updated').exists())
        response = self.client.patch(f'{self.URL}{rule.id}/?confirm=1', {'serie': self.fc.id}, format='json')
        self.assertEqual(response.status_code, 200)
        rule.refresh_from_db()
        self.assertEqual(rule.serie_id, self.fc.id)
        log = self._logs('rule_updated').get()
        self.assertEqual([(c['field'], c['old'], c['new']) for c in log.changes], [('serie', 'FDF', 'FC')])
        self.assertTrue(log.affects_numbering)

    def test_canviar_nomes_el_nom_no_demana_confirmacio_pero_es_registra(self):
        rule = self._create()
        response = self.client.patch(f'{self.URL}{rule.id}/', {'name': 'Nou nom'}, format='json')
        self.assertEqual(response.status_code, 200)
        log = self._logs('rule_updated').get()
        self.assertFalse(log.affects_numbering)
        self.assertEqual(log.changes[0]['field'], 'name')

    def test_una_regla_inactiva_es_pot_canviar_sense_confirmar(self):
        rule = self._create(is_active=False)
        response = self.client.patch(f'{self.URL}{rule.id}/', {'serie': self.fc.id}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self._logs('rule_updated').get().affects_numbering)

    def test_activar_i_desactivar_demana_confirmacio(self):
        rule = self._create()
        self.assertEqual(self.client.patch(f'{self.URL}{rule.id}/', {'is_active': False}, format='json').status_code, 409)
        rule.refresh_from_db()
        self.assertTrue(rule.is_active)

    def test_esborrar_demana_confirmacio_i_el_registre_sobreviu_a_la_regla(self):
        rule = self._create()
        self.assertEqual(self.client.delete(f'{self.URL}{rule.id}/').status_code, 409)
        self.assertTrue(InvoiceSerieRule.objects.filter(pk=rule.id).exists())
        self.assertEqual(self.client.delete(f'{self.URL}{rule.id}/?confirm=1').status_code, 204)
        log = self._logs('rule_deleted').get()
        self.assertIsNone(log.rule)
        self.assertIn('sèrie FDF', log.description)

    def test_reordenar_demana_confirmacio_i_si_l_ordre_no_canvia_no_fa_res(self):
        first = self._create(name='A')
        second = self._create(name='B', business_kind='bail', origin=None, position=2)
        url = self.URL + 'update-positions/'
        same = self.client.post(url, [first.id, second.id], format='json')
        self.assertEqual(same.status_code, 200)
        self.assertFalse(self._logs('rules_reordered').exists())
        self.assertEqual(self.client.post(url, [second.id, first.id], format='json').status_code, 409)
        first.refresh_from_db()
        self.assertEqual(first.position, 1)
        self.assertEqual(self.client.post(url + '?confirm=1', [second.id, first.id], format='json').status_code, 200)
        first.refresh_from_db()
        self.assertEqual(first.position, 2)
        self.assertTrue(self._logs('rules_reordered').get().affects_numbering)

    def test_l_historial_es_nomes_de_lectura_i_va_del_mes_nou_al_mes_vell(self):
        rule = self._create()
        self.client.patch(f'{self.URL}{rule.id}/?confirm=1', {'serie': self.fc.id}, format='json')
        response = self.client.get('/billing/invoice-serie-rule-log/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        data = data.get('results', data)
        self.assertEqual([row['action'] for row in data], ['rule_updated', 'rule_created'])
        self.assertEqual(data[0]['user_name'], 'customers')
        self.assertEqual(self.client.post('/billing/invoice-serie-rule-log/', {}, format='json').status_code, 405)
        self.assertEqual(self.client.delete(f"/billing/invoice-serie-rule-log/{data[0]['id']}/").status_code, 405)

    def test_les_series_tambe_queden_a_l_historial(self):
        response = self.client.post('/billing/invoice-serie/', {'token': 'NOU', 'name': 'Nova'}, format='json')
        self.assertEqual(response.status_code, 201)
        serie = InvoiceSerie.objects.get(token='NOU')
        self.assertEqual(self._logs('serie_created').get().user, self.user)
        self.client.patch(f'/billing/invoice-serie/{serie.id}/', {'token': 'NOU2'}, format='json')
        log = self._logs('serie_updated').get()
        self.assertTrue(log.affects_numbering)
        self.client.delete(f'/billing/invoice-serie/{serie.id}/')
        self.assertTrue(self._logs('serie_deleted').exists())

    def test_amb_l_indicador_actiu_no_es_pot_canviar_res(self):
        ConfigProject.objects.update_or_create(token='invoice_serie_by_origin_disabled', defaults={'value': 'true'})
        response = self.client.post(self.URL + '?confirm=1', self._rule(), format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self._logs().exists())
