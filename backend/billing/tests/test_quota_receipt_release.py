"""Anul·lar o esborrar un rebut de quota allibera la quota; no es pot fer mentre el rebut encara es pot cobrar, i
un rebut anul·lat ja no es torna a activar ni cobrar."""
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile

from billing.models import (
    JoinedPayment, JoinedPaymentStatus, Payment, PaymentRemittance, PaymentRemittanceStatus,
)
from billing.tasks import send_payment_remittances
# S'importen els mòduls de fixtures i no els tests: importats, el carregador els tornaria a executar aquí
from billing.tests import test_commitment_requested_quota as requested
from billing.tests import test_sent_receipt_protection as protection
from contract.models import PaymentType, PiggyBank
from coredata.models import ConfigProject

PAID, PENDING, CANCELLED = protection.PAID, protection.PENDING, protection.CANCELLED


class QuotaReceiptReleaseTests(protection.Base):
    requestable = requested.RequestedQuotaTests.requestable

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        ConfigProject.objects.update_or_create(token='invoice_type_invoice_token', defaults={'value': 'IT_INV'})
        PaymentType.objects.get_or_create(token='BALANCE', defaults={'name': 'Saldo'})
        JoinedPaymentStatus.objects.filter(token='JP_pending').update(is_default=True)

    def patch(self, receipt, status):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.patch(f'/billing/payment/{receipt.id}/', {'status_token': status}, format='json')

    def cancelled(self, index):
        receipt = self.request(index)
        self.patch_status(receipt, CANCELLED)
        return receipt

    def status_token(self, receipt):
        return Payment.objects.get(pk=receipt.pk).status.token

    def joined_with(self, receipt):
        joined = JoinedPayment.objects.create(
            token='05000000001', status=JoinedPaymentStatus.objects.get(token='JP_pending'),
            payment_type=PaymentType.objects.get(token='CARD'), total_final=receipt.amount)
        joined.payments.add(receipt)
        return joined

    def test_cancelling_frees_the_quota_so_it_can_be_requested_again(self):
        self.cancelled(0)

        self.assert_quota(0, 'PC_PENDING', '0')
        self.assertIn(0, [index for index, _ in self.requestable()])
        self.assertEqual(self.bulk_save(0).status_code, 200)

    def test_deleting_frees_the_quota(self):
        receipt = self.request(0)

        self.assertEqual(self.delete(receipt).status_code, 204)

        self.assert_quota(0, 'PC_PENDING', '0')

    def test_a_receipt_of_a_generated_remittance_is_not_cancelled(self):
        receipt = self.request(0)
        PaymentRemittance.objects.create(
            token='REM-GEN', status=PaymentRemittanceStatus.objects.get(token='0')).payments.add(receipt)

        response = self.patch(receipt, CANCELLED)

        self.assertEqual(response.status_code, 409, response.data)
        self.assertIn('has not been sent yet', str(response.data['detail']))
        self.assertEqual(self.status_token(receipt), PENDING)
        self.assert_quota(0, 'PC_CONFIRMED', '0')

    def test_a_receipt_of_a_remittance_sent_without_date_is_not_cancelled(self):
        receipt = self.request(0)
        ConfigProject.objects.update_or_create(token='payment_remittance_status_sent_token', defaults={'value': 'SENT'})
        sent = PaymentRemittanceStatus.objects.create(token='SENT', name='Enviada')
        PaymentRemittance.objects.create(token='REM-SENT', status=sent).payments.add(receipt)

        response = self.patch(receipt, CANCELLED)

        self.assertEqual(response.status_code, 409, response.data)
        self.assertIn('sent to the bank', str(response.data['detail']))
        self.assert_quota(0, 'PC_CONFIRMED', '0')

    def test_a_cancelled_receipt_is_not_reactivated(self):
        receipt = self.cancelled(0)
        # Sense compromís deixaria de ser un rebut de quota i ja es podria reactivar
        response = self.client.patch(f'/billing/payment/{receipt.id}/', {'commitment_deposit': None}, format='json')
        self.assertEqual(response.status_code, 409, response.data)

        for status in (PENDING, PAID):
            self.assertEqual(self.patch(receipt, status).status_code, 409, status)

        self.assertEqual(self.status_token(receipt), CANCELLED)

    def test_a_cancelled_receipt_is_not_joined_nor_collected_with_a_joined_payment(self):
        receipt = self.cancelled(0)

        response = self.client.post('/billing/joined-payment/', {'payments_data': [receipt.id]}, format='json')
        self.assertEqual(response.status_code, 409, response.data)
        self.assertFalse(JoinedPayment.objects.exists())

        # Un agrupat d'abans, que encara el conté
        joined = self.joined_with(receipt)
        response = self.client.patch(
            f'/billing/joined-payment/{joined.id}/', {'status_token': 'JP_paid'}, format='json')
        self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(self.client.delete(f'/billing/joined-payment/{joined.id}/').status_code, 409)

        line = [' '] * 100
        line[30:36] = '111126'
        line[36:48] = '000000010000'
        line[76:87] = joined.token
        content = '\n'.join(['H' * 20, 'T' * 20, ''.join(line), 'S' * 20, 'F' * 20])
        upload = SimpleUploadedFile('retorn.txt', content.encode(), content_type='text/plain')
        response = self.client.put(
            '/billing/bank-return/', {'file': upload, 'is_saving': 'true'}, format='multipart')

        row = response.json()['data'][0]
        self.assertIn('cancelled commitment receipt', row['not_collected_reason'])
        self.assertEqual(JoinedPayment.objects.get(pk=joined.pk).status.token, 'JP_pending')
        self.assertEqual(self.status_token(receipt), CANCELLED)

    def test_a_cancelled_receipt_is_not_moved_to_the_balance(self):
        receipt = self.cancelled(0)
        contract = self.deposit.contract
        contract.piggy_bank = PiggyBank.objects.create(token='PB', amount=Decimal('0'))
        type(contract).objects.filter(pk=contract.pk).update(piggy_bank=contract.piggy_bank)

        response = self.client.post('/billing/bank-return/', {'payments': [receipt.id]}, format='json')

        self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(self.status_token(receipt), CANCELLED)

    def test_cancelling_the_whole_commitment_still_works_and_its_remittance_is_collected(self):
        receipt = self.request(0)
        remittance = PaymentRemittance.objects.create(
            token='REM-GEN', status=PaymentRemittanceStatus.objects.get(token='1'))
        remittance.payments.add(receipt)
        token = ConfigProject.objects.get(token='commitment_deposit_status_cancelled_token').value

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(
                f'/billing/commitment-deposit/{self.deposit.id}/', {'status_token': token}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.status_token(receipt), CANCELLED)

        with self.captureOnCommitCallbacks(execute=True):
            send_payment_remittances([remittance.id], '2026-11-20')

        self.assertEqual(self.status_token(receipt), PAID)
