from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from unittest.mock import patch

from billing.models import Invoice, InvoiceClass, InvoiceLineItem, InvoiceSerie, InvoiceStatus, InvoiceType, Reading
from billing.utils.invoice_service import generate_consumption_invoice_multiple
from contract.models import Contract, ContractPriceRate, ContractStatus
from coredata.models import ConfigProject, Person
from pricing.models import (
    BillingPeriod,
    BillingRange,
    LineItemType,
    PriceRate,
    Product,
    ProductOrigin,
    Tax,
    VariableCalculation,
)
from service.models import Company, Exploitation, Meter, MeterStatus, SupplyPoint, SupplyPointStatus


class TestMultiMeterBilling(TestCase):
    """Un contracte amb dos punts de subministrament, cadascun amb el seu comptador.

    El muntatge segueix el de `test_general_meter_fanout.py`, amb els models d'ara: el punt de
    subministrament porta el comptador i l'estat, i el contracte, l'estat, el titular i el punt
    per defecte.
    """

    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Test Company MM")
        cls.exploitation = Exploitation.objects.create(
            name="Test Exploitation MM", company=cls.company, token="expl-mm"
        )

        for token, value in [
            ('contract_active_token', 'ACTIVE'),
            ('contract_terminated_status', 'TERMINATED'),
            ('supply_point_status_activate_token', 'SP_ACTIVE'),
            ('token_pre_invoice_serie', 'PRE'),
            ('invoice_type_budget_token', 'BUDGET'),
            ('reading_estimated', 'false'),
            ('origin_reading_token', 'aigua'),
            ('invoice_type_invoice_token', '1'),
            ('invoice_status_pending_token', '1'),
            ('invoice_class_token', 'OO'),
            ('invoice_status_paid_token', 'PAID'),
            ('invoice_status_cancelled_token', 'CANCELLED'),
        ]:
            ConfigProject.objects.get_or_create(token=token, defaults={'value': value})
        InvoiceStatus.objects.get_or_create(token='PAID', defaults={'name': 'Pagada'})
        InvoiceStatus.objects.get_or_create(token='CANCELLED', defaults={'name': 'Cancel·lada'})
        ContractStatus.objects.get_or_create(token='TERMINATED', defaults={'name': 'Baixa'})
        origin, _ = ProductOrigin.objects.get_or_create(token='aigua', defaults={'name': 'Aigua'})
        holder = Person.objects.create(name="Holder", surname="MM", token="holder-mm")

        contract_status, _ = ContractStatus.objects.get_or_create(
            token='ACTIVE', defaults={'name': 'Actiu'}
        )
        sp_status, _ = SupplyPointStatus.objects.get_or_create(
            token='SP_ACTIVE', defaults={'name': 'Actiu'}
        )
        meter_status, _ = MeterStatus.objects.get_or_create(token="1", defaults={'name': "Actiu"})

        InvoiceType.objects.get_or_create(token="1", defaults={'name': "Factura"})
        InvoiceStatus.objects.get_or_create(token="1", defaults={'name': "Pendent"})
        InvoiceClass.objects.get_or_create(token="OO", defaults={'name': "Ordinària"})
        InvoiceSerie.objects.get_or_create(
            token="PRE", defaults={'name': "Pre-factura", 'is_default': True}
        )
        InvoiceSerie.objects.filter(token="PRE").update(is_default=True)

        cls.meter1 = Meter.objects.create(code="METER-0001", status=meter_status)
        cls.meter2 = Meter.objects.create(code="METER-0002", status=meter_status)
        cls.supply_point1 = SupplyPoint.objects.create(
            name="Supply Point 1", token="SP-0001", meter=cls.meter1, status=sp_status
        )
        cls.supply_point2 = SupplyPoint.objects.create(
            name="Supply Point 2", token="SP-0002", meter=cls.meter2, status=sp_status
        )
        cls.contract = Contract.objects.create(
            company=cls.company,
            token="CON-0001",
            total_persons=3,
            registration_date=timezone.now().date() - timezone.timedelta(days=400),
            status=contract_status,
            is_active=True,
            supply_point_default=cls.supply_point1,
            holder=holder,
        )
        cls.contract.supply_points.add(cls.supply_point1, cls.supply_point2)

        product = Product.objects.create(
            name="Aigua", token="water_mm", exploitation=cls.exploitation, origin=origin
        )
        price_rate = PriceRate.objects.create(name="Tarifa Aigua", product=product, is_active=True)
        for sp in (cls.supply_point1, cls.supply_point2):
            cls.contract.price_rates.add(
                ContractPriceRate.objects.create(price_rate=price_rate, supply_point=sp)
            )
        billing_range = BillingRange.objects.create(
            price_rate=price_rate, start=timezone.now().date() - timezone.timedelta(days=400)
        )
        quantity, _ = VariableCalculation.objects.get_or_create(
            token='consum', defaults={'name': 'Consum'}
        )
        LineItemType.objects.create(
            name="Consum Aigua",
            billing_range=billing_range,
            billing_period=BillingPeriod.objects.create(
                token="trimestral", name="Trimestral", days=90
            ),
            tax=Tax.objects.create(name="IVA 10%", percent=10.0),
            quantity=quantity,
            proportional_price=1.5,  # 1.5 € per m3
            is_positive=True,
            is_active=True,
        )

    def setUp(self):
        # El servei de factures guarda algunes configuracions en memòria entre proves.
        import billing.utils.invoice_service as invoice_service_mod
        for name in ('_active_supply_point_status', 'origin_reading', 'invoice_type_invoice',
                     'invoice_pending_status', 'invoice_class', 'default_serie'):
            setattr(invoice_service_mod, name, None)
        try:
            del invoice_service_mod._reading_estimated_cached
        except AttributeError:
            pass
        patcher = patch('billing.utils.invoice_service.confirm_invoice', return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_combined_consumption_calculation_multiple_meters(self):
        # Create readings for both meters
        reading_date = timezone.now().date()
        prev_reading_date = reading_date - timezone.timedelta(days=90)

        # Reading 1: 10 m3 consumption (from 100 to 110)
        prev_reading1 = Reading.objects.create(
            supply_point=self.supply_point1,
            meter=self.meter1,
            reading_value=100,
            reading_date=prev_reading_date,
            calculated_value=0,
            contract=self.contract
        )
        reading1 = Reading.objects.create(
            supply_point=self.supply_point1,
            meter=self.meter1,
            reading_value=110,
            reading_date=reading_date,
            calculated_value=10,
            previous_reading=prev_reading1,
            contract=self.contract,
            consumption_days=90
        )

        # Reading 2: 15 m3 consumption (from 200 to 215)
        prev_reading2 = Reading.objects.create(
            supply_point=self.supply_point2,
            meter=self.meter2,
            reading_value=200,
            reading_date=prev_reading_date,
            calculated_value=0,
            contract=self.contract
        )
        reading2 = Reading.objects.create(
            supply_point=self.supply_point2,
            meter=self.meter2,
            reading_value=215,
            reading_date=reading_date,
            calculated_value=15,
            previous_reading=prev_reading2,
            contract=self.contract,
            consumption_days=90
        )

        # Generate invoice
        readings_list = [reading1, reading2]
        invoice = generate_consumption_invoice_multiple(
            contract=self.contract,
            readings=readings_list,
            title="Factura Multi-comptador",
            period_months=3
        )

        self.assertIsNotNone(invoice)

        # Verify that separate line items were generated for each reading/meter.
        line_items = invoice.line_items.filter(is_active=True)
        self.assertEqual(line_items.count(), 2)
        
        # Verify the individual meter consumption values
        units = sorted([item.units for item in line_items])
        self.assertEqual(units, [10.0, 15.0])
        
        # Verify that both readings are linked to the invoice (so they display in the upper table)
        invoice_readings = invoice.readings.all()
        self.assertIn(reading1, invoice_readings)
        self.assertIn(reading2, invoice_readings)
        self.assertEqual(invoice_readings.count(), 2)

    def test_close_reading_consumption_is_added_once_per_meter(self):
        reading_date = timezone.now().date()
        for close_depth in (1, 2):
            with self.subTest(close_depth=close_depth):
                close = Reading.objects.create(
                    supply_point=self.supply_point1,
                    meter=self.meter1,
                    contract=self.contract,
                    reading_date=reading_date - timezone.timedelta(days=2),
                    reading_value=4,
                    calculated_value=4,
                    real_consumption=4,
                    is_close=True,
                )
                previous = close
                if close_depth == 2:
                    previous = Reading.objects.create(
                        supply_point=self.supply_point1,
                        meter=self.meter1,
                        contract=self.contract,
                        reading_date=reading_date - timezone.timedelta(days=1),
                        reading_value=0,
                        calculated_value=0,
                        previous_reading=close,
                    )
                reading = Reading.objects.create(
                    supply_point=self.supply_point1,
                    meter=self.meter1,
                    contract=self.contract,
                    reading_date=reading_date,
                    reading_value=previous.reading_value + 10,
                    calculated_value=10,
                    previous_reading=previous,
                    consumption_days=90,
                )
                invoice = generate_consumption_invoice_multiple(
                    contract=self.contract,
                    readings=[reading],
                    title='Close reading consumption',
                    period_months=3,
                )

                self.assertIsNotNone(invoice)
                self.assertEqual(invoice.consumption, 14.0)
                self.assertEqual(invoice.line_items.get(is_active=True).units, 14.0)

    def test_combined_consumption_with_control_reading_modification(self):
        # Create a control reading and a modified active reading to simulate UI editing of close reading
        reading_date = timezone.now().date()
        prev_reading_date = reading_date - timezone.timedelta(days=90)

        # Old meter close reading (modified/control)
        prev_reading1 = Reading.objects.create(
            supply_point=self.supply_point1,
            meter=self.meter1,
            reading_value=100,
            reading_date=prev_reading_date,
            calculated_value=0,
            real_consumption=0,
            contract=self.contract
        )
        # Original close reading: 4 m3, but marked as control (obsolete)
        reading_control = Reading.objects.create(
            supply_point=self.supply_point1,
            meter=self.meter1,
            reading_value=104,
            reading_date=reading_date,
            calculated_value=4,
            real_consumption=4,
            previous_reading=prev_reading1,
            contract=self.contract,
            consumption_days=90,
            is_control=True,
            is_close=True
        )
        # Active modified close reading: updated to 8 m3
        reading_modified = Reading.objects.create(
            supply_point=self.supply_point1,
            meter=self.meter1,
            reading_value=108,
            reading_date=reading_date,
            calculated_value=8,
            real_consumption=8,
            previous_reading=prev_reading1,
            contract=self.contract,
            consumption_days=90,
            is_control=False,
            is_close=True
        )
        # Establish the M2M modified readings link
        reading_control.modified_readings.add(reading_modified)

        # New meter readings: 10 m3
        # The initial reading of new meter links to the obsolete close reading (to simulate typical flow before modification)
        reading_new_init = Reading.objects.create(
            supply_point=self.supply_point2,
            meter=self.meter2,
            reading_value=0,
            reading_date=reading_date,
            calculated_value=0,
            real_consumption=0,
            previous_reading=reading_control,
            contract=self.contract,
            is_control=False
        )
        reading_new_act = Reading.objects.create(
            supply_point=self.supply_point2,
            meter=self.meter2,
            reading_value=10,
            reading_date=reading_date + timezone.timedelta(days=2),
            calculated_value=10,
            real_consumption=10,
            previous_reading=reading_new_init,
            contract=self.contract,
            consumption_days=2,
            is_control=False
        )

        # La facturació passa les lectures que no són de control (filtra is_control=False): la
        # modificada, no la de control que substitueix.
        readings_list = [reading_modified, reading_new_act]
        invoice = generate_consumption_invoice_multiple(
            contract=self.contract,
            readings=readings_list,
            title="Factura Control Modificacio",
            period_months=3
        )

        self.assertIsNotNone(invoice)
        # The consumption must sum the active modified reading (8 m3) + the new active reading (10 m3) = 18 m3
        self.assertEqual(invoice.consumption, 18.0)
        
        line_items = invoice.line_items.filter(is_active=True)
        self.assertEqual(line_items.count(), 2)
        
        # Verify the individual resolved consumption values
        units = sorted([item.units for item in line_items])
        self.assertEqual(units, [8.0, 10.0])

    def _create_persons_invoice(self):
        """Create an invoice whose occupants and rate can later differ from the contract."""
        quantity, _ = VariableCalculation.objects.get_or_create(token='total_persons')
        LineItemType.objects.update(quantity=quantity)
        self.contract.total_persons = 4
        self.contract.save(update_fields=['total_persons'])
        previous = Reading.objects.create(
            contract=self.contract, meter=self.meter1, supply_point=self.supply_point1,
            reading_date=timezone.now().date() - timezone.timedelta(days=90),
            reading_value=100, calculated_value=0,
        )
        reading = Reading.objects.create(
            contract=self.contract, meter=self.meter1, supply_point=self.supply_point1,
            reading_date=timezone.now().date(), previous_reading=previous,
            reading_value=110, calculated_value=10, consumption_days=90,
        )
        invoice = generate_consumption_invoice_multiple(
            self.contract, [reading], 'Historical occupants', period_months=3,
        )
        self.assertIsNotNone(invoice)
        return invoice, reading

    def test_generation_persists_configured_persons_fallback(self):
        _, reading = self._create_persons_invoice()
        ConfigProject.objects.update_or_create(
            token='contract_min_persons', defaults={'value': '5'},
        )
        for persons, expected in ((0, 5), (-1, 5), (2, 2)):
            with self.subTest(persons=persons):
                self.contract.total_persons = persons
                invoice = generate_consumption_invoice_multiple(
                    self.contract, [reading], 'Occupants fallback', period_months=3,
                )
                self.assertIsNotNone(invoice)
                self.assertEqual(invoice.persons_final, expected)
                self.assertEqual(invoice.line_items.get().units, expected)

    def test_recalculation_rejects_multiple_contracts_before_deleting_invoice(self):
        from billing.models import Invoice
        from billing.utils.recalculate_invoice_service import delete_and_recalculate_invoice

        invoice, reading = self._create_persons_invoice()
        other_contract = Contract.objects.create(token='OTHER-CONTRACT')
        other_reading = Reading.objects.create(contract=other_contract)
        invoice.readings.add(other_reading)
        original_line_ids = list(invoice.line_items.values_list('pk', flat=True))

        with patch.object(Invoice, 'delete') as delete_invoice, patch(
            'billing.utils.recalculate_invoice_service.generate_consumption_invoice_multiple'
        ) as generate_invoice:
            with self.assertRaisesMessage(ValueError, 'multiple contracts'):
                delete_and_recalculate_invoice(invoice.pk)

        delete_invoice.assert_not_called()
        generate_invoice.assert_not_called()
        self.assertTrue(Invoice.objects.filter(pk=invoice.pk).exists())
        self.assertCountEqual(invoice.readings.all(), [reading, other_reading])
        self.assertEqual(list(invoice.line_items.values_list('pk', flat=True)), original_line_ids)

    def test_recalculation_preserves_persons_and_removed_historical_rate(self):
        from billing.models import Invoice
        from billing.utils.recalculate_invoice_service import (
            delete_and_recalculate_invoice, recalculate_invoice_smart,
        )

        for recalculate in (delete_and_recalculate_invoice, recalculate_invoice_smart):
            with self.subTest(recalculate=recalculate.__name__):
                original, reading = self._create_persons_invoice()
                original_id = original.pk
                historical_rate = original.line_items.get().price_rate
                self.contract.total_persons = 2
                self.contract.save(update_fields=['total_persons'])
                historical_links = list(self.contract.price_rates.all())
                self.contract.price_rates.clear()
                historical_rate.is_active = False
                historical_rate.save(update_fields=['is_active'])
                current_rate = PriceRate.objects.create(
                    name='Current rate', product=historical_rate.product,
                )
                current_link = ContractPriceRate.objects.create(
                    price_rate=current_rate, supply_point=self.supply_point1,
                )
                self.contract.price_rates.add(current_link)

                with patch('billing.utils.recalculate_invoice_service._get_invoice_warning', return_value=None):
                    regenerated = recalculate(original_id)

                self.assertFalse(Invoice.objects.filter(pk=original_id).exists())
                self.assertEqual(regenerated.persons_final, 4)
                line = regenerated.line_items.get()
                self.assertEqual(line.price_rate_id, historical_rate.pk)
                self.assertEqual(line.units, 4)
                self.assertEqual(list(regenerated.readings.all()), [reading])
                self.contract.price_rates.clear()
                self.contract.price_rates.add(*historical_links)
                historical_rate.is_active = True
                historical_rate.save(update_fields=['is_active'])

    def test_recalculation_keeps_budget_type_and_serie(self):
        from billing.utils.recalculate_invoice_service import (
            delete_and_recalculate_invoice, recalculate_invoice_smart,
        )

        budget_type, _ = InvoiceType.objects.get_or_create(
            token='BUDGET', defaults={'name': 'Pressupost'},
        )
        invoice_type = InvoiceType.objects.get(token='1')

        for recalculate in (delete_and_recalculate_invoice, recalculate_invoice_smart):
            with self.subTest(recalculate=recalculate.__name__):
                original, _reading = self._create_persons_invoice()
                original.type = budget_type
                original.type_final = 'BUDGET'
                original.serie_final = f'P/{original.pk:06d}'
                original.save(update_fields=['type', 'type_final', 'serie_final'])

                with patch('billing.utils.recalculate_invoice_service._get_invoice_warning', return_value=None):
                    regenerated = recalculate(original.pk)

                regenerated.refresh_from_db()
                self.assertEqual(regenerated.type_id, budget_type.id)
                self.assertEqual(regenerated.type_final, 'BUDGET')
                self.assertEqual(regenerated.serie_final, f'P/{original.pk:06d}')
                self.assertNotEqual(regenerated.type_id, invoice_type.id)

    # Recàlcul amb les tarifes originals: cada tarifa es queda al punt on es va facturar.

    def _create_rate(self, name, price, product=None):
        """Create an active rate that charges ``price`` per m³."""
        rate = PriceRate.objects.create(
            name=name, product=product or Product.objects.get(token='water_mm'), is_active=True,
        )
        LineItemType.objects.create(
            name=f'Consum {name}',
            billing_range=BillingRange.objects.create(
                price_rate=rate, start=timezone.now().date() - timezone.timedelta(days=400),
            ),
            billing_period=BillingPeriod.objects.get(token='trimestral'),
            tax=Tax.objects.get(name='IVA 10%'),
            quantity=VariableCalculation.objects.get(token='consum'),
            proportional_price=price,
            is_positive=True,
            is_active=True,
        )
        return rate

    def _link_rates(self, *links):
        """Leave the contract with exactly these (rate, supply point) links."""
        self.contract.price_rates.clear()
        for rate, supply_point in links:
            self.contract.price_rates.add(
                ContractPriceRate.objects.create(price_rate=rate, supply_point=supply_point)
            )

    def _create_reading(self, supply_point, meter, consumption):
        today = timezone.now().date()
        previous = Reading.objects.create(
            contract=self.contract, meter=meter, supply_point=supply_point,
            reading_date=today - timezone.timedelta(days=90), reading_value=100, calculated_value=0,
        )
        return Reading.objects.create(
            contract=self.contract, meter=meter, supply_point=supply_point,
            reading_date=today, previous_reading=previous, reading_value=100 + consumption,
            calculated_value=consumption, consumption_days=90,
        )

    def _lines(self, invoice):
        return sorted(
            (line.reading.supply_point.token, line.price_rate.name, line.units, line.price)
            for line in invoice.line_items.filter(is_active=True)
        )

    def _assert_original_recalculation(self, links, change, expected, original_lines=None):
        """Bill 10 m³ and 15 m³, apply ``change`` and check the lines of every original recalculation."""
        from billing.utils.recalculate_invoice_service import (
            delete_and_recalculate_invoice, recalculate_invoice_smart,
        )

        def rebill(invoice_id):
            invoice = Invoice.objects.get(pk=invoice_id)
            return generate_consumption_invoice_multiple(
                self.contract, list(invoice.readings.order_by('supply_point__token')), 'Rebilling',
                refactor_invoice=invoice.pk, is_budget=False, period_months=3,
                recalculation_strategy='original',
            )

        for recalculate in (delete_and_recalculate_invoice, recalculate_invoice_smart, rebill):
            with self.subTest(recalculate=recalculate.__name__), transaction.atomic():
                self.contract.refresh_from_db()
                rates = {name: self._create_rate(name, price) for name, price in (('A', 1), ('B', 2), ('C', 3))}
                self._link_rates(*((rates[name], supply_point) for name, supply_point in links))
                readings = [
                    self._create_reading(self.supply_point1, self.meter1, 10),
                    self._create_reading(self.supply_point2, self.meter2, 15),
                ]
                original = generate_consumption_invoice_multiple(
                    self.contract, readings, 'Original', period_months=3,
                )
                if original_lines is not None:
                    self.assertEqual(self._lines(original), original_lines)
                change(rates)

                with patch('billing.utils.recalculate_invoice_service._get_invoice_warning', return_value=None), \
                        self.assertNoLogs('billing.utils.invoice_service', level='ERROR'):
                    regenerated = recalculate(original.pk)

                self.assertEqual(self._lines(regenerated), expected)
                transaction.set_rollback(True)

    ORIGINAL_LINES = [('SP-0001', 'A', 10.0, 10.0), ('SP-0002', 'B', 15.0, 30.0)]

    def test_original_recalculation_keeps_each_rate_on_its_supply_point(self):
        sp1, sp2 = self.supply_point1, self.supply_point2

        def deactivate(rates):
            rates['B'].is_active = False
            rates['B'].save(update_fields=['is_active'])

        changes = {
            'unchanged': lambda rates: None,
            'removed': lambda rates: self._link_rates((rates['A'], sp1)),
            'replaced': lambda rates: self._link_rates((rates['A'], sp1), (rates['C'], sp2)),
            'replaced by the rate of the other point': lambda rates: self._link_rates(
                (rates['A'], sp1), (rates['A'], sp2)),
            'swapped': lambda rates: self._link_rates((rates['B'], sp1), (rates['A'], sp2)),
            'all removed': lambda rates: self._link_rates(),
            'deactivated': deactivate,
        }
        for name, change in changes.items():
            with self.subTest(change=name):
                self._assert_original_recalculation(
                    [('A', sp1), ('B', sp2)], change, self.ORIGINAL_LINES, self.ORIGINAL_LINES,
                )

    def test_original_recalculation_keeps_a_shared_rate_on_both_supply_points(self):
        sp1, sp2 = self.supply_point1, self.supply_point2
        lines = [('SP-0001', 'A', 10.0, 10.0), ('SP-0002', 'A', 15.0, 15.0)]
        changes = {
            'removed from one': lambda rates: self._link_rates((rates['A'], sp1)),
            'removed from both': lambda rates: self._link_rates(),
        }
        for name, change in changes.items():
            with self.subTest(change=name):
                self._assert_original_recalculation([('A', sp1), ('A', sp2)], change, lines, lines)

    def test_original_recalculation_adds_no_rate_to_a_supply_point_billed_without_any(self):
        sp1, sp2 = self.supply_point1, self.supply_point2
        lines = [('SP-0002', 'B', 15.0, 30.0)]
        changes = {
            'removed': lambda rates: self._link_rates(),
            'moved to the other point': lambda rates: self._link_rates((rates['B'], sp1)),
        }
        for name, change in changes.items():
            with self.subTest(change=name):
                self._assert_original_recalculation([('B', sp2)], change, lines, lines)

    def test_original_recalculation_with_one_supply_point_keeps_the_removed_rate(self):
        from billing.utils.recalculate_invoice_service import recalculate_invoice_smart

        rate_a, rate_c = self._create_rate('A', 1), self._create_rate('C', 3)
        self.contract.supply_points.remove(self.supply_point2)
        self._link_rates((rate_a, self.supply_point1))
        original = generate_consumption_invoice_multiple(
            self.contract, [self._create_reading(self.supply_point1, self.meter1, 10)],
            'Original', period_months=3,
        )
        self._link_rates((rate_c, self.supply_point1))

        with patch('billing.utils.recalculate_invoice_service._get_invoice_warning', return_value=None):
            regenerated = recalculate_invoice_smart(original.pk)

        self.assertEqual(self._lines(regenerated), [('SP-0001', 'A', 10.0, 10.0)])

    def test_original_rebilling_of_a_replaced_supply_point_uses_the_contract_links(self):
        """A reading of a supply point that the original invoice did not have keeps the current links."""
        rate = self._create_rate('A', 1)
        self.contract.supply_points.set([self.supply_point1])
        self._link_rates((rate, self.supply_point1))
        original = generate_consumption_invoice_multiple(
            self.contract, [self._create_reading(self.supply_point1, self.meter1, 10)],
            'Original', period_months=3,
        )
        self.contract.supply_points.set([self.supply_point2])
        self._link_rates((rate, self.supply_point2))

        regenerated = generate_consumption_invoice_multiple(
            self.contract, [self._create_reading(self.supply_point2, self.meter2, 15)],
            'Rebilling', refactor_invoice=original.pk, period_months=3, recalculation_strategy='original',
        )

        self.assertEqual(self._lines(regenerated), [('SP-0002', 'A', 15.0, 15.0)])

    def test_original_recalculation_keeps_own_consumption_of_a_removed_supply_point(self):
        sp1, sp2 = self.supply_point1, self.supply_point2

        def remove_supply_point(rates):
            self.contract.supply_points.remove(sp2)

        def remove_supply_point_and_rate(rates):
            self.contract.supply_points.remove(sp2)
            self._link_rates((rates['A'], sp1))

        for change in (remove_supply_point, remove_supply_point_and_rate):
            with self.subTest(change=change.__name__):
                self._assert_original_recalculation(
                    [('A', sp1), ('B', sp2)], change, self.ORIGINAL_LINES, self.ORIGINAL_LINES,
                )

    def test_original_recalculation_bills_a_corrected_zero_reading(self):
        from billing.utils.recalculate_invoice_service import recalculate_invoice_smart

        rate_a, rate_b = self._create_rate('A', 1), self._create_rate('B', 2)
        self._link_rates((rate_a, self.supply_point1), (rate_b, self.supply_point2))
        zero_reading = self._create_reading(self.supply_point2, self.meter2, 0)
        original = generate_consumption_invoice_multiple(
            self.contract, [self._create_reading(self.supply_point1, self.meter1, 10), zero_reading],
            'Original', period_months=3,
        )
        zero_reading.is_control = True
        zero_reading.save()
        zero_reading.modified_readings.add(self._create_reading(self.supply_point2, self.meter2, 15))
        self._link_rates((rate_a, self.supply_point1))

        with patch('billing.utils.recalculate_invoice_service._get_invoice_warning', return_value=None):
            regenerated = recalculate_invoice_smart(original.pk)

        self.assertEqual(self._lines(regenerated), self.ORIGINAL_LINES)

    def test_original_recalculation_with_a_single_rate_keeps_the_total_consumption(self):
        """A single rate for the contract is linked to the default point and bills all the consumption once."""
        self.contract.use_general_price_rates = True
        self.contract.save(update_fields=['use_general_price_rates'])
        sp1 = self.supply_point1
        lines = [('SP-0001', 'A', 25.0, 25.0)]
        changes = {
            'unchanged': lambda rates: None,
            'replaced': lambda rates: self._link_rates((rates['C'], sp1)),
        }
        for name, change in changes.items():
            with self.subTest(change=name):
                self._assert_original_recalculation([('A', sp1)], change, lines, lines)

    def test_original_recalculation_after_removing_the_single_rate_option_bills_every_point(self):
        """The single rate was billed on the default point; now each point is linked to the same rate."""
        self.contract.use_general_price_rates = True
        self.contract.save(update_fields=['use_general_price_rates'])
        sp1, sp2 = self.supply_point1, self.supply_point2

        def disable_single_rate(rates):
            self.contract.use_general_price_rates = False
            self.contract.save(update_fields=['use_general_price_rates'])
            self._link_rates((rates['A'], sp1), (rates['A'], sp2))

        self._assert_original_recalculation(
            [('A', sp1)], disable_single_rate,
            [('SP-0001', 'A', 10.0, 10.0), ('SP-0002', 'A', 15.0, 15.0)],
            [('SP-0001', 'A', 25.0, 25.0)],
        )

    def test_original_rebilling_with_a_single_rate_uses_the_current_default_point(self):
        """The single rate moved to the other point and only the reading of that point is billed again."""
        self.contract.use_general_price_rates = True
        self.contract.save(update_fields=['use_general_price_rates'])
        rate = self._create_rate('A', 1)
        self._link_rates((rate, self.supply_point1))
        reading2 = self._create_reading(self.supply_point2, self.meter2, 15)
        original = generate_consumption_invoice_multiple(
            self.contract, [self._create_reading(self.supply_point1, self.meter1, 10), reading2],
            'Original', period_months=3,
        )
        self._link_rates((rate, self.supply_point2))

        regenerated = generate_consumption_invoice_multiple(
            self.contract, [reading2], 'Rebilling', refactor_invoice=original.pk, period_months=3,
            recalculation_strategy='original',
        )

        self.assertIsNotNone(regenerated)
        self.assertEqual(self._lines(regenerated), [('SP-0002', 'A', 15.0, 15.0)])

    def test_original_recalculation_with_deleted_lines(self):
        sp1, sp2 = self.supply_point1, self.supply_point2

        def delete_line(rate):
            InvoiceLineItem.objects.filter(
                price_rate=rate, reading__supply_point=sp2,
            ).update(is_active=False)

        def delete_shared_line_and_link(rates):
            delete_line(rates['A'])
            self._link_rates((rates['A'], sp1))

        def delete_shared_line(rates):
            delete_line(rates['A'])

        def delete_only_line_and_link(rates):
            delete_line(rates['B'])
            self._link_rates((rates['A'], sp1))

        shared, line_sp1 = [('A', sp1), ('A', sp2)], ('SP-0001', 'A', 10.0, 10.0)
        cases = (
            (shared, delete_shared_line_and_link, [line_sp1]),
            # Recalculating discards the manual changes: the line comes back, on its own point.
            (shared, delete_shared_line, [line_sp1, ('SP-0002', 'A', 15.0, 15.0)]),
            ([('A', sp1), ('B', sp2)], delete_only_line_and_link, self.ORIGINAL_LINES),
        )
        for links, change, expected in cases:
            with self.subTest(change=change.__name__):
                self._assert_original_recalculation(links, change, expected)

    def test_original_recalculation_keeps_the_links_of_a_rate_with_a_line_without_reading(self):
        sp1, sp2 = self.supply_point1, self.supply_point2

        def unlink_reading(rates):
            InvoiceLineItem.objects.filter(
                price_rate=rates['A'], reading__supply_point=sp2,
            ).update(reading=None)

        lines = [('SP-0001', 'A', 10.0, 10.0), ('SP-0002', 'A', 15.0, 15.0)]
        self._assert_original_recalculation([('A', sp1), ('A', sp2)], unlink_reading, lines, lines)
        lines_with_b = [*lines, ('SP-0002', 'B', 15.0, 30.0)]
        self._assert_original_recalculation(
            [('A', sp1), ('A', sp2), ('B', sp2)], unlink_reading, lines_with_b, lines_with_b,
        )

    def test_original_recalculation_of_a_replaced_supply_point_keeps_the_total_consumption(self):
        """With one point left and rates only on it, its line bills the consumption of both readings."""
        self.contract.supply_points.set([self.supply_point2])
        lines = [('SP-0002', 'A', 25.0, 25.0)]
        self._assert_original_recalculation([('A', self.supply_point2)], lambda rates: None, lines, lines)

    def test_current_recalculation_uses_the_rates_of_the_contract(self):
        from billing.utils.recalculate_invoice_service import recalculate_invoice_smart

        rate_a, rate_b, rate_c = (
            self._create_rate(name, price) for name, price in (('A', 1), ('B', 2), ('C', 3))
        )
        self._link_rates((rate_a, self.supply_point1), (rate_b, self.supply_point2))
        original = generate_consumption_invoice_multiple(
            self.contract,
            [
                self._create_reading(self.supply_point1, self.meter1, 10),
                self._create_reading(self.supply_point2, self.meter2, 15),
            ],
            'Original', period_months=3,
        )
        self._link_rates((rate_a, self.supply_point1), (rate_c, self.supply_point2))

        with patch('billing.utils.recalculate_invoice_service._get_invoice_warning', return_value=None):
            regenerated = recalculate_invoice_smart(original.pk, 'current')

        self.assertEqual(
            self._lines(regenerated),
            [('SP-0001', 'A', 10.0, 10.0), ('SP-0002', 'C', 15.0, 45.0)],
        )
