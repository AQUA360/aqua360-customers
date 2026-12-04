from datetime import date

from billing.models import EstimatedBag, Invoice, InvoiceStatus
from billing.tests.test_termination_close_reading import TerminationCloseReadingTestBase
from billing.utils import invoice_service
from billing.utils.invoice_service import get_pending_previous_readings


class TestPendingPreviousReadings(TerminationCloseReadingTestBase):
    """Baixa amb una lectura periòdica pendent entre la darrera facturada i la de baixa."""

    def setUp(self):
        super().setUp()
        invoice_service.invoice_cancelled_status = None
        invoice_service.invoice_pending_status = None
        InvoiceStatus.objects.get_or_create(token='PENDING', defaults={'name': 'Pendent'})
        self.cancelled, _ = InvoiceStatus.objects.get_or_create(token='CANCELLED', defaults={'name': 'Anul·lada'})
        self.pending = self._reading(self.old, date(2026, 6, 16), 155, previous_reading=self.billed)
        self.close = self._reading(self.old, date(2026, 11, 4), 159, previous_reading=self.pending)

    def test_returns_the_unbilled_readings_up_to_the_last_billed_one(self):
        older = self._reading(self.old, date(2026, 3, 16), 140, previous_reading=self.billed)
        self.pending.previous_reading = older
        self.pending.save()

        self.assertEqual(get_pending_previous_readings(self.close), [self.pending, older])

    def test_a_reading_with_a_prefactura_or_budget_is_billed_elsewhere(self):
        Invoice.objects.create(contract=self.old, type_final='P').readings.add(self.pending)

        self.assertEqual(get_pending_previous_readings(self.close), [])

    def test_a_cancelled_invoice_does_not_count(self):
        Invoice.objects.create(contract=self.old, type_final='F', status=self.cancelled).readings.add(self.pending)

        self.assertEqual(get_pending_previous_readings(self.close), [self.pending])

    def test_stops_at_close_and_initial_readings(self):
        for flag in ('is_close', 'is_initial'):
            with self.subTest(flag=flag):
                setattr(self.pending, flag, True)
                self.pending.save()
                self.assertEqual(get_pending_previous_readings(self.close), [])
                setattr(self.pending, flag, False)
                self.pending.save()

    def test_stops_at_readings_of_another_contract(self):
        other = self.old.__class__.objects.create(
            company=self.company, token='CR-OTHER', status=self.active, is_active=True,
        )
        self.pending.contract = other
        self.pending.save()

        self.assertEqual(get_pending_previous_readings(self.close), [])

    def test_nothing_when_the_previous_reading_is_billed(self):
        self.close.previous_reading = self.billed
        self.close.save()

        self.assertEqual(get_pending_previous_readings(self.close), [])

    def test_recalculation_does_not_add_again_a_pending_reading_already_included(self):
        # Canvi de titular: la lectura de baixa és de tancament i la seva anterior és la pendent.
        self.close.is_close = True
        self.close.calculated_value = 5
        self.close.save()
        self.pending.calculated_value = 20
        self.pending.real_consumption = 20
        self.pending.leak_value = 3
        self.pending.save()
        consumption_with_pending = 5 + 20

        consumption, added_leak = invoice_service.recalc_consumption_gen_meter(
            self.close, consumption_with_pending, self.sp, {}, [self.close, self.pending]
        )

        self.assertEqual(float(consumption), 25)
        self.assertEqual(invoice_service.get_added_leak(added_leak, self.close), 0)

    def test_pending_readings_also_use_the_estimated_consumption_already_billed(self):
        # Consum estimat ja facturat: la pendent (més antiga) el gasta primer i la de baixa, la resta.
        self.pending.calculated_value = 20
        self.pending.save()
        self.close.calculated_value = 4
        self.close.save()
        bag = EstimatedBag.objects.create(supply_point=self.sp, contract=self.old, total_consumption=22)

        invoice_service.pre_check_readings([self.close, self.pending])

        self.pending.refresh_from_db()
        self.close.refresh_from_db()
        bag.refresh_from_db()
        self.assertEqual(float(self.pending.estimated_used), 20)
        self.assertEqual(float(self.close.estimated_used), 2)
        self.assertEqual(float(bag.total_consumption), 0)
