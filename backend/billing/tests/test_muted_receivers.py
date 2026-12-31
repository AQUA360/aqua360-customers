import tempfile
import threading
from datetime import date
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.models.signals import post_save, pre_save
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from billing import signals as billing_signals
from billing.models import (
    Invoice, InvoiceClass, InvoiceSerie, InvoiceStatus, Payment, PaymentStatus, PaymentType, Reading, RejectMotive,
)
from billing.utils.invoice_pdf import generate
from billing.utils.invoice_suppression_service import suppress_invoice
from billing.utils.payment_service import muted_payment_signals
from claimrequest.models import VulnerabilityRequestStatus
from contract import signals as contract_signals
from contract.models import Bail, BailStatus, Contract, ContractLog, PiggyBank
from contract.utils.bail_service import liquidate_bail
from contract.utils.use_aca_service import run_fill_contract_use_aca
from coredata.models import ConfigProject
from coredata.utils.muted_receivers import is_receiver_muted, muted_receivers
from service.models import Company, Exploitation

RECEIVERS = (
    (post_save, Invoice, billing_signals, 'check_paid_invoice'),
    (post_save, Invoice, billing_signals, 'create_payment_invoice'),
    (post_save, Invoice, billing_signals, 'check_cancel_invoice'),
    (post_save, Payment, billing_signals, 'update_payment'),
    (pre_save, Payment, billing_signals, 'payment_status_changed'),
    (pre_save, Payment, billing_signals, 'update_contract_debt'),
    (post_save, Contract, contract_signals, 'terminate_contract_update_bail'),
    (pre_save, Contract, contract_signals, 'contract_pre_save'),
)


class PaidReceiptMixin:
    """Dades mínimes perquè cobrar un rebut marqui la factura com a pagada."""

    def create_config(self):
        self.status = {}
        for config_token, value in {
            'payment_status_paid_token': '0',
            'payment_status_pending_token': '1',
            'payment_status_expired_token': '-1',
            'payment_status_returned_token': '-2',
            'payment_status_sent_token': '2',
            'payment_status_endowment_token': '-3',
            'payment_status_irrecoverable_token': '-5',
            'payment_status_commitment_token': '4',
            'payment_status_cancelled_token': '-6',
            'payment_status_piggy_token': '5',
            'payment_status_payoff_token': '6',
        }.items():
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': value})
            self.status[value], _ = PaymentStatus.objects.get_or_create(token=value, defaults={'name': value})
        for config_token, value in {
            'direct_debit_token': 'DIRECT_DEBIT',
            'commitment_deposit_status_cancelled_token': 'CD_CANCELLED',
            'contract_terminated_status': 'C_TERMINATED',
            'invoice_status_paid_token': 'IS_PAID',
            'invoice_status_pending_token': 'IS_PENDING',
            'invoice_status_cancelled_token': 'IS_CANCELLED',
            'invoice_status_payoff_token': 'IS_PAYOFF',
            'invoice_type_budget_token': 'IT_BUDGET',
            'invoice_type_invoice_token': 'IT_INVOICE',
            'debt_vulnerable_token': 'DEBT_VULNERABLE',
            'contract_active_token': 'C_ACTIVE',
            'bail_status_returned_token': 'BAIL_RETURNED',
        }.items():
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': value})
        self.invoice_paid, _ = InvoiceStatus.objects.get_or_create(token='IS_PAID', defaults={'name': 'Pagada'})
        self.invoice_pending, _ = InvoiceStatus.objects.get_or_create(token='IS_PENDING', defaults={'name': 'Pendent'})
        self.card, _ = PaymentType.objects.get_or_create(token='CARD', defaults={'name': 'Targeta'})

    def create_receipt(self, token):
        with muted_payment_signals():
            contract = Contract.objects.create(token=f'C-{token}')
            invoice = Invoice.objects.create(
                token=f'F-{token}', serie_final=f'FC/{token}', contract=contract, total_final=Decimal('10.00'), subtotal_final=Decimal('10.00'), status=self.invoice_pending,
                due_date=date(2030, 1, 1))
            payment = Payment.objects.create(
                token=f'P-{token}', contract=contract, invoice=invoice, amount=Decimal('10.00'),
                status=self.status['1'], payment_type='Targeta', payment_type_token='CARD', due_date=date(2030, 1, 1))
        return invoice, payment

    def pay(self, payment):
        payment = Payment.objects.get(pk=payment.pk)
        payment.status = self.status['0']
        payment.payment_date = date(2026, 12, 1)
        payment.save()

    def assert_invoice_status(self, invoice, status):
        self.assertEqual(Invoice.objects.get(pk=invoice.pk).status, status)


