from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.color import no_style
from django.db import connection
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from billing.models import Billing, Biller, Invoice, InvoiceStatus, InvoiceType, InvoiceWarning, Reading
from billing.tests import test_multi_meter_billing as multi_meter
from billing.utils.invoice_service import generate_consumption_invoice_multiple
from billing.utils.recalculate_invoice_service import recalculate_invoice_smart
from contract.models import ContractPriceRate, ContractTerminationRequest, ContractTerminationStatus
from coredata.models import ConfigProject
from fraud.models import FraudStatus
from pricing.models import (
    BillingPeriod, BillingRange, LineItemType, PriceRate, Product, Tax, VariableCalculation,
)


# Tokens de configuració que necessita la resposta de l'endpoint.
SERIALIZER_TOKENS = (
    'claim_request_status_accepted_token', 'claim_request_status_pending_token',
    'commitment_deposit_status_cancelled_token', 'commitment_deposit_status_paid_token',
    'communication_process_status_current_token', 'communication_process_status_processing_token',
    'communication_status_rejected_token', 'contract_termination_cancelled_token',
    'contract_termination_completed_token', 'for_validate_order_status_token', 'fraud_status_active_token',
    'fraud_status_expired_token', 'fraud_status_pending_token', 'fraud_status_resolved_token',
    'invoice_status_confirmed_token', 'invoice_status_dropped_token', 'invoice_status_endowment_token',
    'invoice_status_irrecoverable_token', 'message_type_email_token', 'message_type_letter_token',
    'message_type_sms_token', 'message_type_whatsapp_token', 'order_status_cancelled_token',
    'order_status_completed_token', 'order_type_remove_meter_token', 'order_type_supply_cut_token',
    'origin_contract_token', 'payment_commitment_status_pending_token', 'payment_status_cancelled_token',
    'payment_status_endowment_token', 'payment_status_expired_token', 'payment_status_irrecoverable_token',
    'payment_status_paid_token', 'payment_status_pending_token', 'payment_status_returned_token',
    'reading_alert_negative', 'token_meter_status_no_meter', 'token_returned_invoice_serie',
    'vulnerability_request_status_accepted_token', 'vulnerability_request_status_denied_token',
    'vulnerability_request_status_expired_token', 'vulnerability_request_status_pending_token',
    'address_street_no_number_type_token', 'batch_status_finish_token', 'invoice_status_payoff_token',
)


