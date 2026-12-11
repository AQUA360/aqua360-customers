from decimal import Decimal

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import ProtectedError
from django.test import TestCase
from rest_framework.test import APIClient

from billing.models import JoinedPayment, JoinedPaymentStatus
from billing.utils.invoice_service import USE_EXPLOITATION_TOKEN_FOR_PAYMENT_CONFIG
from billing.utils.joined_payment_service import generate_joined_payment_id
from claimrequest.models import ClaimRequest, ClaimRequestStatus
from coredata.models import ConfigProject


def _config(token, value):
    ConfigProject.objects.update_or_create(token=token, defaults={'value': value})


class TestJoinedPaymentNumber(TestCase):
    """Els números de referència dels pagaments agrupats no es reutilitzen mai."""

    def setUp(self):
        _config(USE_EXPLOITATION_TOKEN_FOR_PAYMENT_CONFIG, 'false')

    def test_number_is_not_reused_after_deleting_joined_payments(self):
        """Esborrar l'últim agrupat (sense reclamació) no fa que se'n torni a assignar el número."""
        first = generate_joined_payment_id('05')
        JoinedPayment.objects.create(token=first, number=first)
        second = generate_joined_payment_id('05')
        JoinedPayment.objects.create(token=second, number=second)
        self.assertEqual(second, '05' + str(int(first[2:]) + 1).zfill(9))

        JoinedPayment.objects.filter(token=second).delete()
        third = generate_joined_payment_id('05')
        self.assertNotEqual(third, second)
        self.assertGreater(int(third[2:]), int(second[2:]))

    def test_counter_starts_after_existing_numbers(self):
        """Si ja hi ha agrupats sense comptador, el primer número nou continua després del màxim."""
        JoinedPayment.objects.create(token='05000000010', number='05000000010')
        self.assertEqual(generate_joined_payment_id('05'), '05000000011')
        self.assertEqual(generate_joined_payment_id('05'), '05000000012')


class TestClaimRequestCancelInsteadOfDelete(TestCase):
    """Una reclamació no s'esborra: es cancel·la i es veu cancel·lada."""

    def setUp(self):
        self.user = User.objects.create_superuser('admin-test', 'a@example.com', 'pw')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.pending = ClaimRequestStatus.objects.create(token='cr-pending', name='Pendent')
        self.cancelled = ClaimRequestStatus.objects.create(token='cr-cancelled', name='Cancel·lada')
        self.finalized = ClaimRequestStatus.objects.create(token='cr-finalized', name='Finalitzada')
        _config('claim_request_status_cancelled_token', 'cr-cancelled')
        _config('claim_request_status_finalized_token', 'cr-finalized')
        self.jp_pending = JoinedPaymentStatus.objects.create(token='1', name='Pendent')
        self.jp_paid = JoinedPaymentStatus.objects.create(token='0', name='Pagat')
        self.jp_cancelled = JoinedPaymentStatus.objects.create(token='-2', name='Anul·lat')
        _config('joined_payment_status_pending_token', '1')
        _config('joined_payment_status_expired_token', '-1')
        _config('joined_payment_status_cancelled_token', '-2')
        self.claim = ClaimRequest.objects.create(token='CR-1', status=self.pending)
        self.open_jp = JoinedPayment.objects.create(
            token='05000000001', number='05000000001', status=self.jp_pending,
            claim_request=self.claim, total_final=Decimal('10'))
        self.paid_jp = JoinedPayment.objects.create(
            token='05000000002', number='05000000002', status=self.jp_paid,
            claim_request=self.claim, total_final=Decimal('5'))

    def test_delete_endpoint_is_not_allowed(self):
        response = self.client.delete(f'/claimrequest/claim-request/{self.claim.id}/')
        self.assertEqual(response.status_code, 405)
        self.assertTrue(ClaimRequest.objects.filter(pk=self.claim.pk).exists())
        self.assertEqual(JoinedPayment.objects.filter(claim_request=self.claim).count(), 2)

    def test_model_delete_is_blocked(self):
        for attempt in (
            lambda: self.claim.delete(),
            lambda: ClaimRequest.objects.filter(pk=self.claim.pk).delete(),
            lambda: JoinedPayment.objects.filter(claim_request=self.claim).delete(),
        ):
            with self.assertRaises(ProtectedError), transaction.atomic():
                attempt()
        self.assertEqual(JoinedPayment.objects.filter(claim_request=self.claim).count(), 2)

    def test_cancel_marks_claim_and_open_joined_payments(self):
        response = self.client.post(f'/claimrequest/claim-request/{self.claim.id}/cancel/')
        self.assertEqual(response.status_code, 200)
        self.claim.refresh_from_db()
        self.open_jp.refresh_from_db()
        self.paid_jp.refresh_from_db()
        self.assertEqual(self.claim.status, self.cancelled)
        self.assertEqual(self.open_jp.status, self.jp_cancelled)
        self.assertEqual(self.paid_jp.status, self.jp_paid)

        again = self.client.post(f'/claimrequest/claim-request/{self.claim.id}/cancel/')
        self.assertEqual(again.status_code, 400)

    def test_finalized_claim_cannot_be_cancelled(self):
        self.claim.status = self.finalized
        self.claim.save()
        response = self.client.post(f'/claimrequest/claim-request/{self.claim.id}/cancel/')
        self.assertEqual(response.status_code, 400)