class MutedReceiversTests(SimpleTestCase):
    def assert_muted(self, *muted):
        for *_, name in RECEIVERS:
            self.assertEqual(is_receiver_muted(name), name in muted, name)

    def test_nested_blocks_restore_the_outer_state(self):
        with muted_receivers('check_paid_invoice', 'update_payment'):
            with muted_receivers('update_payment', 'contract_pre_save'):
                self.assert_muted('check_paid_invoice', 'update_payment', 'contract_pre_save')
            self.assert_muted('check_paid_invoice', 'update_payment')
        self.assert_muted()

    def test_state_is_restored_after_an_exception(self):
        with muted_receivers('check_paid_invoice'):
            with self.assertRaisesRegex(RuntimeError, 'boom'):
                with muted_payment_signals():
                    raise RuntimeError('boom')
            self.assert_muted('check_paid_invoice')
        self.assert_muted()

    def test_unknown_name_is_an_error_and_mutes_nothing(self):
        with self.assertRaises(ValueError):
            with muted_receivers('check_paid_invoice', 'no_existeix'):
                pass
        self.assert_muted()

    def test_connected_receivers_respect_the_mute(self):
        class Spy:
            used = False

            def __getattr__(self, name):
                self.used = True
                raise AttributeError(name)

        def run(receiver, sender):
            spy = Spy()
            # create_payment_invoice s'empassa els errors sense llegir la factura: es mira l'usuari actual
            with mock.patch.object(billing_signals, 'get_current_user') as current_user:
                try:
                    receiver(sender=sender, instance=spy, created=True)
                except AttributeError:
                    pass
            return spy.used or current_user.called

        for signal, sender, module, name in RECEIVERS:
            with self.subTest(name=name):
                connected = [r for r in signal._live_receivers(sender)[0] if r.__name__ == name]
                # El que Django té connectat és l'embolcall amb la guarda, no la funció original
                self.assertEqual(connected, [getattr(module, name)])
                self.assertTrue(hasattr(connected[0], '__wrapped__'))
                self.assertTrue(run(connected[0], sender))
                with muted_receivers(name):
                    self.assertFalse(run(connected[0], sender))


class NestedSaveTests(PaidReceiptMixin, TestCase):
    def setUp(self):
        self.create_config()

    def test_saving_another_invoice_inside_a_muted_block_does_not_unmute(self):
        invoice, payment = self.create_receipt('A')
        other, _ = self.create_receipt('B')
        names = ('check_paid_invoice', 'create_payment_invoice', 'update_payment', 'update_contract_debt')
        with muted_receivers(*names):
            other.title_final = 'Canvi'
            other.save()
            for name in names:
                self.assertTrue(is_receiver_muted(name), name)
            self.pay(payment)
        self.assert_invoice_status(invoice, self.invoice_pending)


class FailedRequestTests(PaidReceiptMixin, TestCase):
    def setUp(self):
        self.create_config()
        self.client = APIClient(raise_request_exception=False)
        self.client.force_authenticate(get_user_model().objects.create_superuser('admin-muted', password='x'))

    def test_failed_change_of_dates_does_not_stop_the_next_payment(self):
        broken, _ = self.create_receipt('A')
        invoice, payment = self.create_receipt('B')

        # Savepoint: a producció cada petició té la seva transacció, i la que falla es desfà sola
        with transaction.atomic():
            response = self.client.put(
                reverse('invoice-change-date-invoice', args=[broken.pk]), {'due_date': 'no-es-una-data'}, format='json')
        self.assertEqual(response.status_code, 500)

        response = self.client.post(reverse('payment-manual-payment'), {
            'id': payment.pk, 'payment_date': '2026-12-01', 'payment_method': self.card.pk, 'amount': '10.00',
        }, format='json')
        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        self.assert_invoice_status(invoice, self.invoice_paid)
        self.assertTrue(Payment.objects.get(pk=payment.pk).movements.exists())


class ConcurrentRequestsTests(PaidReceiptMixin, TransactionTestCase):
    def setUp(self):
        self.create_config()

    def test_muted_block_of_one_thread_does_not_affect_another(self):
        invoice, payment = self.create_receipt('B')
        inside, release = threading.Event(), threading.Event()
        errors = []

        def thread(work):
            def run():
                try:
                    work()
                except Exception as exc:
                    errors.append(exc)
                finally:
                    connection.close()
            return threading.Thread(target=run, daemon=True)

        def muted_request():
            with muted_payment_signals():
                inside.set()
                if not release.wait(30):
                    raise TimeoutError('release')

        def paying_request():
            if not inside.wait(30):
                raise TimeoutError('inside')
            self.pay(payment)

        first, second = thread(muted_request), thread(paying_request)
        first.start()
        second.start()
        second.join(60)
        release.set()
        first.join(60)

        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(errors, [])
        self.assert_invoice_status(invoice, self.invoice_paid)