class RecalculateStrategyTests(TestCase):
    """Recàlcul d'una prefactura amb els paràmetres que ja té ("original") o amb els actuals."""

    @classmethod
    def setUpTestData(cls):
        multi_meter.TestMultiMeterBilling.setUpTestData.__func__(cls)
        ConfigProject.objects.update_or_create(
            token='contract_termination_draft', defaults={'value': 'T_DRAFT'})
        # Les migracions creen registres amb l'id fix: cal posar al dia les seqüències.
        with connection.cursor() as cursor:
            for sql in connection.ops.sequence_reset_sql(no_style(), [InvoiceWarning, InvoiceStatus, InvoiceType]):
                cursor.execute(sql)
        InvoiceStatus.objects.get_or_create(token='CONFIRMED', defaults={'name': 'Confirmada'})
        InvoiceType.objects.get_or_create(token='BUDGET', defaults={'name': 'Pressupost'})
        for token in SERIALIZER_TOKENS:
            ConfigProject.objects.get_or_create(token=token, defaults={'value': token})
        for name in ('pending', 'active', 'expired', 'resolved'):
            FraudStatus.objects.get_or_create(token=f'fraud_status_{name}_token', defaults={'name': name})
        for name in ('negative', 'zero', 'bank_missing', 'payment_missing', 'simplified_over_400', 'high_amount'):
            ConfigProject.objects.update_or_create(
                token=f'invoice_warning_{name}', defaults={'value': f'w_{name}'})
            InvoiceWarning.objects.get_or_create(token=f'w_{name}', defaults={'name': name})

    def setUp(self):
        multi_meter.TestMultiMeterBilling.setUp(self)
        self.api = APIClient()
        self.api.force_authenticate(
            get_user_model().objects.create_superuser('recalc', 'recalc@example.test', 'x'))
        self.rate = PriceRate.objects.get(name='Tarifa Aigua')
        self.billing = Billing.objects.create(
            name='Recalculation billing', biller=Biller.objects.create(period_type='trimestral'))

    def _rate(self, name, price):
        product = Product.objects.create(
            name=name, token=name, exploitation=self.exploitation, origin=self.rate.product.origin)
        rate = PriceRate.objects.create(name=name, product=product, is_active=True)
        billing_range = BillingRange.objects.create(
            price_rate=rate, start=timezone.now().date() - timedelta(days=400))
        LineItemType.objects.create(
            name=name, billing_range=billing_range, billing_period=BillingPeriod.objects.first(),
            tax=Tax.objects.first(), quantity=VariableCalculation.objects.get(token='consum'),
            proportional_price=price, is_positive=True, is_active=True)
        return rate

    def _link(self, rate, supply_point):
        self.contract.price_rates.add(
            ContractPriceRate.objects.create(price_rate=rate, supply_point=supply_point))

    def _unlink(self, supply_point):
        self.contract.price_rates.remove(*self.contract.price_rates.filter(supply_point=supply_point))

    def _reading(self, supply_point, meter, units):
        today = timezone.now().date()
        previous = Reading.objects.create(
            supply_point=supply_point, meter=meter, contract=self.contract, calculated_value=0,
            reading_value=100, reading_date=today - timedelta(days=90))
        return Reading.objects.create(
            supply_point=supply_point, meter=meter, contract=self.contract, previous_reading=previous,
            reading_value=100 + units, calculated_value=units, reading_date=today,
            consumption_days=90, billing=self.billing)

    def _invoice(self, two_meters=False, **kwargs):
        readings = [self._reading(self.supply_point1, self.meter1, 10)]
        if two_meters:
            readings.append(self._reading(self.supply_point2, self.meter2, 15))
        else:
            self.contract.supply_points.remove(self.supply_point2)
            self._unlink(self.supply_point2)
        invoice = generate_consumption_invoice_multiple(
            self.contract, readings, self.billing.name, billing=self.billing, period_months=3, **kwargs)
        self.assertIsNotNone(invoice)
        return invoice

    def _lines(self, invoice):
        return sorted(
            (line.price_rate.name, float(line.units))
            for line in invoice.line_items.filter(is_active=True)
        )

    def _post(self, invoice, data=None):
        # En anglès perquè el text esperat no depengui de tenir les traduccions compilades.
        return self.api.post(
            f'/billing/invoice/{invoice.pk}/recalculate-smart/', data, format='json',
            HTTP_ACCEPT_LANGUAGE='en')

    def _recalculated(self, invoice, data=None):
        response = self._post(invoice, data)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Invoice.objects.filter(pk=invoice.pk).exists())
        return Invoice.objects.get(pk=response.json()['id'])

    def test_current_applies_a_changed_rate(self):
        invoice = self._invoice()
        self._unlink(self.supply_point1)
        self._link(self._rate('New rate', 7.0), self.supply_point1)

        new_invoice = self._recalculated(invoice, {'recalculation_strategy': 'current'})

        self.assertEqual(self._lines(new_invoice), [('New rate', 10.0)])
        self.assertEqual(float(new_invoice.line_items.get().price_unit), 7.0)

    def test_current_applies_added_and_removed_rates(self):
        invoice = self._invoice()
        added = self._rate('Added rate', 2.0)
        self._link(added, self.supply_point1)

        invoice = self._recalculated(invoice, {'recalculation_strategy': 'current'})
        self.assertEqual(self._lines(invoice), [('Added rate', 10.0), ('Tarifa Aigua', 10.0)])

        self.contract.price_rates.remove(*self.contract.price_rates.filter(price_rate=added))
        invoice = self._recalculated(invoice, {'recalculation_strategy': 'current'})
        self.assertEqual(self._lines(invoice), [('Tarifa Aigua', 10.0)])

    def test_occupants_follow_the_strategy(self):
        LineItemType.objects.update(
            quantity=VariableCalculation.objects.get_or_create(token='total_persons')[0])
        invoice = self._invoice()
        self.contract.total_persons = 6
        self.contract.save(update_fields=['total_persons'])

        invoice = self._recalculated(invoice, {'recalculation_strategy': 'original'})
        self.assertEqual(invoice.persons_final, 3)

        invoice = self._recalculated(invoice, {'recalculation_strategy': 'current'})
        self.assertEqual(invoice.persons_final, 6)
        self.assertEqual(invoice.line_items.get().units, 6)

    def test_current_with_two_meters(self):
        invoice = self._invoice(two_meters=True)
        self._unlink(self.supply_point2)
        self._link(self._rate('Second rate', 4.0), self.supply_point2)

        new_invoice = self._recalculated(invoice, {'recalculation_strategy': 'current'})

        self.assertEqual(self._lines(new_invoice), [('Second rate', 15.0), ('Tarifa Aigua', 10.0)])
        self.assertEqual(new_invoice.readings.count(), 2)

    def test_original_is_the_default_and_replaces_invalid_values(self):
        invoice = self._invoice()
        self._unlink(self.supply_point1)
        self._link(self._rate('New rate', 7.0), self.supply_point1)
        self.contract.total_persons = 6
        self.contract.save(update_fields=['total_persons'])

        for data in (None, {}, {'recalculation_strategy': 'other'}, {'recalculation_strategy': ['current']},
                     ['current']):
            with self.subTest(data=data):
                invoice = self._recalculated(invoice, data)
                self.assertEqual(self._lines(invoice), [('Tarifa Aigua', 10.0)])
                self.assertEqual(invoice.persons_final, 3)

        with self.subTest(data='service default'):
            invoice = recalculate_invoice_smart(invoice.pk)
            self.assertEqual(self._lines(invoice), [('Tarifa Aigua', 10.0)])

    def test_current_without_active_rates_keeps_the_invoice(self):
        invoice = self._invoice()
        line_ids = list(invoice.line_items.values_list('pk', flat=True))
        self.contract.price_rates.clear()

        response = self.api.post(
            f'/billing/invoice/{invoice.pk}/recalculate-smart/', {'recalculation_strategy': 'current'},
            format='json', HTTP_ACCEPT_LANGUAGE='en')

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()['error'],
            'The contract has no active rates, so the pre-invoice cannot be recalculated '
            'with the current values. It has not been changed.')
        self.assertEqual(list(Invoice.objects.values_list('pk', flat=True)), [invoice.pk])
        self.assertEqual(list(invoice.line_items.values_list('pk', flat=True)), line_ids)

    def test_current_keeps_budget_type_and_serie(self):
        invoice = self._invoice(is_budget=True)
        budget_type = InvoiceType.objects.get(token='BUDGET')
        invoice.type = budget_type
        invoice.type_final = 'BUDGET'
        invoice.serie_final = 'P/000001'
        invoice.save(update_fields=['type', 'type_final', 'serie_final'])

        new_invoice = self._recalculated(invoice, {'recalculation_strategy': 'current'})

        self.assertEqual(new_invoice.type_id, budget_type.pk)
        self.assertEqual(new_invoice.type_final, 'BUDGET')
        self.assertEqual(new_invoice.serie_id, invoice.serie_id)
        self.assertEqual(new_invoice.serie_final, 'P/000001')

    def test_current_keeps_the_exclusion_with_an_open_termination(self):
        invoice = self._invoice()
        status = ContractTerminationStatus.objects.get_or_create(token='T_DRAFT', defaults={'name': 'Draft'})[0]
        ContractTerminationRequest.objects.create(contract=self.contract, status=status)
        Invoice.objects.filter(pk=invoice.pk).update(is_excluded=True)

        new_invoice = self._recalculated(invoice, {'recalculation_strategy': 'current'})

        self.assertTrue(new_invoice.is_excluded)

    def test_rejects_an_invoice_that_is_not_a_pre_invoice(self):
        invoice = self._invoice()
        invoice.status = InvoiceStatus.objects.get(token='CONFIRMED')
        invoice.save(update_fields=['status'])

        response = self._post(invoice, {'recalculation_strategy': 'current'})

        self.assertEqual(response.status_code, 400)
        self.assertTrue(Invoice.objects.filter(pk=invoice.pk).exists())
