"""Avís de factures d'alta d'escomesa pendents d'abonar al punt de subministrament."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from rest_framework.test import APIClient

from billing.models import Invoice, InvoiceStatus, InvoiceType, Payment, PaymentStatus
from coredata.models import ConfigProject
from fraud.models import FraudStatus
from service.models import Connection, ConnectionRequest, ConnectionRequestStatus, SupplyPoint
from service.serializers.supply_point_serializer import SupplyPointSerializer, _connection_invoice_alert


class ConnectionInvoiceAlertBase(TestCase):

    @classmethod
    def setUpTestData(cls):
        for token, value in (
            ('invoice_type_invoice_token', 'invoice'),
            ('invoice_status_cancelled_token', 'cancelled'),
            ('payment_status_paid_token', 'paid'),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={'value': value})
        # Els senyals de factures i pagaments llegeixen aquestes configuracions
        for token in ('bail_status_returned_token', 'commitment_deposit_status_cancelled_token',
                      'direct_debit_token', 'invoice_status_expired_token', 'invoice_status_paid_token',
                      'payment_commitment_status_cancelled_token', 'payment_commitment_status_paid_token',
                      'payment_status_cancelled_token', 'payment_status_expired_token',
                      'payment_status_returned_token', 'payment_status_sent_token'):
            ConfigProject.objects.update_or_create(token=token, defaults={'value': f'unused-{token}'})
        cls.type_invoice = InvoiceType.objects.create(token='invoice', name='Factura')
        cls.type_budget = InvoiceType.objects.create(token='budget', name='Pressupost')
        cls.inv_ok = InvoiceStatus.objects.create(token='issued', name='Emesa')
        cls.inv_cancelled = InvoiceStatus.objects.create(token='cancelled', name='Anul·lada')
        cls.pay_paid = PaymentStatus.objects.create(token='paid', name='Pagat')
        cls.pay_pending = PaymentStatus.objects.create(token='pending', name='Pendent')
        cls.pay_sent = PaymentStatus.objects.create(token='sent', name='Remesa enviada')
        cls.req_pending = ConnectionRequestStatus.objects.create(token='pending', name='Pendent')
        cls.req_rejected = ConnectionRequestStatus.objects.create(token='-1', name='Rebutjada')

    def setUp(self):
        self.connection = Connection.objects.create(token='CON-1')
        self.supply_point = SupplyPoint.objects.create(token='SP-1', connection=self.connection)
        self.counter = 0

    def _request(self, status=None, **kwargs):
        self.counter += 1
        return ConnectionRequest.objects.create(
            token=f'REQ-{self.counter}', connection=self.connection,
            status=status or self.req_pending, **kwargs)

    def _invoice(self, request, payment_status=None, type_=None, status=None, **kwargs):
        self.counter += 1
        invoice = Invoice.objects.create(
            token=f'INV-{self.counter}', connection_request=request,
            type=type_ or self.type_invoice, status=status or self.inv_ok, **kwargs)
        if payment_status is not None:
            self._payment(invoice, payment_status)
        return invoice

    def _payment(self, invoice, status, **kwargs):
        self.counter += 1
        return Payment.objects.create(
            token=f'PAY-{self.counter}', invoice=invoice, status=status, amount=10, **kwargs)

    def alert(self):
        return _connection_invoice_alert(SupplyPoint.objects.get(pk=self.supply_point.pk))

class ConnectionInvoiceAlertTest(ConnectionInvoiceAlertBase):

    def test_without_connection_no_queries(self):
        point = SupplyPoint.objects.create(token='SP-NO-CON')
        with self.assertNumQueries(0):
            self.assertIsNone(_connection_invoice_alert(point))

    def test_connection_without_request(self):
        self.assertIsNone(self.alert())

    def test_request_without_invoice(self):
        self._request()
        self.assertIsNone(self.alert())

    def test_pending_budget_does_not_count(self):
        self._invoice(self._request(), self.pay_pending, type_=self.type_budget)
        self.assertIsNone(self.alert())

    def test_pending_invoice_counts(self):
        self._invoice(self._request(), self.pay_pending)
        self.assertEqual(self.alert(), {'pending_count': 1})

    def test_paid_invoice_is_null(self):
        self._invoice(self._request(), self.pay_paid)
        self.assertIsNone(self.alert())

    def test_invoice_without_payments_does_not_count(self):
        self._invoice(self._request())
        self.assertIsNone(self.alert())

    def test_sent_remittance_counts_as_unpaid(self):
        self._invoice(self._request(), self.pay_sent)
        self.assertEqual(self.alert(), {'pending_count': 1})

    def test_partially_paid_invoice_counts_once(self):
        invoice = self._invoice(self._request(), self.pay_paid)
        self._payment(invoice, self.pay_pending)
        self._payment(invoice, self.pay_pending)
        self.assertEqual(self.alert(), {'pending_count': 1})

    def test_cancelled_invoice_does_not_count(self):
        self._invoice(self._request(), self.pay_pending, status=self.inv_cancelled)
        self.assertIsNone(self.alert())

    def test_rectified_invoice_does_not_count_but_refactored_does(self):
        request = self._request()
        self._invoice(request, self.pay_pending, return_token='RECT-1')
        self.assertIsNone(self.alert())
        self._invoice(request, self.pay_pending, refactored_token='REF-1')
        self.assertEqual(self.alert(), {'pending_count': 1})

    def test_empty_return_token_counts(self):
        self._invoice(self._request(), self.pay_pending, return_token='')
        self.assertEqual(self.alert(), {'pending_count': 1})

    def test_rejected_request_does_not_count(self):
        self._invoice(self._request(status=self.req_rejected), self.pay_pending)
        self.assertIsNone(self.alert())

    def test_inactive_request_does_not_count(self):
        self._invoice(self._request(is_active=False), self.pay_pending)
        self.assertIsNone(self.alert())

    def test_inactive_excluded_or_suppressed_invoice_does_not_count(self):
        request = self._request()
        self._invoice(request, self.pay_pending, is_active=False)
        self._invoice(request, self.pay_pending, is_excluded=True)
        self._invoice(request, self.pay_pending, is_suppressed=True)
        self.assertIsNone(self.alert())

    def test_two_requests_are_aggregated(self):
        self._invoice(self._request(), self.pay_pending)
        self._invoice(self._request(), self.pay_sent)
        self._invoice(self._request(), self.pay_paid)
        self.assertEqual(self.alert(), {'pending_count': 2})

    def test_other_connection_does_not_count(self):
        other = ConnectionRequest.objects.create(
            token='REQ-OTHER', connection=Connection.objects.create(token='CON-2'), status=self.req_pending)
        self._invoice(other, self.pay_pending)
        self.assertIsNone(self.alert())

    def test_excluded_or_duplicate_payment_is_ignored(self):
        invoice = self._invoice(self._request(), self.pay_paid)
        self._payment(invoice, self.pay_pending, is_excluded=True)
        self._payment(invoice, self.pay_pending, is_duplicate=True)
        self._payment(invoice, self.pay_pending, is_active=False)
        self.assertIsNone(self.alert())

    def test_missing_config_returns_null(self):
        self._invoice(self._request(), self.pay_pending)
        ConfigProject.objects.filter(token='payment_status_paid_token').delete()
        self.assertIsNone(self.alert())


class SupplyPointDetailConnectionInvoiceAlertTest(ConnectionInvoiceAlertBase):
    """El detall del punt serialitza el camp."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for token in ('fraud_status_pending_token', 'fraud_status_active_token',
                      'fraud_status_resolved_token', 'fraud_status_expired_token',
                      'contract_active_token'):
            ConfigProject.objects.update_or_create(token=token, defaults={'value': token})
            if token.startswith('fraud_status_'):
                FraudStatus.objects.get_or_create(token=token, defaults={'name': token})

        # El detall del punt calcula els cobraments vençuts, retornats i pendents del contracte
        ConfigProject.objects.update_or_create(token='payment_status_pending_token', defaults={'value': 'pending'})
        for token in ('payment_status_expired_token', 'payment_status_returned_token'):
            PaymentStatus.objects.get_or_create(
                token=f'unused-{token}', defaults={'name': token})

    def setUp(self):
        super().setUp()
        user = get_user_model().objects.create(username='viewer')
        user.user_permissions.add(Permission.objects.get(codename='view_supplypoint'))
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.get(pk=user.pk))

    def _detail(self):
        response = self.client.get(f'/service/supply-point/{self.supply_point.id}/')
        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        return response.data

    def test_detail_exposes_alert(self):
        self.assertIn('connection_invoice_alert', self._detail())
        self.assertIsNone(self._detail()['connection_invoice_alert'])
        self._invoice(self._request(), self.pay_pending)
        self.assertEqual(self._detail()['connection_invoice_alert'], {'pending_count': 1})

    def test_serializer_direct(self):
        self._invoice(self._request(), self.pay_pending)
        data = SupplyPointSerializer(self.supply_point).data
        self.assertEqual(data['connection_invoice_alert'], {'pending_count': 1})