class TemporaryPdfTests(PaidReceiptMixin, TestCase):
    def setUp(self):
        self.create_config()
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        settings = override_settings(MEDIA_ROOT=media.name)
        settings.enable()
        self.addCleanup(settings.disable)

    def test_temporary_pdf_of_a_paid_invoice_leaves_the_pending_bail_untouched(self):
        company = Company.objects.create(name='Companyia de prova', vat='B00000000')
        exploitation = Exploitation.objects.create(name='Explotació de prova', company=company)
        invoice, _ = self.create_receipt('A')
        Invoice.objects.filter(pk=invoice.pk).update(
            status=self.invoice_paid, company=company, exploitation=exploitation,
            # Amb domiciliació el PDF no porta codi de barres
            payment_type_token_final='DIRECT_DEBIT')
        invoice = Invoice.objects.get(pk=invoice.pk)
        BailStatus.objects.get_or_create(token='BAIL_RETURNED', defaults={'name': 'Retornada'})
        pending, _ = BailStatus.objects.get_or_create(token='BAIL_PENDING', defaults={'name': 'Pendent'})
        bail = Bail.objects.create(contract=invoice.contract, invoice=invoice, status=pending, amount=Decimal('10.00'))
        # Amb lectures el PDF porta marca d'aigua i es desa a la factura abans del desat final
        invoice.readings.add(Reading.objects.create(contract=invoice.contract))
        for token in ('invoice_main_color', 'invoice_secondary_color'):
            ConfigProject.objects.update_or_create(token=token, defaults={'value': '#000000'})
        # El que necessita check_paid_invoice per arribar a tocar la fiança si no està apagat
        VulnerabilityRequestStatus.objects.get_or_create(token='VR_ACCEPTED', defaults={'name': 'Acceptada'})
        ConfigProject.objects.update_or_create(
            token='vulnerability_request_status_accepted_token', defaults={'value': 'VR_ACCEPTED'})

        # Només es simula el dibuix del PDF: els dos desats de la factura són els reals
        rendering = 'billing.utils.invoice_pdf.'
        with mock.patch(rendering + 'pisa.CreatePDF', return_value=SimpleNamespace(err=0)), \
                mock.patch(rendering + 'client_info_overlaps_header', return_value=False), \
                mock.patch(rendering + 'add_watermark_to_pdf', side_effect=lambda *args: BytesIO(b'%PDF')), \
                mock.patch(rendering + 'stamp_test_document', side_effect=lambda pdf: pdf), \
                mock.patch(rendering + 'count_pdf_pages', return_value=1):
            generate({'request': None}, invoice, exploitation, temporary=True)

        self.assertTrue(Invoice.objects.get(pk=invoice.pk).invoice_file_template)
        bail.refresh_from_db()
        self.assertEqual(bail.status, pending)
        self.assertIsNone(bail.return_date)


