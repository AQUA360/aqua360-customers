"""Un rebut que és al fitxer d'una remesa enviada no es torna a remesar; els rebuts cobrats, retornats o enviats
al banc no s'esborren."""
import threading
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.models.signals import post_save
from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient

from billing.models import (
    Invoice, InvoiceStatus, JoinedPayment, JoinedPaymentStatus, Payment, PaymentMovement, PaymentRemittance, PaymentRemittanceReturn,
    PaymentRemittanceStatus,
)
# S'importen els mòduls de fixtures i no els tests: importats, el carregador els tornaria a executar aquí
from billing.tasks import generate_sepa_document, regenerate_sepa_file, send_payment_remittances
from billing.tests import test_commitment_auto_close as auto_close
from billing.tests import test_commitment_requested_quota as requested
from billing.utils.payment_service import reconnect_payment_signals
from billing.views.sepa_payment_document_generate_view import RequestData, get_sepa_payments_and_batches
from contract.models import PaymentType
from coredata.models import ConfigProject
from service.models import CompanyBank

PAID, PENDING, RETURNED, CANCELLED, PIGGY = '0', '1', '-2', '-6', '5'
REQUESTED_PAYMENT_TYPE = 'DIRECT_DEBIT'


@override_settings(LANGUAGE_CODE='en')
class Base(auto_close.Fixtures, TestCase):
    new_deposit = requested.RequestedQuotaTests.new_deposit
    bulk_save = requested.RequestedQuotaTests.bulk_save
    collect = requested.RequestedQuotaTests.collect
    return_receipt = requested.RequestedQuotaTests.return_receipt
    remit = requested.RequestedQuotaTests.remit
    undo_remittance = requested.RequestedQuotaTests.undo_remittance
    quota = requested.RequestedQuotaTests.quota
    assert_quota = requested.RequestedQuotaTests.assert_quota

    @classmethod
    def setUpTestData(cls):
        requested.RequestedQuotaTests.setUpTestData.__func__(cls)

    def setUp(self):
        reconnect_payment_signals()
        self.addCleanup(reconnect_payment_signals)
        self.user = get_user_model().objects.create_superuser('protect-user', 'protect@example.com', 'x')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.new_deposit('100.00', '100.00', '100.00')

    def request(self, index):
        response = self.bulk_save(index, method=REQUESTED_PAYMENT_TYPE)
        self.assertEqual(response.status_code, 200, response.data)
        return Payment.objects.filter(commitment_deposit=self.deposit).order_by('-id').first()

    def sent(self, *receipts, token='REM-SENT', **data):
        """Remesa enviada els rebuts de la qual no s'han processat."""
        remittance = PaymentRemittance.objects.create(
            token=token, sent_at=date(2026, 11, 20), status=PaymentRemittanceStatus.objects.get(token='1'), **data)
        remittance.payments.set(receipts)
        return remittance

    def remittable(self, **data):
        payments, _, _ = get_sepa_payments_and_batches(RequestData({'payments_type': 'commitment', **data}))
        return set(payments.values_list('id', flat=True))

    def set_status(self, receipt, status):
        Payment.objects.filter(pk=receipt.pk).update(status=self.payment_status[status])

    def patch_status(self, receipt, status):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(
                f'/billing/payment/{receipt.id}/', {'status_token': status}, format='json')
        self.assertEqual(response.status_code, 200, response.data)

    def delete(self, receipt):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.delete(f'/billing/payment/{receipt.id}/')


