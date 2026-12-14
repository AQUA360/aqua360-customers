"""Diverses factures o pressupostos per sol·licitud d'escomesa."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from billing.filter.invoice_filter import InvoiceFilter
from billing.models import Invoice, InvoiceStatus, InvoiceType
from billing.utils.payment_service import disconnect_payment_signals, reconnect_payment_signals
from billing.views.generate_invoice_budget_view import GenerateInvoiceBudgetView
from coredata.models import ConfigProject, Person
from service.models import Connection, ConnectionRequest
from service.serializers.connection_request_serializer import ConnectionRequestSerializer


VIEW = 'billing.views.generate_invoice_budget_view'


class ConnectionRequestInvoicesMixin:
    def setUp(self):
        disconnect_payment_signals()
        self.addCleanup(reconnect_payment_signals)
        self.budget_type = InvoiceType.objects.create(token='tbudget', name='Pressupost')
        self.invoice_type = InvoiceType.objects.create(token='tinvoice', name='Factura')
        self.cancelled = InvoiceStatus.objects.create(token='test-cancelled', name='Anul·lada')
        self.confirmed = InvoiceStatus.objects.create(token='test-confirmed', name='Confirmada')
        for token, value in (
            ('invoice_type_budget_token', 'tbudget'),
            ('invoice_type_invoice_token', 'tinvoice'),
            ('invoice_status_cancelled_token', 'test-cancelled'),
            ('invoice_status_confirmed_token', 'test-confirmed'),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={'value': value})
        self.person = Person.objects.create(name='Prova', surname='Titular', token='PERSON-TOKEN')
        self.connection = Connection.objects.create(token='CONN-1')
        self.request_a = ConnectionRequest.objects.create(token='REQ-A', person=self.person, connection=self.connection)
        self.request_b = ConnectionRequest.objects.create(token='REQ-B', person=self.person, connection=self.connection)
        self.request_other = ConnectionRequest.objects.create(
            token='REQ-OTHER', person=self.person, connection=Connection.objects.create(token='CONN-2'),
        )

    def make_document(self, connection_request, token, invoice_type=None, **overrides):
        invoice_type = invoice_type or self.budget_type
        data = {
            'token': token,
            'number': token,
            'type': invoice_type,
            'type_final': invoice_type.token,
            'person': self.person,
            'connection_request': connection_request,
        }
        data.update(overrides)
        return Invoice.objects.create(**data)


class ConnectionRequestBudgetToInvoiceViewTest(ConnectionRequestInvoicesMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_superuser(username='connection-invoices', password='x', email='')
        self.budget_1 = self.make_document(self.request_a, 'BUDGET-1')
        self.budget_2 = self.make_document(self.request_a, 'BUDGET-2')

    def post(self, **payload):
        data = {'entity': 'connection_request', 'object_id': self.request_a.id, 'is_budget': False}
        data.update(payload)
        request = APIRequestFactory().post('/billing/generate-invoice-budget/', data, format='json')
        force_authenticate(request, user=self.user)
        with patch(f'{VIEW}.pass_budget_to_invoice') as pass_budget, patch(f'{VIEW}.InvoiceFullSerializer') as serializer:
            serializer.return_value.data = {}
            response = GenerateInvoiceBudgetView.as_view()(request)
        return response, pass_budget

    def test_passes_only_the_requested_budget(self):
        response, pass_budget = self.post(budget_id=self.budget_2.id)

        self.assertEqual(response.status_code, 200)
        pass_budget.assert_called_once()
        self.assertEqual(pass_budget.call_args.args[0].id, self.budget_2.id)

    def test_converting_one_budget_keeps_the_other(self):
        request = APIRequestFactory().post(
            '/billing/generate-invoice-budget/',
            {'entity': 'connection_request', 'object_id': self.request_a.id, 'is_budget': False, 'budget_id': self.budget_1.id},
            format='json',
        )
        force_authenticate(request, user=self.user)
        with patch('billing.utils.invoice_service.confirm_invoice'), patch(f'{VIEW}.InvoiceFullSerializer') as serializer:
            serializer.return_value.data = {}
            response = GenerateInvoiceBudgetView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            Invoice.objects.filter(connection_request=self.request_a, type=self.invoice_type).count(), 1,
        )
        self.assertTrue(Invoice.objects.filter(id=self.budget_2.id, type=self.budget_type).exists())
        self.assertEqual(Invoice.objects.get(id=self.budget_2.id).budget_token, None)

    def test_without_budget_id_is_rejected(self):
        response, pass_budget = self.post()

        self.assertEqual(response.status_code, 400)
        pass_budget.assert_not_called()

    def test_budget_of_another_request_is_rejected(self):
        foreign = self.make_document(self.request_other, 'BUDGET-FOREIGN')

        response, pass_budget = self.post(budget_id=foreign.id)

        self.assertEqual(response.status_code, 400)
        pass_budget.assert_not_called()

    def test_document_that_is_not_a_budget_is_rejected(self):
        invoice = self.make_document(self.request_a, 'INVOICE-1', invoice_type=self.invoice_type)

        response, pass_budget = self.post(budget_id=invoice.id)

        self.assertEqual(response.status_code, 400)
        pass_budget.assert_not_called()

    def test_unknown_budget_is_rejected(self):
        response, pass_budget = self.post(budget_id=0)

        self.assertEqual(response.status_code, 400)
        pass_budget.assert_not_called()


class InvoiceConnectionFilterTest(ConnectionRequestInvoicesMixin, TestCase):
    def test_filters_invoices_of_all_requests_of_a_connection(self):
        in_a = self.make_document(self.request_a, 'DOC-A')
        in_b = self.make_document(self.request_b, 'DOC-B', invoice_type=self.invoice_type)
        self.make_document(self.request_other, 'DOC-OTHER')

        result = InvoiceFilter(
            {'connection_request_connection': self.connection.id}, queryset=Invoice.objects.all(),
        ).qs

        self.assertEqual({i.id for i in result}, {in_a.id, in_b.id})


class ConnectionRequestInvoicesSerializerTest(ConnectionRequestInvoicesMixin, TestCase):
    def test_lists_every_document_and_flags_converted_budgets(self):
        budget_1 = self.make_document(self.request_a, 'BUDGET-1')
        self.make_document(self.request_a, 'BUDGET-2')
        self.make_document(self.request_a, 'INVOICE-1', invoice_type=self.invoice_type, budget_token=budget_1.token)

        data = ConnectionRequestSerializer().get_invoices(self.request_a)

        flags = {item['token']: item['has_invoice'] for item in data}
        self.assertEqual(flags, {'BUDGET-1': True, 'BUDGET-2': False, 'INVOICE-1': False})

    def test_documents_without_status_or_type_do_not_fail(self):
        document = self.make_document(self.request_a, 'NO-STATUS')
        Invoice.objects.filter(id=document.id).update(type=None, status=None)

        data = ConnectionRequestSerializer().get_invoices(self.request_a)

        self.assertEqual(len(data), 1)
        self.assertIsNone(data[0]['status_id'])
        self.assertIsNone(data[0]['type_token'])