class OperationZonesTests(PaidReceiptMixin, TestCase):
    """Operacions que apaguen receptors, partint de tots encesos: mateix resultat i cap d'apagat en acabar."""

    def setUp(self):
        self.create_config()
        for config_token, value in {
            'invoice_status_confirmed_token': 'IS_CONFIRMED',
            'invoice_status_expired_token': 'IS_EXPIRED',
            'invoice_status_dropped_token': 'IS_DROPPED',
            'status_payoff': 'IS_PAYOFF',
            'invoice_class_or': 'OR',
            'token_ordinary_invoice_serie': 'FC',
            'token_returned_invoice_serie': 'FR',
            'token_refactored_invoice_serie': 'FRF',
            'payment_status_dropped_token': '-7',
            'bail_status_returned_token': 'BAIL_RETURNED',
        }.items():
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': value})
        for value in ('IS_CONFIRMED', 'IS_EXPIRED', 'IS_DROPPED', 'IS_CANCELLED', 'IS_PAYOFF'):
            InvoiceStatus.objects.get_or_create(token=value, defaults={'name': value})
        self.status['-7'], _ = PaymentStatus.objects.get_or_create(token='-7', defaults={'name': '-7'})
        for token in ('BALANCE', 'DIRECT_DEBIT', 'BANK_PAYMENT'):
            PaymentType.objects.get_or_create(token=token, defaults={'name': token})
        InvoiceClass.objects.get_or_create(token='OR', defaults={'name': 'Rectificativa'})
        InvoiceSerie.objects.get_or_create(token='FC', defaults={'name': 'Ordinària'})
        InvoiceSerie.objects.get_or_create(token='FR', defaults={'name': 'Abonament'})
        self.user = get_user_model().objects.create_superuser('admin-zones', password='x')
        # Només se simula el dibuix del PDF que demana confirm_invoice
        pdf = mock.patch('billing.views.invoice_pdf_view.generate_report_invoice_pdf', return_value=(None, None, None))
        pdf.start()
        self.addCleanup(pdf.stop)

    def assert_all_active(self):
        for *_, name in RECEIVERS:
            self.assertFalse(is_receiver_muted(name), name)

    def payment_of(self, payment):
        return Payment.objects.get(pk=payment.pk)

    def paid_receipt(self, due_date):
        invoice, payment = self.create_receipt('A')
        with muted_payment_signals():
            Invoice.objects.filter(pk=invoice.pk).update(status=self.invoice_paid, due_date=due_date)
            Payment.objects.filter(pk=payment.pk).update(status=self.status['0'], payment_date=date(2026, 9, 1))
        return Invoice.objects.get(pk=invoice.pk), self.payment_of(payment)

    def pass_to_pending(self, invoice, **data):
        client = APIClient()
        client.force_authenticate(self.user)
        response = client.put(reverse('invoice-pass-to-pending', args=[invoice.pk]), data, format='json')
        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        self.assert_all_active()

    def assert_result(self, invoice, invoice_status, payment, payment_status):
        invoice = Invoice.objects.get(pk=invoice.pk)
        self.assertEqual(invoice.status.token, invoice_status)
        self.assertEqual(invoice.left_to_pay, Decimal('10.00'))
        self.assertEqual(self.payment_of(payment).status.token, payment_status)

    def test_pass_to_pending_with_a_return(self):
        invoice, payment = self.paid_receipt(date(2030, 1, 1))
        motive = RejectMotive.objects.create(token='AM04', name='Fons insuficients')
        self.pass_to_pending(invoice, return_reason=motive.pk, return_date='2026-12-01', return_all=True)
        self.assert_result(invoice, 'IS_CONFIRMED', payment, '-2')
        self.assertEqual(self.payment_of(payment).movements.count(), 1)

    def test_pass_to_pending_of_an_overdue_invoice(self):
        invoice, payment = self.paid_receipt(date(2026, 1, 1))
        self.pass_to_pending(invoice)
        self.assert_result(invoice, 'IS_EXPIRED', payment, '-1')

    def test_pass_to_pending_of_an_invoice_not_yet_due(self):
        invoice, payment = self.paid_receipt(date(2030, 1, 1))
        self.pass_to_pending(invoice)
        self.assert_result(invoice, 'IS_CONFIRMED', payment, '1')
        self.assertEqual(self.payment_of(payment).movements.count(), 1)

    def paid_with_balance(self, due_date):
        invoice, payment = self.paid_receipt(due_date)
        wallet = PiggyBank.objects.create(token='PB-A', amount=Decimal('0.00'))
        with muted_payment_signals():
            Contract.objects.filter(pk=invoice.contract_id).update(piggy_bank=wallet)
            Invoice.objects.filter(pk=invoice.pk).update(
                payment_type_final='BANK_PAYMENT', payment_type_token_final='BANK_PAYMENT')
            Payment.objects.filter(pk=payment.pk).update(payment_type_token='BALANCE')
        return Invoice.objects.get(pk=invoice.pk), self.payment_of(payment), wallet

    def assert_refunded_once(self, payment, wallet):
        wallet.refresh_from_db()
        self.assertEqual(wallet.amount, Decimal('10.00'))
        self.assertEqual(wallet.movements.count(), 1)
        self.assertEqual(self.payment_of(payment).payment_type_token, 'BANK_PAYMENT')

    def test_pass_to_pending_of_an_overdue_invoice_paid_with_balance(self):
        invoice, payment, wallet = self.paid_with_balance(date(2026, 1, 1))
        self.pass_to_pending(invoice)
        self.assert_result(invoice, 'IS_EXPIRED', payment, '-1')
        self.assert_refunded_once(payment, wallet)

    def test_pass_to_pending_with_a_return_of_an_invoice_paid_with_balance(self):
        invoice, payment, wallet = self.paid_with_balance(date(2030, 1, 1))
        motive = RejectMotive.objects.create(token='AM04', name='Fons insuficients')
        self.pass_to_pending(invoice, return_reason=motive.pk, return_date='2026-12-01', return_all=True)
        self.assert_result(invoice, 'IS_CONFIRMED', payment, '-2')
        self.assert_refunded_once(payment, wallet)

    def test_failed_pass_to_pending_does_not_refund_the_balance(self):
        invoice, payment, wallet = self.paid_with_balance(date(2026, 1, 1))
        client = APIClient(raise_request_exception=False)
        client.force_authenticate(self.user)
        with mock.patch('billing.views.invoice_view.refresh_late_payment_amount', side_effect=RuntimeError):
            response = client.put(reverse('invoice-pass-to-pending', args=[invoice.pk]), {}, format='json')

        self.assertEqual(response.status_code, 500)
        wallet.refresh_from_db()
        self.assertEqual(wallet.amount, Decimal('0.00'))
        self.assertEqual(wallet.movements.count(), 0)
        self.assert_invoice_status(invoice, self.invoice_paid)

    def test_suppressing_an_invoice_creates_the_credit_note(self):
        invoice, payment = self.create_receipt('A')
        invoice = Invoice.objects.get(pk=invoice.pk)

        credit_note = suppress_invoice(invoice, self.user)

        self.assert_all_active()
        invoice = Invoice.objects.get(pk=invoice.pk)
        credit_note = Invoice.objects.get(pk=credit_note.pk)
        self.assertEqual(invoice.status.token, 'IS_DROPPED')
        self.assertEqual(invoice.return_token, credit_note.token)
        self.assertEqual(self.payment_of(payment).status.token, '-7')
        self.assertEqual(credit_note.total_final, Decimal('-10.00'))
        self.assertEqual(credit_note.status.token, 'IS_PAYOFF')
        self.assertTrue(credit_note.serie_final.startswith('FR/'))

    def test_liquidating_a_bail_leaves_its_return_invoice_in_the_wallet(self):
        invoice, payment = self.create_receipt('A')
        BailStatus.objects.get_or_create(token='BAIL_RETURNED', defaults={'name': 'Retornada'})
        pending, _ = BailStatus.objects.get_or_create(token='BAIL_PENDING', defaults={'name': 'Pendent'})
        bail = Bail.objects.create(contract=invoice.contract, invoice=invoice, status=pending, amount=Decimal('10.00'))
        wallet = PiggyBank.objects.create(token='PB-A', amount=Decimal('0.00'))
        Contract.objects.filter(pk=invoice.contract_id).update(piggy_bank=wallet)

        liquidate_bail(self.user, [Bail.objects.get(pk=bail.pk)])

        self.assert_all_active()
        bail.refresh_from_db()
        self.assertEqual(bail.status.token, 'BAIL_RETURNED')
        payments = Payment.objects.filter(invoice=invoice)
        self.assertEqual([p.status.token for p in payments], ['5'])
        self.assertEqual(payments[0].movements.count(), 1)
        self.assertEqual(Invoice.objects.get(pk=invoice.pk).status.token, 'IS_CONFIRMED')
        wallet.refresh_from_db()
        self.assertEqual(wallet.amount, Decimal('10.00'))


class UseAcaTests(TestCase):
    def setUp(self):
        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': 'C_TERMINATED'})
        self.contract = Contract.objects.create(token='C-ACA')

    def run_fill(self, fill):
        with mock.patch(
            'contract.management.commands.fill_contract_use_aca.fill_contract_use_aca', side_effect=fill,
        ):
            return run_fill_contract_use_aca()

    def save_contract(self, token):
        self.contract.token = token
        self.contract.save()
        return ContractLog.objects.filter(contract=self.contract, field_name='token', new_value=token).exists()

    def assert_receivers_active(self):
        for name in ('terminate_contract_update_bail', 'contract_pre_save'):
            self.assertFalse(is_receiver_muted(name), name)
        self.assertTrue(self.save_contract('C-ACA-DESPRES'))

    def test_contract_receivers_are_muted_only_while_filling(self):
        logged = []
        self.run_fill(lambda **kwargs: logged.append(self.save_contract('C-ACA-DINS')))
        self.assertEqual(logged, [False])
        self.assert_receivers_active()

    def test_contract_receivers_are_active_again_after_a_failure(self):
        with self.assertRaisesRegex(RuntimeError, 'boom'):
            self.run_fill(RuntimeError('boom'))
        self.assert_receivers_active()
