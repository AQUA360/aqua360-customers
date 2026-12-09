import datetime
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from billing.utils.invoice_service import resolve_invoice_billing_period

ISSUE = datetime.datetime(2026, 11, 10)


def original(month, year):
    return SimpleNamespace(billing_period_month=month, billing_period_year=year)


class _Manager:
    """Substitueix `Invoice.objects` per no necessitar base de dades."""

    def __init__(self, found=None):
        self.found = found

    def filter(self, **kwargs):
        return self

    def first(self):
        return self.found


class ResolveInvoiceBillingPeriodTests(SimpleTestCase):
    def resolve(self, extra=None, refactor=None, billing=None, last_reading=None, found=None):
        with patch('billing.models.Invoice.objects', _Manager(found)):
            return resolve_invoice_billing_period(extra, refactor, billing, last_reading, ISSUE)

    def test_without_context_uses_issue_month(self):
        self.assertEqual(self.resolve(), (11, 2026))

    def test_explicit_period_wins_over_everything(self):
        billing = SimpleNamespace(period_end=datetime.date(2026, 9, 30))
        result = self.resolve({'period_month': 3, 'period_year': 2025}, 'X', billing, found=original(9, 2026))
        self.assertEqual(result, (3, 2025))

    def test_refactor_inherits_period_of_rectified_invoice(self):
        self.assertEqual(self.resolve(refactor='FC-1', found=original(9, 2026)), (9, 2026))

    def test_refactor_with_unknown_invoice_falls_back_to_issue_month(self):
        self.assertEqual(self.resolve(refactor='NOPE', found=None), (11, 2026))

    def test_refactor_with_original_without_period_falls_back(self):
        self.assertEqual(self.resolve(refactor='FC-1', found=original(None, None)), (11, 2026))

    def test_refactor_wins_over_billing(self):
        billing = SimpleNamespace(period_end=datetime.date(2026, 12, 31))
        self.assertEqual(self.resolve(refactor='FC-1', billing=billing, found=original(9, 2026)), (9, 2026))

    def test_batch_uses_billing_period_end(self):
        billing = SimpleNamespace(period_end=datetime.date(2026, 9, 30))
        self.assertEqual(self.resolve(billing=billing, last_reading=datetime.date(2026, 10, 2)), (9, 2026))

    def test_batch_without_period_end_uses_last_reading(self):
        billing = SimpleNamespace(period_end=None)
        self.assertEqual(self.resolve(billing=billing, last_reading=datetime.date(2026, 9, 28)), (9, 2026))

    def test_batch_without_any_consumption_date_uses_issue_month(self):
        billing = SimpleNamespace(period_end=None)
        self.assertEqual(self.resolve(billing=billing), (11, 2026))

    def test_partial_explicit_period_completes_the_other_value(self):
        billing = SimpleNamespace(period_end=datetime.date(2026, 9, 30))
        self.assertEqual(self.resolve({'period_month': 6}, billing=billing), (6, 2026))
