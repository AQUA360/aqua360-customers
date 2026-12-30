"""Després del tancament automàtic d'un compromís els diners surten una sola vegada als informes de cobraments:
amb els rebuts de quota. El rebut original liquidat no té moviment."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from billing.models import Billing, Invoice, InvoiceLineItem, Payment, PaymentMovement
from billing.tests.test_commitment_auto_close import Fixtures
from billing.utils.commitment_close_service import settled_by_commitment
from coredata.models import ConfigProject
from logger.models import LogPaymentStatusChange
from service.models import Company
from statistics.utils import report_billing_service, report_service, report_wallet_service
from statistics.utils.daily_activity_service import _exclude_movement_twins


class CommitmentCloseReportTests(Fixtures, TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.create_base_data()
        ConfigProject.objects.update_or_create(token='invoice_type_invoice_token', defaults={'value': 'FACT'})

    def setUp(self):
        self.create_deposit()
        self.today = timezone.localdate()
        Invoice.objects.filter(id=self.invoice.id).update(
            type_final='FACT', issue_date=self.today, serie_final='F-1')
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

    def test_the_settled_original_is_not_counted_as_a_payment_of_its_own(self):
        paid = Payment.objects.filter(status__token='0', is_active=True)
        self.assertEqual(
            sum(p.amount for p in paid.exclude(id__in=settled_by_commitment().values('id'))), Decimal('300.00'))
        self.assertEqual(list(settled_by_commitment()), [self.original])

    def test_settling_and_reopening_are_not_collection_status_changes(self):
        logs = LogPaymentStatusChange.objects.filter(object=self.original)
        self.assertTrue(logs.exists())
        self.assertFalse(_exclude_movement_twins(logs).exists())

        self.client.post(f'/billing/payment-commitment/return/?payment_id={self.quotas[2].id}')

        self.assertEqual(logs.count(), 2)
        self.assertFalse(_exclude_movement_twins(logs).exists())


    def request(self, **extra):
        return mock.Mock(data={'date_range': [
            f'{(self.today - timedelta(days=30)).isoformat()}T00:00:00.000Z',
            f'{(self.today + timedelta(days=30)).isoformat()}T00:00:00.000Z'], **extra}, query_params={})

    def saved_book(self, module, generator, **data):
        captured = {}
        with mock.patch.object(module, 'save_report',
                               side_effect=lambda content, **kwargs: captured.update(book=content)):
            generator(self.request(**data), None, None)
        return captured['book']

    def test_cash_summary_counts_the_money_once(self):
        book = self.saved_book(report_wallet_service, report_wallet_service.generate_wallet_cash_detailed_summary)

        cells = [cell for row in book.worksheets[0].iter_rows(values_only=True) for cell in row]
        self.assertIn('300.0 €', cells)
        self.assertNotIn('600.0 €', cells)

    def accounting_values_total(self, **data):
        company, _created = Company.objects.get_or_create(vat='MAIN', defaults={'name': 'Main'})
        ConfigProject.objects.update_or_create(token='main_company_token', defaults={'value': company.vat})
        book = self.saved_book(
            report_service, report_service.generate_accounting_values_report, accounting_type='PAYMENT', **data)
        header, *rows = [list(row) for row in book.worksheets[0].iter_rows(values_only=True)]
        index = header.index('Import')
        return sum(float(row[index]) for row in rows if row[index] not in (None, ''))

    def test_accounting_values_report_counts_the_money_once(self):
        self.assertEqual(self.accounting_values_total(), 300)

    def test_accounting_values_report_by_billing_keeps_the_settled_original(self):
        billing = Billing.objects.create(token='LOT', name='LOT')
        Invoice.objects.filter(id=self.invoice.id).update(billing=billing)

        self.assertEqual(self.accounting_values_total(billing_ids=[billing.id], date_range=None), 300)

    def test_reopened_original_with_a_previous_direct_debit_is_not_counted(self):
        # Cobrat per domiciliació i retornat abans d'entrar al compromís: el moviment antic no és de la liquidació
        sent, paid, returned = (self.payment_status[token] for token in ('1', '0', '-2'))
        for previous, current in ((sent, paid), (paid, returned)):
            PaymentMovement.objects.create(
                payment=self.original, previous_status=previous, current_status=current,
                movement_date=self.today - timedelta(days=90))
        logs = LogPaymentStatusChange.objects.filter(object=self.original)

        self.client.post(f'/billing/payment-commitment/return/?payment_id={self.quotas[2].id}')

        self.assertEqual(self.status_of(self.original), '4')
        self.assertFalse(_exclude_movement_twins(logs).exists())


    def test_cash_summary_filtered_by_contract_lists_the_quota_receipts(self):
        Invoice.objects.filter(id=self.invoice.id).update(contract=self.contract, serie_final='F-1')

        book = self.saved_book(report_wallet_service, report_wallet_service.generate_wallet_cash_detailed_summary,
                               contract_ids=[self.contract.id])

        # Columnes factura (o compromís) i import: hi són les tres quotes i no l'original liquidat
        rows = [(row[2], row[4]) for row in book.worksheets[0].iter_rows(values_only=True)
                if row[2] in (self.deposit.token, 'F-1')]
        self.assertEqual(rows, [(self.deposit.token, 100)] * 3)
