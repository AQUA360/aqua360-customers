from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from billing.models import Invoice, InvoiceStatus, InvoiceType
from contract.models import ContractRequest
from contract.utils import contract_request_payment_service as service
from contract.utils.contract_request_service import contract_request_validate_data
from contract.utils.contract_service import ContractRequestUnpaidInvoiceError, contract_create
from contract.views.contract_create_view import ContractCreateView
from contract.views.contract_request_finalize_in_place_view import FinalizeContractRequestInPlaceView
from contract.views.contract_request_finalize_view import FinalizeContractRequestView
from contract.views.contract_request_view import ContractRequestCreateContractView
from coredata.models import ConfigProject

RULE = 'contract_request_require_paid_invoice'


def unpaid_errors(contract_request):
    return [e for e in contract_request_validate_data(contract_request) if e == service.UNPAID_INVOICE_ERROR]


class ContractRequestPaymentBlockTest(TestCase):
    """Amb el paràmetre actiu, no es crea el contracte fins que la factura de la sol·licitud està cobrada."""

    @classmethod
    def setUpTestData(cls):
        for token, value in (
            (RULE, 'true'),
            ('invoice_status_paid_token', 'PAID'),
            ('invoice_status_cancelled_token', 'CANCELLED'),
            ('invoice_status_confirmed_token', 'CONFIRMED'),
            ('invoice_type_budget_token', 'BUDGET'),
            ('invoice_type_invoice_token', 'INVOICE'),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={'value': value})
        cls.paid = InvoiceStatus.objects.create(token='PAID', name='Cobrada')
        cls.cancelled = InvoiceStatus.objects.create(token='CANCELLED', name='Cancel·lada')
        cls.confirmed = InvoiceStatus.objects.create(token='CONFIRMED', name='Confirmada')
        cls.budget_type = InvoiceType.objects.create(token='BUDGET', name='Pressupost')
        cls.invoice_type = InvoiceType.objects.create(token='INVOICE', name='Factura')
        cls.user = get_user_model().objects.create_superuser('payment-block-admin', 'payment-block@example.com', 'x')

    def setUp(self):
        self.contract_request = ContractRequest.objects.create(token='CR-PAYMENT-BLOCK')

    def _invoice(self, status=None, type=None, contract_request=None, **kwargs):
        values = dict(total_final=Decimal('10.00'), left_to_pay=Decimal('10.00'))
        values.update(kwargs)
        invoice = Invoice(
            contract_request=contract_request or self.contract_request,
            status=status or self.confirmed,
            type=type or self.invoice_type,
            **values,
        )
        # Els senyals de factura (cobrament, cancel·lació, Verifactu) no són l'objecte d'aquestes proves.
        invoice._skip_signal_updating_verifactu = True
        invoice.save()
        return invoice

    def _set_rule(self, value):
        ConfigProject.objects.filter(token=RULE).update(value=value)

    # --- Servei i validació -------------------------------------------------

    def test_error_text_does_not_hit_frontend_step_keywords(self):
        text = service.UNPAID_INVOICE_ERROR.lower()
        for word in ('pagament', 'client', 'ús', 'titular', 'persona', 'adreça', 'banc', 'iban',
                     'comptador', 'ordre', 'tarifa', 'baixa', 'lectura', 'sol·licitant',
                     'tipus de sol·licitud', 'compte', 'compta', 'use', 'order', 'company'):
            self.assertNotIn(word, text)

    def test_disabled_rule_does_not_report(self):
        self._invoice()
        for value in ('false', '', 'no'):
            self._set_rule(value)
            self.assertEqual(unpaid_errors(self.contract_request), [])

    def test_enabled_without_invoices_passes(self):
        self.assertEqual(unpaid_errors(self.contract_request), [])

    def test_only_budget_passes(self):
        self._invoice(type=self.budget_type)
        self.assertEqual(unpaid_errors(self.contract_request), [])

    def test_unpaid_final_invoice_blocks(self):
        self._invoice()
        self.assertEqual(unpaid_errors(self.contract_request), [service.UNPAID_INVOICE_ERROR])

    def test_budget_does_not_unlock_unpaid_invoice(self):
        self._invoice(type=self.budget_type, status=self.paid)
        self._invoice()
        self.assertEqual(len(unpaid_errors(self.contract_request)), 1)

    def test_partially_paid_invoice_blocks(self):
        self._invoice(left_to_pay=Decimal('4.00'))
        self.assertEqual(len(unpaid_errors(self.contract_request)), 1)

    def test_paid_invoice_passes(self):
        self._invoice(status=self.paid, left_to_pay=Decimal('0.00'))
        self.assertEqual(unpaid_errors(self.contract_request), [])

    def test_cancelled_inactive_and_suppressed_invoices_are_ignored(self):
        self._invoice(status=self.cancelled)
        self._invoice(is_active=False)
        self._invoice(is_suppressed=True)
        self.assertEqual(unpaid_errors(self.contract_request), [])

    def test_rectifying_invoice_is_ignored(self):
        original = self._invoice(status=self.paid)
        self._invoice(parent_invoice=original, total_final=Decimal('-10.00'))
        self.assertEqual(unpaid_errors(self.contract_request), [])

    def test_invoice_of_other_request_is_ignored(self):
        other = ContractRequest.objects.create(token='CR-PAYMENT-BLOCK-OTHER')
        self._invoice(contract_request=other)
        self.assertEqual(unpaid_errors(self.contract_request), [])

    # --- Guard de contract_create -------------------------------------------

    def test_contract_create_guard_raises_without_writing(self):
        self._invoice()
        with patch('contract.utils.contract_service._contract_create_locked') as locked:
            with self.assertRaises(ContractRequestUnpaidInvoiceError) as ctx:
                contract_create(self.user, self.contract_request.id)
        locked.assert_not_called()
        self.assertEqual(ctx.exception.errors, [service.UNPAID_INVOICE_ERROR])

    def test_contract_create_guard_inactive_rule_goes_on(self):
        self._invoice()
        self._set_rule('false')
        with patch('contract.utils.contract_service._contract_create_locked', return_value='contract') as locked:
            self.assertEqual(contract_create(self.user, self.contract_request.id), 'contract')
        locked.assert_called_once()

    # --- Vistes -------------------------------------------------------------

    def _put(self, view, url, request_id):
        request = APIRequestFactory().put(url)
        force_authenticate(request, user=self.user)
        return view.as_view()(request, **{self._kwarg(view): request_id})

    @staticmethod
    def _kwarg(view):
        return 'id' if view is ContractRequestCreateContractView else 'contract_request_id'

    def test_finalize_responds_400_with_error(self):
        self._invoice()
        response = self._put(FinalizeContractRequestView, '/finalize/', self.contract_request.id)
        self.assertEqual(response.status_code, 400)
        self.assertIn(service.UNPAID_INVOICE_ERROR, response.data['errors'])

    def test_finalize_in_place_change_of_name_is_blocked_too(self):
        self.contract_request.is_change_of_name = True
        self.contract_request.save()
        self._invoice()
        response = self._put(FinalizeContractRequestInPlaceView, '/finalize-in-place/', self.contract_request.id)
        self.assertEqual(response.status_code, 400)
        self.assertIn(service.UNPAID_INVOICE_ERROR, response.data['errors'])

    def test_request_create_contract_view_responds_400(self):
        self._invoice()
        response = self._put(ContractRequestCreateContractView, '/create-contract/', self.contract_request.id)
        self.assertEqual(response.status_code, 400)
        self.assertIn(service.UNPAID_INVOICE_ERROR, response.data['errors'])

    def test_contract_create_view_responds_400_not_500(self):
        self._invoice()
        response = self._put(ContractCreateView, '/contract-create/', self.contract_request.id)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['errors'], [service.UNPAID_INVOICE_ERROR])

    def test_finalize_safety_net_converts_guard_error_to_400(self):
        # Si la validació no l'ha vist però el guard de contract_create sí, tampoc acaba en 500.
        with patch('contract.utils.contract_request_service.contract_request_validate_data', return_value=[]), \
             patch('contract.views.contract_request_finalize_view.contract_request_finalize',
                   side_effect=ContractRequestUnpaidInvoiceError([service.UNPAID_INVOICE_ERROR])):
            response = self._put(FinalizeContractRequestView, '/finalize/', self.contract_request.id)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['errors'], [service.UNPAID_INVOICE_ERROR])
