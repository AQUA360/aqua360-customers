from datetime import date

from billing.models import Invoice, InvoiceStatus
from billing.tests.test_termination_close_reading import TerminationCloseReadingTestBase
from billing.utils import invoice_service
from billing.utils.invoice_service import get_pending_previous_readings


class TestPendingPreviousReadings(TerminationCloseReadingTestBase):
    """Baixa amb una lectura periòdica pendent entre la darrera facturada i la de baixa."""

    def setUp(self):
        super().setUp()
        invoice_service.invoice_cancelled_status = None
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