class SentReceiptRemittanceTests(Base):

    def test_a_receipt_of_a_sent_remittance_without_outcome_is_not_remitted_again(self):
        failed, free = self.request(0), self.request(1)
        self.sent(failed)

        self.assertEqual(self.remittable(), {free.id})

    def test_the_summary_warns_about_the_excluded_receipts(self):
        failed, free = self.request(0), self.request(1)
        self.sent(failed)
        Payment.objects.filter(pk=free.pk).update(customer_token_final='12345678Z')

        response = self.client.put(
            '/billing/sepa-document-generate/', {'payments_type': 'commitment'}, format='json')

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['total_invoices'], 1)
        self.assertEqual(data['routing_warnings'],
                         [{'code': 'payment_already_sent', 'count': 1, 'payments': [failed.id]}])

    def test_a_returned_receipt_can_be_remitted_again(self):
        receipt = self.request(0)
        self.remit(receipt)
        self.return_receipt(receipt)

        self.assertIn(receipt.id, self.remittable())

    def test_failing_in_a_second_remittance_blocks_it_again(self):
        receipt = self.request(0)
        self.remit(receipt)
        self.return_receipt(receipt)
        self.sent(receipt, token='REM-SECOND')

        self.assertNotIn(receipt.id, self.remittable())

    def test_a_receipt_in_a_bank_return_file_can_be_remitted_again(self):
        receipt = self.request(0)
        self.sent(receipt)
        PaymentRemittanceReturn.objects.create(token='RET').payments.add(receipt)

        self.assertIn(receipt.id, self.remittable())

    def test_a_receipt_of_a_sent_transfer_remittance_is_not_transferred_again(self):
        invoice = Invoice.objects.bulk_create([Invoice(token='INV-NEG', total_final=Decimal('-20.00'))])[0]
        refund = Payment.objects.create(
            token='REFUND', invoice=invoice, amount=Decimal('-20.00'), status=self.payment_status[PENDING],
            payment_type_token='BANK_TRANSFER')
        self.assertIn(refund.id, self.remittable(payments_type='return'))

        self.sent(refund, is_return=True)

        self.assertNotIn(refund.id, self.remittable(payments_type='return'))

    def test_an_undone_remittance_frees_its_receipts(self):
        receipt = self.request(0)
        self.remit(receipt)
        self.undo_remittance()

        self.assertIn(receipt.id, self.remittable())

    def test_the_api_does_not_add_receipts_to_a_remittance(self):
        failed = self.request(0)
        self.sent(failed)
        other = PaymentRemittance.objects.create(token='REM-NEW')

        response = self.client.patch(
            f'/billing/payment-remittance/{other.id}/', {'payments': [failed.id]}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertFalse(other.payments.exists())

    def test_a_sent_receipt_cannot_be_marked_for_remittance(self):
        failed = self.request(0)
        self.sent(failed)

        response = self.client.patch(
            f'/billing/payment/{failed.id}/', {'is_marked_for_remittance': True}, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertIn('already in a file sent to the bank', str(response.data['error']))

    def test_values_that_drf_reads_as_true_do_not_mark_a_sent_receipt(self):
        failed = self.request(0)
        self.sent(failed)

        for value in (1, '1', 'yes', 'on'):
            response = self.client.patch(
                f'/billing/payment/{failed.id}/', {'is_marked_for_remittance': value}, format='json')

            self.assertEqual(response.status_code, 400, repr(value))
            self.assertFalse(Payment.objects.get(pk=failed.pk).is_marked_for_remittance, repr(value))

    def test_loading_again_the_return_of_another_remittance_is_not_an_outcome(self):
        receipt = self.request(0)
        self.sent(receipt, token='REM-A')
        PaymentRemittanceReturn.objects.create(token='REM-A').payments.add(receipt)
        self.set_status(receipt, RETURNED)
        self.sent(receipt, token='REM-B')

        PaymentRemittanceReturn.objects.create(token='REM-A').payments.add(receipt)

        self.assertNotIn(receipt.id, self.remittable())

        PaymentRemittanceReturn.objects.create(token='REM-B').payments.add(receipt)

        self.assertIn(receipt.id, self.remittable())

    def test_an_old_returned_receipt_without_trace_is_not_remitted_again(self):
        receipt = self.request(0)
        self.set_status(receipt, RETURNED)
        Payment.objects.filter(pk=receipt.pk).update(customer_token_final='12345678Z')
        self.sent(receipt)

        self.assertNotIn(receipt.id, self.remittable())
        response = self.client.put(
            '/billing/sepa-document-generate/', {'payments_type': 'commitment'}, format='json')
        self.assertEqual(response.json()['routing_warnings'],
                         [{'code': 'payment_already_sent', 'count': 1, 'payments': [receipt.id]}])

    def test_a_returned_receipt_remitted_again_and_failed_stays_blocked(self):
        receipt = self.request(0)
        self.remit(receipt)
        self.return_receipt(receipt)
        with mock.patch.object(Payment, 'save', side_effect=RuntimeError('worker')):
            self.remit_again(receipt)

        self.assertEqual(Payment.objects.get(pk=receipt.pk).status.token, RETURNED)
        self.assertNotIn(receipt.id, self.remittable())

    def remit_again(self, receipt):
        remittance = self.sent(receipt, token='REM-AGAIN')
        with self.captureOnCommitCallbacks(execute=True):
            send_payment_remittances([remittance.id], '2026-11-21')

    def test_an_old_returned_receipt_with_trace_or_two_remittances_stays_blocked(self):
        twice, moved, pending = self.request(0), self.request(1), self.request(2)
        for receipt in (twice, moved):
            self.set_status(receipt, RETURNED)
        self.sent(twice)
        self.sent(twice, token='REM-TWICE')
        self.sent(moved, pending, token='REM-MOVED')
        PaymentMovement.objects.create(payment=moved, is_active=False)

        self.assertEqual(self.remittable() & {twice.id, moved.id, pending.id}, set())


class ReceiptDeleteTests(Base):

    def assert_rejected(self, receipt, message):
        response = self.delete(receipt)
        self.assertEqual(response.status_code, 409, getattr(response, 'data', None))
        self.assertIn(message, str(response.data['detail']))
        self.assertTrue(Payment.objects.filter(pk=receipt.pk).exists())

    def test_a_paid_receipt_is_not_deleted(self):
        receipt = self.request(0)
        self.collect(receipt)

        self.assert_rejected(receipt, 'collected')
        self.set_status(receipt, PIGGY)
        self.assert_rejected(receipt, 'collected')

    def test_a_collected_receipt_cancelled_afterwards_is_not_deleted(self):
        receipt = self.request(0)
        self.collect(receipt)
        self.set_status(receipt, CANCELLED)

        self.assert_rejected(receipt, 'collected')

    def test_excluding_a_pre_invoice_still_deletes_its_receipt(self):
        ConfigProject.objects.update_or_create(token='invoice_status_pending_token', defaults={'value': 'IS_pending'})
        invoice = Invoice.objects.bulk_create([Invoice(
            token='PRE', status=InvoiceStatus.objects.get(token='IS_pending'), total_final=Decimal('50.00'))])[0]
        receipt = Payment.objects.create(
            token='PRE-R', invoice=invoice, amount=Decimal('50.00'), status=self.payment_status[PENDING])

        response = self.client.post('/billing/invoice/exclude/', {'invoice_id': invoice.id}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(Payment.objects.filter(pk=receipt.pk).exists())

    def test_a_returned_receipt_is_not_deleted(self):
        receipt = self.request(0)
        self.collect(receipt)
        self.return_receipt(receipt)

        self.assert_rejected(receipt, 'returned')
        # Encara que després se n'hagi canviat l'estat
        self.set_status(receipt, PENDING)
        self.assert_rejected(receipt, 'returned')

    def test_a_receipt_of_a_sent_remittance_is_not_deleted(self):
        receipt = self.request(0)
        self.sent(receipt)

        self.assert_rejected(receipt, 'sent')
        self.assert_quota(0, 'PC_CONFIRMED', '0')

    def test_a_pending_invoice_receipt_is_deleted(self):
        invoice = Invoice.objects.bulk_create([Invoice(
            token='INV-DEL', status=InvoiceStatus.objects.get(token='IS_confirmed'), total_final=Decimal('50.00'))])[0]
        receipt = Payment.objects.create(
            token='DEL', invoice=invoice, amount=Decimal('50.00'), status=self.payment_status[PENDING])

        self.assertEqual(self.delete(receipt).status_code, 204)
        self.assertFalse(Payment.objects.filter(pk=receipt.pk).exists())


class GeneratedRemittanceTests(Base):
    """Remesa amb el fitxer generat i sense enviar: el rebut de quota no s'esborra mentre hi és."""

    def generated(self, *receipts):
        remittance = PaymentRemittance.objects.create(
            token='REM-GENERATED', status=PaymentRemittanceStatus.objects.get(token='0'))
        remittance.payments.set(receipts)
        return remittance

    def assert_locked(self, receipt):
        response = self.delete(receipt)
        self.assertEqual(response.status_code, 409, getattr(response, 'data', None))
        self.assertIn('has not been sent yet', str(response.data['detail']))
        self.assertTrue(Payment.objects.filter(pk=receipt.pk).exists())

    def assert_unlocked(self, receipt):
        self.assertEqual(self.delete(receipt).status_code, 204)

    def test_deleting_the_remittance_unlocks_the_receipt(self):
        receipt = self.request(0)
        remittance = self.generated(receipt)
        self.assert_locked(receipt)

        response = self.client.delete(f'/billing/payment-remittance/{remittance.id}/')

        self.assertEqual(response.status_code, 204)
        self.assert_unlocked(receipt)

    def test_removing_the_receipt_from_the_remittance_unlocks_it(self):
        receipt, other = self.request(0), self.request(1)
        remittance = self.generated(receipt, other)
        self.assert_locked(receipt)

        response = self.client.delete(
            f'/billing/payment-remittance/{remittance.id}/delete-payment-relation/{receipt.id}/')

        self.assertEqual(response.status_code, 200, response.data)
        self.assert_unlocked(receipt)
        self.assertEqual(self.delete(other).status_code, 409)

    def send(self, remittance):
        ConfigProject.objects.update_or_create(token='payment_remittance_status_sent_token', defaults={'value': '1'})
        with mock.patch('billing.views.payment_remittance_view.send_payment_remittances.delay') as delay:
            response = self.client.post(
                '/billing/payment-remittance/send/', {'ids': [remittance.id], 'sent_at': '2026-11-20'}, format='json')
        return response, delay.called

    def test_a_remittance_with_pending_changes_is_not_sent_until_regenerated(self):
        receipt, other = self.request(0), self.request(1)
        remittance = self.generated(receipt, other)
        self.client.delete(f'/billing/payment-remittance/{remittance.id}/delete-payment-relation/{receipt.id}/')

        response, queued = self.send(remittance)

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn('Regenerate the file', str(response.data['detail']))
        self.assertIn(remittance.token, str(response.data['detail']))
        self.assertFalse(queued)
        self.assertIsNone(PaymentRemittance.objects.get(pk=remittance.pk).sent_at)

        # La regeneració del fitxer neteja l'indicador
        PaymentRemittance.objects.filter(pk=remittance.pk).update(pending_changes=False)
        response, queued = self.send(remittance)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(queued)


class JoinedReceiptTests(Base):
    """El rebut de quota no s'esborra mentre és en un cobrament agrupat sense cobrar ni anul·lar."""

    def joined(self, receipt):
        joined = JoinedPayment.objects.create(
            token='JP-1', status=JoinedPaymentStatus.objects.get(token='JP_pending'),
            payment_type=PaymentType.objects.get(token='CARD'))
        joined.payments.add(receipt)
        return joined

    def test_a_receipt_of_an_active_joined_payment_is_not_deleted(self):
        receipt = self.request(0)
        self.joined(receipt)

        response = self.delete(receipt)

        self.assertEqual(response.status_code, 409, getattr(response, 'data', None))
        self.assertIn('cancel the joined payment first', str(response.data['detail']))
        self.assertTrue(Payment.objects.filter(pk=receipt.pk).exists())

    def test_cancelling_the_joined_payment_unlocks_the_receipt(self):
        receipt = self.request(0)
        joined = self.joined(receipt)

        response = self.client.patch(f'/billing/joined-payment/{joined.id}/', {'status_token': 'JP_cancelled'},
                                     format='json')
        self.assertEqual(response.status_code, 200, response.data)

        # Amb el paper de l'agrupat potser ja lliurat, el rebut s'anul·la però no s'esborra
        self.assertEqual(self.delete(receipt).status_code, 409)
        self.patch_status(receipt, CANCELLED)

    def test_an_invoice_receipt_of_a_joined_payment_is_not_affected(self):
        invoice = Invoice.objects.bulk_create([Invoice(
            token='INV-JP', status=InvoiceStatus.objects.get(token='IS_confirmed'), total_final=Decimal('50.00'))])[0]
        receipt = Payment.objects.create(
            token='JPI', invoice=invoice, amount=Decimal('50.00'), status=self.payment_status[PENDING])
        self.joined(receipt)

        self.assertEqual(self.delete(receipt).status_code, 204)


class GenerationBase(Base):
    """Generació i regeneració amb les tasques reals; l'XML i la pujada del fitxer són simulats."""

    def setUp(self):
        super().setUp()
        self.bank = CompanyBank.objects.create(token='CB-RACE', iban='ES9121000418450200051332')
        self.first, self.second = self.request(0), self.request(1)
        self.files = []
        self.during_xml = self.during_upload = lambda: None

    def xml(self, payments, *args, **kwargs):
        self.files.append({payment.id for payment in payments})
        self.during_xml()
        return '<xml/>', f'MSG-{len(self.files)}'

    def upload(self, *args, **kwargs):
        self.during_upload()

    def run_task(self, task, *args):
        with mock.patch('billing.utils.sepa_file_service.generate_xml_payments', self.xml), \
                mock.patch('billing.tasks.upload_document', self.upload), \
                mock.patch('billing.tasks.ProgressRecorder'), \
                self.captureOnCommitCallbacks(execute=True):
            task.apply(args=list(args)).get()

    def generate(self):
        self.run_task(generate_sepa_document, {'payments_type': 'commitment', 'selected_bank': self.bank.id})
        return PaymentRemittance.objects.get()

    def regenerate(self, remittance):
        self.run_task(regenerate_sepa_file, remittance.id,
                      list(remittance.payments.values_list('id', flat=True)), None)
        remittance.refresh_from_db()
        return remittance

    def linked(self, remittance):
        return set(remittance.payments.values_list('id', flat=True))

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        ConfigProject.objects.update_or_create(
            token='payment_remittance_status_processing_token', defaults={'value': 'PROC'})
        PaymentRemittanceStatus.objects.get_or_create(token='PROC', defaults={'name': 'PROC'})
        PaymentRemittanceStatus.objects.filter(token='0').update(is_default=True)


class GenerationRaceTests(GenerationBase):
    """Rebuts que canvien mentre es genera o es regenera el fitxer."""

    def test_an_undisturbed_generation_has_no_pending_changes(self):
        remittance = self.generate()

        self.assertFalse(remittance.pending_changes)
        self.assertEqual(self.linked(remittance), {self.first.id, self.second.id})
        self.assertFalse(self.regenerate(remittance).pending_changes)

    def test_a_receipt_cancelled_while_generating_leaves_pending_changes(self):
        self.during_xml = lambda: self.patch_status(self.first, CANCELLED)

        remittance = self.generate()

        self.assertTrue(remittance.pending_changes)
        self.assertIn(self.second.id, self.linked(remittance))

        # Regenerar treu l'anul·lat del fitxer i de la remesa, i la desbloqueja
        self.during_xml = lambda: None
        self.regenerate(remittance)
        self.assertEqual(self.files[-1], {self.second.id})
        self.assertEqual(self.linked(remittance), {self.second.id})
        self.assertFalse(remittance.pending_changes)

    def test_a_receipt_deleted_while_generating_leaves_pending_changes(self):
        self.during_xml = lambda: self.assertEqual(self.delete(self.first).status_code, 204)

        remittance = self.generate()

        self.assertTrue(remittance.pending_changes)
        self.assertEqual(self.linked(remittance), {self.second.id})

    def test_a_receipt_collected_while_uploading_leaves_pending_changes(self):
        self.during_upload = lambda: self.patch_status(self.first, PAID)

        self.assertTrue(self.generate().pending_changes)

    def test_a_receipt_cannot_be_cancelled_while_uploading(self):
        responses = []
        self.during_upload = lambda: responses.append(self.client.patch(
            f'/billing/payment/{self.first.id}/', {'status_token': CANCELLED}, format='json').status_code)

        remittance = self.generate()

        self.assertEqual(responses, [409])
        self.assertFalse(remittance.pending_changes)

    def test_a_receipt_cannot_be_deleted_while_uploading(self):
        responses = []
        self.during_upload = lambda: responses.append(self.delete(self.first).status_code)

        remittance = self.generate()

        self.assertEqual(responses, [409])
        self.assertFalse(remittance.pending_changes)

    def test_regenerating_leaves_out_the_collected_receipts(self):
        for status in (PAID, PIGGY):
            remittance = self.generate()
            self.set_status(self.first, status)

            self.regenerate(remittance)

            self.assertEqual(self.files[-1], {self.second.id}, status)
            self.assertEqual(self.linked(remittance), {self.second.id}, status)
            self.assertFalse(remittance.pending_changes, status)
            self.assertEqual(Payment.objects.get(pk=self.first.pk).status.token, status)
            remittance.delete()
            self.set_status(self.first, PENDING)

    def test_a_receipt_removed_while_generating_keeps_pending_changes(self):
        def remove():
            remittance = PaymentRemittance.objects.get()
            response = self.client.delete(
                f'/billing/payment-remittance/{remittance.id}/delete-payment-relation/{self.first.id}/')
            self.assertEqual(response.status_code, 200, response.data)

        self.during_upload = remove

        remittance = self.generate()

        self.assertTrue(remittance.pending_changes)
        self.assertEqual(self.linked(remittance), {self.second.id})

        # El mateix mentre es regenera
        self.during_upload = lambda: None
        self.regenerate(remittance)
        self.assertFalse(remittance.pending_changes)
        self.during_upload = lambda: self.client.delete(
            f'/billing/payment-remittance/{remittance.id}/delete-payment-relation/{self.second.id}/')
        self.assertTrue(self.regenerate(remittance).pending_changes)

    def test_the_regenerate_view_marks_the_remittance_before_queueing(self):
        remittance = self.generate()
        seen = []

        def delay(remittance_id, *args):
            current = PaymentRemittance.objects.select_related('status').get(pk=remittance_id)
            seen.append((current.pending_changes, current.status.token))
            # La tasca acaba abans que la vista torni
            PaymentRemittance.objects.filter(pk=remittance_id).update(
                pending_changes=False, status=PaymentRemittanceStatus.objects.get(token='0'))
            return mock.Mock(id='task-1')

        with mock.patch('billing.tasks.regenerate_sepa_file.delay', delay):
            response = self.client.post(f'/billing/payment-remittance/{remittance.id}/sepa-document-generate/', {})

        self.assertEqual(response.status_code, 202, response.content)
        self.assertEqual(seen, [(True, 'PROC')])
        remittance.refresh_from_db()
        self.assertEqual((remittance.pending_changes, remittance.status.token, remittance.task_id),
                         (False, '0', 'task-1'))

    def test_a_failed_queueing_restores_the_remittance(self):
        remittance = self.generate()

        with mock.patch('billing.tasks.regenerate_sepa_file.delay', side_effect=OSError('broker')):
            with self.assertRaises(OSError):
                self.client.post(f'/billing/payment-remittance/{remittance.id}/sepa-document-generate/', {})

        remittance.refresh_from_db()
        # Cal regenerar: no se sap si mentrestant s'ha tret algun rebut
        self.assertEqual((remittance.pending_changes, remittance.status.token), (True, '0'))

    def test_a_failed_queueing_keeps_a_concurrent_exclusion(self):
        remittance = self.generate()

        def delay(*args):
            response = self.client.delete(
                f'/billing/payment-remittance/{remittance.id}/delete-payment-relation/{self.first.id}/')
            self.assertEqual(response.status_code, 200, response.data)
            raise OSError('broker')

        with mock.patch('billing.tasks.regenerate_sepa_file.delay', delay):
            with self.assertRaises(OSError):
                self.client.post(f'/billing/payment-remittance/{remittance.id}/sepa-document-generate/', {})

        remittance.refresh_from_db()
        self.assertTrue(remittance.pending_changes)


class FileDateTests(GenerationBase):
    """Els resultats compten des que es genera el fitxer que s'envia, no des que es va crear la remesa."""

    def send(self, remittance):
        """Enviada sense que els cobraments s'arribin a processar."""
        PaymentRemittance.objects.filter(pk=remittance.pk).update(
            sent_at=date(2026, 11, 20), status=PaymentRemittanceStatus.objects.get(token='1'))

    def collect_and_return(self, receipt):
        self.collect(receipt)
        self.return_receipt(receipt)

    def test_an_outcome_before_the_regeneration_does_not_unlock_the_new_file(self):
        remittance = self.generate()
        self.collect_and_return(self.first)

        self.regenerate(remittance)
        self.assertIn(self.first.id, self.linked(remittance))
        self.send(remittance)

        self.assertNotIn(self.first.id, self.remittable())

    def test_a_bank_return_loaded_before_the_regeneration_does_not_unlock_the_new_file(self):
        remittance = self.generate()
        PaymentRemittanceReturn.objects.create(token=remittance.token).payments.add(self.first)

        self.regenerate(remittance)
        self.send(remittance)

        self.assertNotIn(self.first.id, self.remittable())

    def test_an_outcome_of_the_regenerated_file_unlocks_the_receipt(self):
        remittance = self.regenerate(self.generate())
        self.send(remittance)

        self.collect_and_return(self.first)

        self.assertIn(self.first.id, self.remittable())

    def test_a_failed_regeneration_keeps_the_date_of_the_file(self):
        remittance = self.generate()
        generated_at = remittance.file_generated_at
        self.assertIsNotNone(generated_at)
        self.collect_and_return(self.first)

        for step in ('during_xml', 'during_upload'):
            setattr(self, step, mock.Mock(side_effect=OSError(step)))
            with self.assertRaises(OSError):
                self.regenerate(remittance)
            setattr(self, step, lambda: None)

        remittance.refresh_from_db()
        self.assertEqual(remittance.file_generated_at, generated_at)
        self.send(remittance)
        self.assertIn(self.first.id, self.remittable())

    def test_the_date_is_not_written_through_the_api(self):
        remittance = self.generate()
        generated_at = remittance.file_generated_at

        response = self.client.patch(
            f'/billing/payment-remittance/{remittance.id}/',
            {'file_generated_at': '2020-01-01T00:00:00Z'}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        remittance.refresh_from_db()
        self.assertEqual(remittance.file_generated_at, generated_at)


class SimultaneousCollectionTests(TransactionTestCase):
    """Dues remeses cobren alhora dos rebuts de la mateixa factura, cadascuna en la seva connexió."""

    def test_the_invoice_is_paid_when_both_receipts_are_collected_at_once(self):
        reconnect_payment_signals()
        self.addCleanup(reconnect_payment_signals)
        Base.setUpTestData()
        invoice = Invoice.objects.bulk_create([Invoice(
            token='INV-TWO', status=InvoiceStatus.objects.get(token='IS_confirmed'),
            total_final=Decimal('200.00'), payment_type_token_final=REQUESTED_PAYMENT_TYPE)])[0]
        receipts, remittances = [], []
        for index in (1, 2):
            receipts.append(Payment.objects.create(
                token=f'HALF-{index}', invoice=invoice, amount=Decimal('100.00'),
                status=Base.payment_status[PENDING], payment_type_token=REQUESTED_PAYMENT_TYPE))
            remittances.append(PaymentRemittance.objects.create(token=f'REM-{index}', sent_at=date(2026, 11, 20)))
            remittances[-1].payments.add(receipts[-1])

        def collect_second():
            try:
                send_payment_remittances([remittances[1].id], '2026-11-20')
            finally:
                connection.close()

        second = threading.Thread(target=collect_second)

        def meanwhile(sender, instance, **kwargs):
            # El primer cobrament ja ha sumat i encara no s'ha confirmat
            if instance.pk == receipts[0].pk and second.ident is None:
                second.start()
                second.join(timeout=5)

        post_save.connect(meanwhile, sender=Payment)
        self.addCleanup(post_save.disconnect, meanwhile, sender=Payment)

        send_payment_remittances([remittances[0].id], '2026-11-20')
        second.join(timeout=30)

        self.assertEqual({Payment.objects.get(pk=r.pk).status.token for r in receipts}, {PAID})
        self.assertEqual(Invoice.objects.get(pk=invoice.pk).status.token, 'IS_paid')
