from django.test import TestCase

from coredata.models import ConfigProject
from statistics.models import AvailableReport, ReportQueue
from statistics.tasks import run_report_task


class AccountingValuesReportMissingConfigTests(TestCase):
    """L'informe de valors comptables sense la configuracio necessaria falla amb un missatge explicit a ReportQueue.error_message."""

    PAYLOAD = {'date_range': ['2026-01-01T00:00:00.000Z', '2026-01-31T23:59:59.999Z']}

    def setUp(self):
        for token, value in (
            ('invoice_type_invoice_token', 'INVOICE'),
            ('commitment_deposit_status_cancelled_token', 'CD_CANCELLED'),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={'value': value})
        self.report = AvailableReport.objects.create(name='Valors comptables', function_name='accounting_values_report')

    def run_report(self):
        item = ReportQueue.objects.create(report=self.report, payload=self.PAYLOAD, status='running', task_id='task-3648')
        result = run_report_task.apply(args=['accounting_values_report', self.PAYLOAD, item.id], task_id='task-3648').get()
        item.refresh_from_db()
        return item, result

    def test_missing_invoice_type_configuration_is_recorded_as_an_explicit_error(self):
        ConfigProject.objects.filter(token='invoice_type_invoice_token').delete()
        item, result = self.run_report()
        self.assertEqual(item.status, 'failed')
        self.assertIn('tipus de factura', item.error_message)
        self.assertEqual(result['status'], 'error')

    def test_empty_invoice_type_configuration_is_recorded_as_an_explicit_error(self):
        ConfigProject.objects.filter(token='invoice_type_invoice_token').update(value='')
        item, _result = self.run_report()
        self.assertEqual(item.status, 'failed')
        self.assertIn('tipus de factura', item.error_message)

    def test_missing_cancelled_deposit_status_configuration_is_recorded_as_an_explicit_error(self):
        ConfigProject.objects.filter(token='commitment_deposit_status_cancelled_token').delete()
        item, _result = self.run_report()
        self.assertEqual(item.status, 'failed')
        self.assertIn('estat cancel', item.error_message)

    def test_duplicated_configuration_is_recorded_as_an_explicit_error(self):
        for token in ('invoice_type_invoice_token', 'commitment_deposit_status_cancelled_token'):
            with self.subTest(token=token):
                ConfigProject.objects.create(token=token, value='ALTRE')
                item, _result = self.run_report()
                self.assertEqual(item.status, 'failed')
                self.assertIn('duplicada', item.error_message)
                ConfigProject.objects.filter(token=token, value='ALTRE').delete()

    def test_with_configuration_the_error_is_not_about_the_configuration(self):
        item, _result = self.run_report()
        self.assertNotIn('Falta configurar', item.error_message or '')
