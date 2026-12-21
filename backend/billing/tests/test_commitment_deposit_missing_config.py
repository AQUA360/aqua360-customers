from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from billing.models import (
    CommitmentDeposit, CommitmentDepositStatus, Invoice, InvoiceStatus, Payment, PaymentCommitment,
    PaymentCommitmentStatus, PaymentStatus,
)
from billing.serializers.commitment_deposit_serializer import CommitmentDepositSaveSerializer
from billing.utils.payment_service import disconnect_payment_signals, reconnect_payment_signals
from contract.models import Contract
from coredata.models import ConfigProject
from logger.models import LogCommitmentDepositMovement

# (model, config_token, token de l'estat)
CANCEL_CASCADE_STATUSES = [
    (CommitmentDepositStatus, 'commitment_deposit_status_cancelled_token', 'CD_CANCELLED'),
    (PaymentCommitmentStatus, 'payment_commitment_status_partially_paid_token', 'PC_PARTIAL'),
    (PaymentCommitmentStatus, 'payment_commitment_status_pending_token', 'PC_PENDING'),
    (PaymentCommitmentStatus, 'payment_commitment_status_cancelled_token', 'PC_CANCELLED'),
    (PaymentStatus, 'payment_status_expired_token', 'P_EXPIRED'),
    (PaymentStatus, 'payment_status_pending_token', 'P_PENDING'),
    (PaymentStatus, 'payment_status_cancelled_token', 'P_CANCELLED'),
    (PaymentStatus, 'payment_status_paid_token', 'P_PAID'),
    (InvoiceStatus, 'invoice_status_confirmed_token', 'I_CONFIRMED'),
    (InvoiceStatus, 'invoice_status_paid_token', 'I_PAID'),
]


class CommitmentDepositMissingConfigBase(TestCase):

    @classmethod
    def setUpTestData(cls):
        # El crea-contracte dispara un signal que llegeix aquesta config
        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': '0'})
        for model, config_token, token in CANCEL_CASCADE_STATUSES:
            model.objects.create(token=token, name=token)
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': token})
        cls.cd_pending = CommitmentDepositStatus.objects.create(token='CD_PENDING', name='CD_PENDING')
        cls.user = get_user_model().objects.create_superuser(username='admin-config-compromis', password='x')

    def setUp(self):
        self.contract = Contract.objects.create(token='C-CONFIG')
        self.deposit = CommitmentDeposit.objects.create(
            token='CP-CONFIG', contract=self.contract, status=self.cd_pending,
            total=Decimal('100.00'), remaining=Decimal('100.00'), remaining_to_share=Decimal('0.00'))
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def break_config(self, config_token, missing):
        config = ConfigProject.objects.get(token=config_token)
        if missing == 'config':
            config.delete()
        else:
            config.value = 'MISSING_STATUS'
            config.save()


class CommitmentDepositSaveSerializerMissingConfigTests(CommitmentDepositMissingConfigBase):
    """Canviar l'estat d'un compromis sense la configuracio d'estats: 400 i res desat, no un 500."""

    def cancel(self, status_token='CD_CANCELLED'):
        self.deposit = CommitmentDeposit.objects.get(pk=self.deposit.pk)
        serializer = CommitmentDepositSaveSerializer(
            self.deposit, data={'status_token': status_token}, partial=True,
            context={'request': mock.Mock(user=self.user)})
        serializer.is_valid(raise_exception=True)
        return serializer.save()

    def assert_nothing_saved(self):
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.status, self.cd_pending)
        self.assertEqual(LogCommitmentDepositMovement.objects.filter(object=self.deposit).count(), 0)

    def test_cancel_updates_the_status_and_logs_it(self):
        self.cancel()
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.status.token, 'CD_CANCELLED')
        self.assertEqual(LogCommitmentDepositMovement.objects.filter(object=self.deposit).count(), 1)

    def test_missing_configuration_or_status_is_a_validation_error_and_nothing_is_saved(self):
        for model, config_token, _token in CANCEL_CASCADE_STATUSES:
            for missing in ('config', 'status'):
                # De l'estat pagat de pagament nomes es fa servir el token (per excloure): no cal que existeixi la fila
                if config_token == 'payment_status_paid_token' and missing == 'status':
                    continue
                with self.subTest(config_token=config_token, missing=missing):
                    from django.db import transaction
                    with transaction.atomic():
                        sid = transaction.savepoint()
                        self.break_config(config_token, missing)
                        with self.assertRaises(ValidationError):
                            self.cancel()
                        self.assert_nothing_saved()
                        transaction.savepoint_rollback(sid)

    def test_unknown_status_token_is_a_validation_error(self):
        with self.assertRaises(ValidationError):
            self.cancel('NO_EXISTEIX')
        self.assert_nothing_saved()

    def test_failure_in_the_cascade_rolls_back_the_log_the_status_and_the_writes(self):
        quota = PaymentCommitment.objects.create(
            commitment_deposit=self.deposit, status=PaymentCommitmentStatus.objects.get(token='PC_PENDING'),
            amount=Decimal('10.00'))
        payment = Payment.objects.create(
            commitment_deposit=self.deposit, status=PaymentStatus.objects.get(token='P_PENDING'), amount=Decimal('10.00'))
        # Falla a payment.save(), despres del log i de l'update de quotes
        with mock.patch.object(Payment, 'save', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                self.cancel()
        self.assert_nothing_saved()
        quota.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(quota.status.token, 'PC_PENDING')
        self.assertEqual(payment.status.token, 'P_PENDING')

    def test_duplicated_status_row_is_a_validation_error_and_nothing_is_saved(self):
        CommitmentDepositStatus.objects.create(token='CD_CANCELLED', name='CD_CANCELLED duplicat')
        with self.assertRaises(ValidationError):
            self.cancel()
        self.assert_nothing_saved()
        PaymentStatus.objects.create(token='P_PENDING', name='P_PENDING duplicat')
        CommitmentDepositStatus.objects.filter(name='CD_CANCELLED duplicat').delete()
        with self.assertRaises(ValidationError):
            self.cancel()
        self.assert_nothing_saved()

    def test_duplicated_configuration_is_a_validation_error_and_nothing_is_saved(self):
        ConfigProject.objects.create(token='payment_status_paid_token', value='ALTRE')
        with self.assertRaises(ValidationError):
            self.cancel()
        self.assert_nothing_saved()

    def test_non_cancel_status_change_does_not_need_the_cascade_configuration(self):
        CommitmentDepositStatus.objects.create(token='CD_OTHER', name='CD_OTHER')
        for _model, config_token, token in CANCEL_CASCADE_STATUSES:
            if token != 'CD_CANCELLED':
                ConfigProject.objects.filter(token=config_token).delete()
        self.cancel('CD_OTHER')
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.status.token, 'CD_OTHER')


