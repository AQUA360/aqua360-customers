from datetime import date
from decimal import Decimal
from unittest import mock

from django.test import TestCase

from billing.models import Invoice, InvoiceSerie, InvoiceStatus, PaymentStatus
from billing.utils.confirm_invoice_service import confirm_invoice
from billing.utils.payment_service import disconnect_payment_signals, reconnect_payment_signals
from contract.models import PaymentType
from coredata.models import ConfigProject

TODAY = date(2026, 12, 2)


@mock.patch('billing.utils.confirm_invoice_service.timezone.localdate', return_value=TODAY)
@mock.patch('integrations.outbound.webhooks.events.emit_invoice_issued')
@mock.patch('billing.views.invoice_pdf_view.generate_report_invoice_pdf')
@mock.patch('billing.utils.invoice_service.check_piggy_bank', return_value=0)
class TestConfirmInvoiceIssueDate(TestCase):
    """La data d'emissió d'una factura no és personalitzable: en confirmar-la
    sempre passa a ser el dia de la confirmació."""

    def setUp(self):
        disconnect_payment_signals()
        self.addCleanup(reconnect_payment_signals)

        config = {
            'invoice_status_confirmed_token': '2',
            'invoice_status_payoff_token': '0P',
            'invoice_status_pending_token': '1',
            'invoice_status_paid_token': '0',
            'invoice_status_cancelled_token': '-6',
            'status_payoff': '0P',
            'direct_debit_token': 'DIRECT_DEBIT',
            'payment_status_pending_token': '1',
            'payment_status_paid_token': '0',
            'payment_status_cancelled_token': '-6',
            'token_ordinary_invoice_serie': 'FC',
            'token_returned_invoice_serie': 'FR',
            'token_refactored_invoice_serie': 'FRF',
            'invoice_type_invoice_token': 'F',
        }
        for token, value in config.items():
            ConfigProject.objects.create(token=token, value=value)
        for token in ('2', '0P', '1', '0'):
            InvoiceStatus.objects.create(token=token, name=token)
        for token in ('1', '0'):
            PaymentStatus.objects.create(token=token, name=token)
        InvoiceSerie.objects.create(token='FC', name='Ordinària')
        PaymentType.objects.create(token='BALANCE', name='Saldo')
        self.confirmed = InvoiceStatus.objects.get(token='2')

    def test_confirmar_posa_la_data_d_emissio_a_avui(self, *mocks):
        invoice = Invoice.objects.create(
            token='F-1', status=self.confirmed, issue_date=date(2026, 10, 15),
            due_date=date(2027, 1, 15), total_final=Decimal('10.00'),
            left_to_pay=Decimal('10.00'), payment_type_token_final='BANK_TRANSFER',
        )

        confirm_invoice(invoice)

        invoice.refresh_from_db()
        self.assertEqual(invoice.issue_date, TODAY)
        # El número de sèrie es calcula amb la data d'emissió d'avui.
        self.assertTrue(invoice.serie_final.startswith('FC/202612/'))

    def test_prefactura_no_canvia_la_data(self, *mocks):
        invoice = Invoice.objects.create(
            token='F-2', status=InvoiceStatus.objects.get(token='1'),
            issue_date=date(2026, 10, 15), total_final=Decimal('10.00'),
        )

        confirm_invoice(invoice)

        invoice.refresh_from_db()
        self.assertEqual(invoice.issue_date, date(2026, 10, 15))
