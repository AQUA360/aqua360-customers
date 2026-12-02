from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from contract.models import Contract
from coredata.models import ConfigProject
from service.models import SupplyPoint


class ExcludeCancelledInvoiceFromClaimTests(TestCase):
    """Treure de les gestions d'impagats obertes una factura que s'anul·la o s'abona."""

    def setUp(self):
        from billing.models import Invoice, JoinedPayment, JoinedPaymentStatus, Payment, PaymentStatus
        from claimrequest.models import ClaimRequest, ClaimRequestPayment, ClaimRequestStatus

        # Els signals de contracte, factura i pagament llegeixen aquests valors en desar.
        for token, value in (
            ('contract_terminated_status', '99'),
            ('payment_status_paid_token', '0'),
            ('payment_status_expired_token', '-1'),
            ('payment_status_returned_token', '-2'),
            ('payment_status_payoff_token', '-4'),
            ('payment_status_cancelled_token', '-6'),
            ('payment_status_dropped_token', '-7'),
            ('payment_status_pending_token', '1'),
            ('payment_status_piggy_token', '5'),
            ('invoice_status_paid_token', 'PAID'),
            ('invoice_status_cancelled_token', 'CANCELLED'),
            ('invoice_status_dropped_token', 'DROPPED'),
            ('claim_request_status_pending_token', 'CR-PENDING'),
            ('claim_request_status_accepted_token', 'CR-ACCEPTED'),
            ('claim_request_status_finalized_token', 'CR-FINALIZED'),
            ('claim_request_status_cancelled_token', 'CR-CANCELLED'),
            ('joined_payment_status_pending_token', 'JP-PENDING'),
            ('joined_payment_status_expired_token', 'JP-EXPIRED'),
            ('joined_payment_status_cancelled_token', 'JP-CANCELLED'),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={'value': value})

        self.pending = ClaimRequestStatus.objects.create(token='CR-PENDING', name='Pendent')
        self.finalized = ClaimRequestStatus.objects.create(token='CR-FINALIZED', name='Finalitzada')
        ClaimRequestStatus.objects.create(token='CR-CANCELLED', name='Cancel·lada')
        self.jp_pending = JoinedPaymentStatus.objects.create(token='JP-PENDING', name='Pendent')
        self.jp_cancelled = JoinedPaymentStatus.objects.create(token='JP-CANCELLED', name='Anul·lat')
        self.expired = PaymentStatus.objects.get_or_create(token='-1', defaults={'name': 'Vençut'})[0]

        self.contract = Contract.objects.create(
            token='C-EXCL', supply_point_default=SupplyPoint.objects.create(token='SP-EXCL'),
        )
        self.claim = ClaimRequest.objects.create(token='CR-EXCL', name='Gestió', status=self.pending)

        def claim_invoice(amount, claim=None, claim_step=None):
            invoice = Invoice.objects.create(contract=self.contract, token=f'INV-{Invoice.objects.count()}')
            payment = Payment.objects.create(invoice=invoice, status=self.expired, amount=amount)
            ClaimRequestPayment.objects.create(
                claim_request=claim or self.claim, payment=payment, contract=self.contract, claim_step=claim_step,
            )
            return invoice, payment

        self.claim_invoice = claim_invoice
        self.invoice, self.payment = claim_invoice(30)

        self.joined_payment = JoinedPayment.objects.create(
            token='JP-1', status=self.jp_pending, claim_request=self.claim, contract=self.contract, total_final=30,
        )
        self.joined_payment.payments.add(self.payment)

    def _claim_payment(self, payment):
        from claimrequest.models import ClaimRequestPayment
        return ClaimRequestPayment.objects.get(payment=payment)

    def test_open_claims_lists_the_claim_of_the_invoice(self):
        from claimrequest.utils.claim_invoice_exclusion_service import invoice_open_claims

        claims = invoice_open_claims(self.invoice)

        self.assertEqual(claims, [{
            'id': self.claim.id, 'token': 'CR-EXCL', 'name': 'Gestió',
            'has_expenses': False, 'has_other_payments': False,
        }])

    def test_open_claims_warns_of_expenses_that_stay_in_the_claim(self):
        from claimrequest.models import ClaimRequestStep
        from claimrequest.utils.claim_invoice_exclusion_service import invoice_open_claims

        step = ClaimRequestStep.objects.create(claim_request=self.claim)
        self.claim_invoice(5, claim_step=step)

        claim = invoice_open_claims(self.invoice)[0]

        self.assertTrue(claim['has_expenses'])
        self.assertTrue(claim['has_other_payments'])

    def test_closed_claims_and_excluded_payments_are_not_listed(self):
        from claimrequest.models import ClaimRequest
        from claimrequest.utils.claim_invoice_exclusion_service import invoice_open_claims

        closed = ClaimRequest.objects.create(token='CR-CLOSED', status=self.finalized)
        invoice, _ = self.claim_invoice(10, claim=closed)
        self.assertEqual(invoice_open_claims(invoice), [])

        claim_payment = self._claim_payment(self.payment)
        claim_payment.is_excluded = True
        claim_payment.save()
        self.assertEqual(invoice_open_claims(self.invoice), [])

    def test_exclusion_logs_cancels_the_empty_joined_payment_and_finalizes_the_claim(self):
        from logger.models import LogClaimRequestContractChange, LogJoinedPaymentStatusChange
        from claimrequest.utils.claim_invoice_exclusion_service import exclude_invoice_from_open_claims

        self.assertEqual(exclude_invoice_from_open_claims(self.invoice), 1)

        self.assertTrue(self._claim_payment(self.payment).is_excluded)
        self.assertTrue(LogClaimRequestContractChange.objects.filter(
            object=self.claim, deleted_contract=self.contract,
        ).exists())
        self.joined_payment.refresh_from_db()
        self.assertEqual(self.joined_payment.status, self.jp_cancelled)
        self.assertEqual(self.joined_payment.payments.count(), 0)
        self.assertTrue(LogJoinedPaymentStatusChange.objects.filter(
            object=self.joined_payment, current_status=self.jp_cancelled,
        ).exists())
        self.claim.refresh_from_db()
        self.assertEqual(self.claim.status, self.finalized)

    def test_exclusion_recalculates_a_joined_payment_with_other_payments(self):
        from claimrequest.utils.claim_invoice_exclusion_service import exclude_invoice_from_open_claims

        other_invoice, other_payment = self.claim_invoice(12)
        self.joined_payment.payments.add(other_payment)

        exclude_invoice_from_open_claims(self.invoice)

        self.joined_payment.refresh_from_db()
        self.assertEqual(self.joined_payment.status, self.jp_pending)
        self.assertEqual(list(self.joined_payment.payments.all()), [other_payment])
        self.assertEqual(self.joined_payment.total_final, 12)
        self.assertFalse(self._claim_payment(other_payment).is_excluded)
        self.claim.refresh_from_db()
        self.assertEqual(self.claim.status, self.pending)

    def test_exclusion_leaves_closed_claims_alone(self):
        from claimrequest.utils.claim_invoice_exclusion_service import exclude_invoice_from_open_claims

        self.claim.status = self.finalized
        self.claim.save()

        self.assertEqual(exclude_invoice_from_open_claims(self.invoice), 0)
        self.assertFalse(self._claim_payment(self.payment).is_excluded)
        self.joined_payment.refresh_from_db()
        self.assertEqual(self.joined_payment.status, self.jp_pending)

    def _suppress(self, exclude_from_claims):
        from unittest.mock import patch
        from billing.models import InvoiceStatus, PaymentStatus
        from billing.utils.invoice_suppression_service import suppress_invoice

        InvoiceStatus.objects.get_or_create(token='CANCELLED', defaults={'name': 'Abonada'})
        InvoiceStatus.objects.get_or_create(token='DROPPED', defaults={'name': 'Anul·lada'})
        for token, name in (('0', 'Pagat'), ('-2', 'Retornat'), ('-4', 'Abonament'),
                            ('-6', 'Abonat'), ('-7', 'Anul·lat'), ('1', 'Pendent')):
            PaymentStatus.objects.get_or_create(token=token, defaults={'name': name})

        # L'abonament (FR) no és el que es prova aquí
        with patch('billing.utils.invoice_suppression_service.return_invoice'):
            suppress_invoice(self.invoice, None, exclude_from_claims=exclude_from_claims)

    def test_suppress_invoice_excludes_it_from_the_claim_only_when_asked(self):
        self._suppress(exclude_from_claims=False)
        self.assertFalse(self._claim_payment(self.payment).is_excluded)

        self._suppress(exclude_from_claims=True)
        self.assertTrue(self._claim_payment(self.payment).is_excluded)

    def test_open_claims_endpoint(self):
        client = APIClient()
        client.force_authenticate(User.objects.create_superuser('admin-excl', 'admin@test.local', 'x'))

        response = client.get(f'/billing/invoice/{self.invoice.id}/open-claims/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual([claim['token'] for claim in response.data['results']], ['CR-EXCL'])

    def test_paid_invoices_do_not_keep_the_contract_in_the_claim(self):
        from billing.models import PaymentStatus
        from claimrequest.utils.claim_invoice_exclusion_service import invoice_open_claims

        from billing.models import Payment

        _, other_payment = self.claim_invoice(8)
        # Sense signals: aquí només compta l'estat del pagament
        Payment.objects.filter(id=other_payment.id).update(
            status=PaymentStatus.objects.get_or_create(token='0', defaults={'name': 'Pagat'})[0],
        )

        self.assertFalse(invoice_open_claims(self.invoice)[0]['has_other_payments'])

        self.claim_invoice(12)
        self.assertTrue(invoice_open_claims(self.invoice)[0]['has_other_payments'])

    def test_creating_an_invoice_ignores_exclude_from_claims(self):
        from billing.serializers.invoice_serializer import InvoiceFullSerializer

        invoice = InvoiceFullSerializer().create({'contract': self.contract, 'exclude_from_claims': True})

        self.assertEqual(invoice.contract, self.contract)
