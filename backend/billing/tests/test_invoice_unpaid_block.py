from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from contract.models import Contract
from coredata.models import ConfigProject
from service.models import SupplyPoint


class InvoiceUnpaidBlockTests(TestCase):
    """Factures bloquejades per a la gestió d'impagats."""

    def setUp(self):
        from billing.models import Invoice, Payment, PaymentStatus
        from claimrequest.models import ClaimRequestStatus

        for token, value in (
            ('contract_active_token', 'ACTIVE'),
            ('contract_terminated_status', '99'),
            ('payment_status_paid_token', '0'),
            ('payment_status_expired_token', '-1'),
            ('payment_status_returned_token', '-2'),
            ('invoice_status_paid_token', 'PAID'),
            ('invoice_status_cancelled_token', 'CANCELLED'),
            ('invoice_status_dropped_token', 'DROPPED'),
            ('payment_status_payoff_token', '-4'),
            ('payment_status_cancelled_token', '-6'),
            ('payment_status_dropped_token', '-7'),
            ('payment_status_pending_token', '1'),
            ('payment_status_piggy_token', '5'),
            ('claim_request_status_pending_token', 'CR-PENDING'),
            ('claim_request_status_accepted_token', 'CR-ACCEPTED'),
            ('claim_request_status_finalized_token', 'CR-FINALIZED'),
            ('claim_request_status_cancelled_token', 'CR-CANCELLED'),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={'value': value})

        self.pending = ClaimRequestStatus.objects.create(token='CR-PENDING', name='Pendent')
        ClaimRequestStatus.objects.create(token='CR-FINALIZED', name='Finalitzada')
        expired = PaymentStatus.objects.get_or_create(token='-1', defaults={'name': 'Vençut'})[0]

        self.contract = Contract.objects.create(
            token='C-BLOCK', supply_point_default=SupplyPoint.objects.create(token='SP-BLOCK'),
        )
        self.invoice = Invoice.objects.create(contract=self.contract, token='INV-BLOCK')
        self.payment = Payment.objects.create(invoice=self.invoice, status=expired, amount=30)

        self.user = User.objects.create_superuser('admin-block', 'admin@test.local', 'x')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _block(self, blocked=True, **extra):
        return self.client.put(
            '/billing/invoice/unpaid-block/',
            {'invoice_ids': [self.invoice.id], 'blocked': blocked, **extra},
            format='json',
        )

    def _open_claim(self):
        from claimrequest.models import ClaimRequest, ClaimRequestPayment

        claim = ClaimRequest.objects.create(token='CR-BLOCK', status=self.pending)
        claim_payment = ClaimRequestPayment.objects.create(
            claim_request=claim, payment=self.payment, contract=self.contract,
        )
        return claim, claim_payment

    def test_block_records_who_when_and_why_and_unblock_clears_it(self):
        self.assertEqual(self._block(reason='Acord de pagament').data, {'updated': 1})
        self.invoice.refresh_from_db()
        self.assertTrue(self.invoice.is_unpaid_blocked)
        self.assertEqual(self.invoice.unpaid_block_reason, 'Acord de pagament')
        self.assertEqual(self.invoice.unpaid_blocked_by, self.user)
        self.assertIsNotNone(self.invoice.unpaid_blocked_at)

        self.assertEqual(self._block(blocked=False).data, {'updated': 1})
        self.invoice.refresh_from_db()
        self.assertFalse(self.invoice.is_unpaid_blocked)
        self.assertIsNone(self.invoice.unpaid_blocked_by)

    def test_block_needs_change_permission(self):
        self.client.force_authenticate(User.objects.create_user('viewer-block', password='x'))

        self.assertEqual(self._block().status_code, 403)

    def test_invoice_in_open_claim_is_only_blocked_when_confirmed(self):
        claim, claim_payment = self._open_claim()

        response = self._block()

        self.assertEqual(response.status_code, 409)
        self.assertEqual([row['id'] for row in response.data['claims']], [claim.id])
        self.invoice.refresh_from_db()
        self.assertFalse(self.invoice.is_unpaid_blocked)

        self.assertEqual(self._block(exclude_from_claims=True).data, {'updated': 1})
        claim_payment.refresh_from_db()
        self.assertTrue(claim_payment.is_excluded)

    def test_creating_a_claim_ignores_blocked_invoices(self):
        from rest_framework.exceptions import ValidationError
        from claimrequest.models import ClaimRequest
        from claimrequest.serializers.claim_request_save_serializer import ClaimRequestSaveSerializer
        from claimrequest.utils.claim_request_service import is_claimable_contract
        from contract.models import ContractStatus

        # Sense bloqueig el contracte es pot reclamar: el rebuig és només pel bloqueig
        self.contract.status = ContractStatus.objects.create(token='ACTIVE', name='Alta')
        self.contract.save()
        self.assertTrue(is_claimable_contract(self.contract, 'ACTIVE'))

        self._block()

        with self.assertRaises(ValidationError):
            ClaimRequestSaveSerializer().create({'payment_ids': [self.payment.id], 'ignore_payment_ids': [],
                                                 'ignore_contract_ids': []})
        self.assertFalse(ClaimRequest.objects.exists())

    def test_blocked_invoice_cannot_be_included_again_in_a_claim(self):
        claim, claim_payment = self._open_claim()
        self._block(exclude_from_claims=True)
        claim.refresh_from_db()
        claim.status = self.pending
        claim.save()

        self.client.post(
            '/claimrequest/claim-request-manage/exclude-contract/',
            {'request_id': claim.id, 'contract_ids': [self.contract.id], 'include': True},
            format='json',
        )

        claim_payment.refresh_from_db()
        self.assertTrue(claim_payment.is_excluded)

    def test_filter_and_save_serializer_cannot_change_the_block(self):
        from billing.filter.invoice_filter import InvoiceFilter
        from billing.models import Invoice
        from billing.serializers.invoice_serializer import InvoiceFullSerializer

        serializer = InvoiceFullSerializer(self.invoice, data={'is_unpaid_blocked': True}, partial=True)
        serializer.is_valid(raise_exception=True)
        self.assertNotIn('is_unpaid_blocked', serializer.validated_data)

        self._block()
        free = Invoice.objects.create(contract=self.contract, token='INV-FREE')
        for value, expected in (('true', self.invoice), ('false', free)):
            filtered = InvoiceFilter({'is_unpaid_blocked': value}, queryset=Invoice.objects.all()).qs
            self.assertEqual(list(filtered), [expected])
