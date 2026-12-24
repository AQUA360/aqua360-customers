"""Després del tancament automàtic d'un compromís els diners surten una sola vegada als informes de cobraments:
amb els rebuts de quota. El rebut original liquidat no té moviment."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from billing.models import Invoice, InvoiceLineItem, Payment, PaymentMovement
from billing.tests.test_commitment_auto_close import Fixtures
from coredata.models import ConfigProject
from statistics.utils import report_billing_service


class CommitmentCloseReportTests(Fixtures, TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.create_base_data()
        ConfigProject.objects.update_or_create(token='invoice_type_invoice_token', defaults={'value': 'FACT'})

    def setUp(self):
        self.create_deposit()
        self.today = timezone.localdate()
        Invoice.objects.filter(id=self.invoice.id).update(type_final='FACT', issue_date=self.today)
        InvoiceLineItem.objects.bulk_create([InvoiceLineItem(
            invoice=self.invoice, product_name='AIGUA', price=Decimal('300.00'), tax_price=Decimal('0'),
            total=Decimal('300.00'))])
        for index in range(3):
            with self.captureOnCommitCallbacks(execute=True):
                payment = Payment.objects.get(id=self.quotas[index].id)
                payment.payment_type_token = 'CASH'
                payment.status = self.payment_status['0']
                payment.payment_date = self.today
                payment.save()
        self.assert_closed()

    def report_total(self, generator, column, sheet):
        captured = {}
        request = mock.Mock(data={'date_range': [
            f'{(self.today - timedelta(days=30)).isoformat()}T00:00:00.000Z',
            f'{(self.today + timedelta(days=30)).isoformat()}T00:00:00.000Z']}, query_params={})
        with mock.patch.object(report_billing_service, 'save_report',
                               side_effect=lambda content, **kwargs: captured.update(book=content)):
            generator(request, None, None)
        header, *rows = [list(row) for row in captured['book'].worksheets[sheet].iter_rows(values_only=True)]
        index = header.index(column)
        return round(sum(row[index] for row in rows if isinstance(row[index], (int, float))), 2)

    def test_the_settled_original_has_no_movement(self):
        self.assertFalse(PaymentMovement.objects.filter(payment=self.original).exists())
        self.assertEqual(PaymentMovement.objects.filter(payment__commitment_deposit=self.deposit).count(), 3)

    def test_collections_report(self):
        self.assertEqual(self.report_total(
            report_billing_service.generate_cobraments_report, 'Total Cobrat', 0), 300)

    def test_collections_by_concept_report(self):
        self.assertEqual(self.report_total(
            report_billing_service.generate_recaptacio_conceptes_excel, 'Total Recaptat (€)', 1), 300)