class CommitmentDepositSignalMissingConfigTests(CommitmentDepositMissingConfigBase):
    """El signal de cancel·lacio nomes registra l'error (logger.error): no peta ni bloqueja el desat."""

    def test_missing_config_only_logs_and_does_not_raise(self):
        ConfigProject.objects.filter(token='payment_status_sent_token').delete()
        cancelled = CommitmentDepositStatus.objects.get(token='CD_CANCELLED')
        with self.assertLogs('billing.signals', level='ERROR') as logs:
            self.deposit.status = cancelled
            self.deposit.save()
        self.assertTrue(any('cascade_commitment_deposit_cancellation' in line for line in logs.output))
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.status, cancelled)

    def test_missing_cancelled_deposit_config_only_logs_and_does_not_raise(self):
        cancelled = CommitmentDepositStatus.objects.get(token='CD_CANCELLED')
        ConfigProject.objects.filter(token='commitment_deposit_status_cancelled_token').delete()
        with self.assertLogs('billing.signals', level='ERROR') as logs:
            self.deposit.status = cancelled
            self.deposit.save()
        self.assertTrue(any('commitment_deposit_pre_save' in line for line in logs.output))


class LiquidateAllMissingConfigTests(CommitmentDepositMissingConfigBase):

    def call(self):
        return self.client.put(reverse('commitmentdeposit-liquidate-all', args=[self.deposit.pk]))

    def test_liquidate_all_without_paid_status_configuration_is_a_400(self):
        for missing in ('config', 'status'):
            with self.subTest(missing=missing):
                from django.db import transaction
                with transaction.atomic():
                    sid = transaction.savepoint()
                    self.break_config('payment_status_paid_token', missing)
                    response = self.call()
                    self.assertEqual(response.status_code, 400)
                    transaction.savepoint_rollback(sid)

    def test_liquidate_all_with_configuration_is_ok(self):
        self.assertEqual(self.call().status_code, 200)


class ManageCommitmentDepositRequestMissingConfigTests(CommitmentDepositMissingConfigBase):

    CONFIG = {
        'invoice_status_paid_token': (InvoiceStatus, 'I_PAID'),
        'invoice_status_payoff_token': (InvoiceStatus, 'I_PAYOFF'),
        'invoice_status_dropped_token': (InvoiceStatus, 'I_DROPPED'),
        'invoice_status_pending_token': (InvoiceStatus, 'I_PENDING'),
        'invoice_status_commitment_token': (InvoiceStatus, 'I_COMMITMENT'),
        'invoice_status_cancelled_token': (InvoiceStatus, 'I_CANCELLED'),
        'invoice_status_expired_token': (InvoiceStatus, 'I_EXPIRED'),
        'payment_status_commitment_token': (PaymentStatus, 'P_COMMITMENT'),
        'payment_status_paid_token': (PaymentStatus, 'P_PAID'),
        'commitment_deposit_status_partially_paid_token': (CommitmentDepositStatus, 'CD_PARTIAL'),
        'commitment_deposit_status_pending_token': (CommitmentDepositStatus, 'CD_PENDING'),
        'payment_commitment_status_pending_token': (PaymentCommitmentStatus, 'PC_PENDING'),
    }

    def setUp(self):
        super().setUp()
        for config_token, (model, token) in self.CONFIG.items():
            model.objects.get_or_create(token=token, defaults={'name': token})
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': token})
        CommitmentDepositStatus.objects.filter(token='CD_PENDING').update(is_default=True)
        PaymentCommitmentStatus.objects.filter(token='PC_PENDING').update(is_default=True)

    def call(self):
        return self.client.post(reverse('manage-commitment-deposit-request'), {'step': '1'}, format='json')

    def test_missing_configuration_or_status_is_a_400(self):
        from django.db import transaction
        for config_token in self.CONFIG:
            for missing in ('config', 'status'):
                with self.subTest(config_token=config_token, missing=missing):
                    with transaction.atomic():
                        sid = transaction.savepoint()
                        self.break_config(config_token, missing)
                        response = self.call()
                        self.assertEqual(response.status_code, 400)
                        transaction.savepoint_rollback(sid)

    def test_missing_default_status_is_a_400(self):
        CommitmentDepositStatus.objects.update(is_default=False)
        self.assertEqual(self.call().status_code, 400)
        CommitmentDepositStatus.objects.filter(token='CD_PENDING').update(is_default=True)
        PaymentCommitmentStatus.objects.update(is_default=False)
        self.assertEqual(self.call().status_code, 400)
