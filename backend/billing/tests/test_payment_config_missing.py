from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from django.test import TestCase
from rest_framework.exceptions import ValidationError

from billing.models import (
    CommitmentDepositStatus, Invoice, InvoiceStatus, JoinedPayment, JoinedPaymentStatus, Payment, PaymentStatus,
)
from billing.serializers.commitment_deposit_serializer import CommitmentDepositSerializer
from billing.serializers.invoice_serializer import InvoiceFullSerializer
from billing.serializers.joined_payment_serializer import JoinedPaymentSaveSerializer
from billing.serializers.payment_serializer import PaymentSaveSerializer, PaymentSerializer
from billing.signals import update_contract_debt
from billing.utils.payment_service import disconnect_payment_signals, reconnect_payment_signals
from billing.views.payment_view import PaymentViewSet
from contract.models import Contract, PaymentType
from coredata.models import ConfigProject


class PaymentConfigMissingTests(TestCase):
    """Cerques de configuració i d'estats de pagament: si en falta un, 400 (o pas ignorat en lectura), mai un 500."""

    @classmethod
    def setUpTestData(cls):
        cls.status = {}
        for config_token, (token, name) in {
            'payment_status_paid_token': ('0', 'Pagat'),
            'payment_status_pending_token': ('1', 'Pendent'),
            'payment_status_expired_token': ('-1', 'Vençut'),
            'payment_status_returned_token': ('-2', 'Retornat'),
            'payment_status_sent_token': ('2', 'Processat'),
            'payment_status_endowment_token': ('-3', 'Morositat'),
            'payment_status_irrecoverable_token': ('-5', 'Irrecuperable'),
            'payment_status_commitment_token': ('4', 'En compromís'),
            'payment_status_cancelled_token': ('-6', 'Abonat'),
            'payment_status_piggy_token': ('5', 'Saldo'),
            'payment_status_payoff_token': ('6', 'Liquidat'),
        }.items():
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': token})
            cls.status[token] = PaymentStatus.objects.create(token=token, name=name)
        for config_token, value in {
            'direct_debit_token': 'DIRECT_DEBIT',
            'commitment_deposit_status_cancelled_token': 'CD_CANCELLED',
            'contract_terminated_status': '0',
            'invoice_status_payoff_token': 'IS_PAYOFF',
            'invoice_status_paid_token': 'IS_PAID',
            'joined_payment_status_paid_token': 'JP_PAID',
            'joined_payment_status_cancelled_token': 'JP_CANCELLED',
        }.items():
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': value})
        CommitmentDepositStatus.objects.create(token='CD_CANCELLED', name='Cancel·lat')
        InvoiceStatus.objects.create(token='IS_PAID', name='Pagada')
        cls.jp_paid = JoinedPaymentStatus.objects.create(token='JP_PAID', name='Pagat', position=1)
        cls.jp_pending = JoinedPaymentStatus.objects.create(token='JP_PENDING', name='Pendent', position=2)
        PaymentType.objects.create(token='CARD', name='Targeta')
        PaymentType.objects.create(token='BALANCE', name='Saldo')

    def setUp(self):
        self.contract = Contract.objects.create(token='C-CONFIG')
        self.payment = Payment.objects.create(
            token='P-CONFIG', contract=self.contract, amount=Decimal('100.00'), status=self.status['1'],
            payment_type='Targeta', payment_type_token='CARD', due_date=date(2026, 11, 27))

    def remove(self, config_token, missing='config'):
        config = ConfigProject.objects.get(token=config_token)
        if missing == 'config':
            config.delete()
        else:
            config.value = 'MISSING_STATUS'
            config.save()

    def make_joined_payment(self, status):
        joined = JoinedPayment.objects.create(
            token='JP-CONFIG', number='JP-CONFIG', status=status, payment_type=PaymentType.objects.get(token='CARD'), payment_type_name='Targeta',
            total_final=Decimal('100.00'))
        joined.payments.add(self.payment)
        return joined

    # 1. update_payment (post_save): falta direct_debit_token

    def test_update_payment_without_direct_debit_config_is_a_validation_error(self):
        self.remove('direct_debit_token')
        self.payment.name = 'Canvi'
        with self.assertRaises(ValidationError):
            self.payment.save()

    # 2. update_contract_debt: ignora el pas si falta config o estat

    def test_update_contract_debt_ignores_the_step_when_the_config_is_missing(self):
        Payment.objects.filter(id=self.payment.id).update(status=self.status['-1'])
        self.payment.refresh_from_db()
        self.payment.status = self.status['0']
        self.payment.payment_date = date(2026, 11, 30)
        for config_token, missing in [
            ('payment_status_expired_token', 'config'), ('payment_status_expired_token', 'status'),
            ('payment_status_paid_token', 'config'), ('payment_status_paid_token', 'status'),
        ]:
            with self.subTest(config_token=config_token, missing=missing):
                # Savepoint: cada cas parteix de la configuració completa
                from django.db import transaction
                with transaction.atomic():
                    sid = transaction.savepoint()
                    self.remove(config_token, missing)
                    update_contract_debt(Payment, self.payment)
                    self.contract.refresh_from_db()
                    self.assertIsNone(self.contract.last_debt_data)
                    transaction.savepoint_rollback(sid)

    def test_update_contract_debt_still_sets_the_debt_date_when_configured(self):
        self.payment.invoice = None
        Payment.objects.filter(id=self.payment.id).update(status=self.status['-1'])
        self.payment.refresh_from_db()
        self.payment.status = self.status['0']
        self.payment.payment_date = date(2026, 11, 30)
        invoice = self._invoice()
        self.payment.invoice = invoice
        update_contract_debt(Payment, self.payment)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.last_debt_data, date(2026, 11, 30))

    def _invoice(self, total=100):
        disconnect_payment_signals()
        try:
            return Invoice.objects.create(contract=self.contract, total_final=total)
        finally:
            reconnect_payment_signals()

    # 3. payment_status_changed (pre_save): falta payment_status_paid_token

    def test_payment_status_changed_without_paid_config_is_a_validation_error_and_saves_nothing(self):
        self.remove('payment_status_paid_token')
        self.payment.name = 'Canvi'
        with self.assertRaises(ValidationError):
            self.payment.save()
        self.assertIsNone(Payment.objects.get(id=self.payment.id).name)

    # 4. PaymentSaveSerializer.create amb un estat inexistent

    def test_create_with_an_unknown_status_is_a_validation_error_and_creates_nothing(self):
        before = Payment.objects.count()
        with self.assertRaises(ValidationError):
            PaymentSaveSerializer().create({'token': 'P-NOU', 'status_token': 'NO-EXISTEIX'})
        self.assertEqual(Payment.objects.count(), before)

    # 5. get_joined_payments: lectura, no peta i allow_change False

    def assert_reads_without_config(self, get_joined_payments, obj):
        joined = self.make_joined_payment(self.jp_paid)
        for config_token in ('joined_payment_status_paid_token', 'joined_payment_status_cancelled_token'):
            self.remove(config_token)
        data = get_joined_payments(obj)
        self.assertEqual([row['id'] for row in data], [joined.id])
        self.assertFalse(data[0]['allow_change'])

    def test_payment_serializer_get_joined_payments_without_config(self):
        self.assert_reads_without_config(PaymentSerializer().get_joined_payments, self.payment)

    def test_invoice_serializer_get_joined_payments_without_config(self):
        obj = SimpleNamespace(payments=Payment.objects.filter(id=self.payment.id))
        self.assert_reads_without_config(InvoiceFullSerializer().get_joined_payments, obj)

    def test_commitment_deposit_serializer_get_joined_payments_without_config(self):
        obj = SimpleNamespace(payments=Payment.objects.filter(id=self.payment.id))
        self.assert_reads_without_config(CommitmentDepositSerializer().get_joined_payments, obj)

    def test_get_joined_payments_still_allows_change_when_configured(self):
        self.make_joined_payment(self.jp_paid)
        data = PaymentSerializer().get_joined_payments(self.payment)
        self.assertTrue(data[0]['allow_change'])

    def test_joined_payment_update_without_paid_config_is_a_validation_error_and_saves_nothing(self):
        joined = self.make_joined_payment(self.jp_pending)
        self.remove('joined_payment_status_paid_token')
        serializer = JoinedPaymentSaveSerializer(joined, context={'request': SimpleNamespace(user=None)})
        with self.assertRaises(ValidationError):
            serializer.update(joined, {'status_token': 'JP_PAID'})
        joined.refresh_from_db()
        self.assertEqual(joined.status, self.jp_pending)

    # 6. Cobrament manual

    def manual_payment(self):
        request = SimpleNamespace(user=None, data={
            'id': self.payment.id, 'payment_date': '2026-11-30', 'payment_method': PaymentType.objects.get(token='CARD').id,
            'amount': '100.00'})
        return PaymentViewSet().manual_payment(request)

    def test_manual_payment_with_missing_status_configuration_is_a_validation_error_and_saves_nothing(self):
        from django.db import transaction
        for config_token, missing in [
            ('payment_status_paid_token', 'config'), ('payment_status_paid_token', 'status'),
            ('payment_status_cancelled_token', 'config'), ('payment_status_cancelled_token', 'status'),
        ]:
            with self.subTest(config_token=config_token, missing=missing):
                with transaction.atomic():
                    sid = transaction.savepoint()
                    self.remove(config_token, missing)
                    if missing == 'status':
                        PaymentStatus.objects.filter(token='MISSING_STATUS').delete()
                    with self.assertRaises(ValidationError):
                        self.manual_payment()
                    self.assertEqual(Payment.objects.get(id=self.payment.id).status, self.status['1'])
                    transaction.savepoint_rollback(sid)

    def test_manual_payment_negative_invoice_without_payoff_config_is_a_validation_error(self):
        invoice = self._invoice(total=-100)
        Payment.objects.filter(id=self.payment.id).update(invoice=invoice)
        self.payment.refresh_from_db()
        self.remove('invoice_status_payoff_token')
        with self.assertRaises(ValidationError):
            self.manual_payment()
        self.assertEqual(Payment.objects.get(id=self.payment.id).status, self.status['1'])

    # 7. check_cancel_invoice: falta l'estat de pagament cancel·lat

    def test_cancelling_an_invoice_without_cancelled_payment_status_is_a_validation_error_and_keeps_signals(self):
        from django.db.models.signals import post_save
        from billing.signals import check_paid_invoice
        ConfigProject.objects.update_or_create(token='invoice_status_cancelled_token', defaults={'value': 'IS_CANCELLED'})
        cancelled = InvoiceStatus.objects.create(token='IS_CANCELLED', name='Cancel·lada')
        invoice = self._invoice()
        Payment.objects.filter(id=self.payment.id).update(invoice=invoice)
        self.remove('payment_status_cancelled_token')
        invoice.status = cancelled
        with self.assertRaises(ValidationError):
            invoice.save()
        # Els signals no han quedat desconnectats
        self.assertTrue(post_save.disconnect(check_paid_invoice, sender=Invoice))
        post_save.connect(check_paid_invoice, sender=Invoice)

    def test_invoice_update_cancelling_without_cancelled_payment_status_rolls_everything_back(self):
        """Via la vista (perform_update atòmic): el 400 desfà la factura cancel·lada i l'abonament al moneder."""
        from django.contrib.auth import get_user_model
        from django.db.models.signals import post_save
        from billing.signals import check_paid_invoice
        from billing.views.invoice_view import InvoiceViewSet
        from contract.models import PiggyBank
        for token, value in {
            'invoice_status_cancelled_token': 'IS_CANCELLED', 'invoice_status_dropped_token': 'IS_DROPPED',
            'invoice_status_irrecoverable_token': 'IS_IRR', 'invoice_status_endowment_token': 'IS_END',
            'invoice_status_confirmed_token': 'IS_CONF', 'invoice_status_pending_token': 'IS_PENDING',
            'invoice_type_invoice_token': 'INVOICE', 'bail_status_returned_token': 'BAIL_RET',
        }.items():
            ConfigProject.objects.update_or_create(token=token, defaults={'value': value})
            if token.startswith('invoice_status'):
                InvoiceStatus.objects.get_or_create(token=value, defaults={'name': value})
        piggy = PiggyBank.objects.create(token='PB-CFG', amount=Decimal('0.00'))
        Contract.objects.filter(id=self.contract.id).update(piggy_bank=piggy)
        invoice = self._invoice()
        Invoice.objects.filter(id=invoice.id).update(status=InvoiceStatus.objects.get(token='IS_PENDING'))
        invoice.refresh_from_db()
        Payment.objects.filter(id=self.payment.id).update(invoice=invoice, status=self.status['0'], payment_date=date(2026, 11, 1))
        user = get_user_model().objects.create(username='u3614')
        context = {'request': SimpleNamespace(user=user)}
        self.remove('payment_status_cancelled_token')

        serializer = InvoiceFullSerializer(invoice, data={'status_token': 'IS_CANCELLED'}, partial=True, context=context)
        serializer.is_valid(raise_exception=True)
        with self.assertRaises(ValidationError):
            InvoiceViewSet().perform_update(serializer)

        invoice.refresh_from_db()
        piggy.refresh_from_db()
        self.assertEqual(invoice.status.token, 'IS_PENDING')
        self.assertEqual(piggy.amount, Decimal('0.00'))
        self.assertEqual(Payment.objects.get(id=self.payment.id).status, self.status['0'])
        self.assertTrue(post_save.disconnect(check_paid_invoice, sender=Invoice))
        post_save.connect(check_paid_invoice, sender=Invoice)

        # Segona petició normal, ja amb la config: la cancel·lació funciona
        ConfigProject.objects.update_or_create(token='payment_status_cancelled_token', defaults={'value': '-6'})
        serializer = InvoiceFullSerializer(invoice, data={'status_token': 'IS_CANCELLED'}, partial=True, context=context)
        serializer.is_valid(raise_exception=True)
        InvoiceViewSet().perform_update(serializer)
        invoice.refresh_from_db()
        piggy.refresh_from_db()
        self.assertEqual(invoice.status.token, 'IS_CANCELLED')
        self.assertEqual(piggy.amount, Decimal('100.00'))
        self.assertEqual(Payment.objects.get(id=self.payment.id).status, self.status['-6'])

    # Revisió: tokens nuls no s'han de comparar com si fossin estats vàlids

    def test_get_joined_payments_with_a_null_status_token_and_missing_config_does_not_allow_change(self):
        null_status = JoinedPaymentStatus.objects.create(token=None, name='Sense token', position=9)
        joined = self.make_joined_payment(null_status)
        for config_token in ('joined_payment_status_paid_token', 'joined_payment_status_cancelled_token'):
            self.remove(config_token)
        obj = SimpleNamespace(payments=Payment.objects.filter(id=self.payment.id))
        for get_joined_payments, target in [
            (PaymentSerializer().get_joined_payments, self.payment),
            (InvoiceFullSerializer().get_joined_payments, obj),
            (CommitmentDepositSerializer().get_joined_payments, obj),
        ]:
            data = get_joined_payments(target)
            self.assertEqual([row['id'] for row in data], [joined.id])
            self.assertFalse(data[0]['allow_change'])

    def test_joined_payment_update_without_payment_paid_status_is_a_validation_error_and_leaves_no_log(self):
        from logger.models import LogJoinedPaymentStatusChange
        joined = self.make_joined_payment(self.jp_pending)
        self.remove('payment_status_paid_token')
        before = LogJoinedPaymentStatusChange.objects.count()
        serializer = JoinedPaymentSaveSerializer(joined, context={'request': SimpleNamespace(user=None)})
        with self.assertRaises(ValidationError):
            serializer.update(joined, {'status_token': 'JP_PAID'})
        self.assertEqual(LogJoinedPaymentStatusChange.objects.count(), before)
        joined.refresh_from_db()
        self.assertEqual(joined.status, self.jp_pending)

    def test_manual_payment_negative_balance_path_resolves_every_status_before_writing(self):
        from django.db import transaction
        from billing.models import PaymentMovement
        balance = PaymentType.objects.get(token='BALANCE')
        for with_invoice in (True, False):
            for config_token, missing in [
                ('payment_status_piggy_token', 'config'), ('payment_status_piggy_token', 'status'),
                ('invoice_status_paid_token', 'config'), ('invoice_status_paid_token', 'status'),
            ]:
                if not with_invoice and missing == 'status':
                    continue  # sense factura el helper només llegeix la config, no l'estat de factura
                with self.subTest(with_invoice=with_invoice, config_token=config_token, missing=missing):
                    with transaction.atomic():
                        sid = transaction.savepoint()
                        Payment.objects.filter(id=self.payment.id).update(
                            amount=Decimal('-100.00'), invoice=self._invoice(total=-100) if with_invoice else None)
                        self.remove(config_token, missing)
                        request = SimpleNamespace(user=None, data={
                            'id': self.payment.id, 'payment_date': '2026-11-30', 'payment_method': balance.id, 'amount': '-100.00'})
                        movements = PaymentMovement.objects.count()
                        with self.assertRaises(ValidationError):
                            PaymentViewSet().manual_payment(request)
                        self.assertEqual(Payment.objects.get(id=self.payment.id).status, self.status['1'])
                        self.assertEqual(PaymentMovement.objects.count(), movements)
                        transaction.savepoint_rollback(sid)
