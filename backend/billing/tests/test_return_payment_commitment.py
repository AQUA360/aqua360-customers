from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.db.models.signals import pre_save
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from billing.models import (
    CommitmentDeposit, CommitmentDepositStatus, Payment, PaymentCommitment, PaymentCommitmentStatus, PaymentMovement, PaymentStatus,
)
from billing.signals import payment_status_changed

CONFIG = {
    'payment_status_returned_token': ('PAY_RETURNED', PaymentStatus),
    'commitment_deposit_status_paid_token': ('CD_PAID', CommitmentDepositStatus),
    'commitment_deposit_status_partially_paid_token': ('CD_PARTIAL', CommitmentDepositStatus),
    'payment_commitment_status_paid_token': ('PC_PAID', PaymentCommitmentStatus),
    'payment_commitment_status_pending_token': ('PC_PENDING', PaymentCommitmentStatus),
    'payment_commitment_status_confirmed_token': ('PC_CONFIRMED', PaymentCommitmentStatus),
}


class ReturnCommitmentPaymentTests(TestCase):
    """Devolució d'un pagament de compromís: sense configuració d'estats no s'escriu res i respon 409."""

    def setUp(self):
        from coredata.models import ConfigProject

        self.ConfigProject = ConfigProject
        self.objs = {}
        for config_token, (token, model) in CONFIG.items():
            ConfigProject.objects.create(token=config_token, value=token)
            self.objs[config_token] = model.objects.create(token=token, name=token)
        self.pending = PaymentStatus.objects.create(token='PAY_PENDING', name='PAY_PENDING')
        # Configuració que necessiten els serveis i senyals de pagament, aliena a la devolució.
        ConfigProject.objects.create(token='payment_status_paid_token', value='PAY_PAID')
        ConfigProject.objects.create(token='direct_debit_token', value='DIRECT_DEBIT')
        for extra in ('piggy', 'cancelled', 'payoff'):
            ConfigProject.objects.create(token=f'payment_status_{extra}_token', value=f'PAY_{extra.upper()}')
        self.deposit = CommitmentDeposit.objects.create(
            token='CPRET', status=self.objs['commitment_deposit_status_paid_token'],
            total=Decimal('100.00'), remaining=Decimal('0.00'))
        self.guide = PaymentCommitment.objects.create(
            token='CPRET1', commitment_deposit=self.deposit, is_guide=True, amount=Decimal('50.00'),
            currently_paid=Decimal('50.00'), due_date=date(2026, 12, 1),
            status=self.objs['payment_commitment_status_paid_token'])
        self.payment = Payment.objects.create(
            token='CPRET01', commitment_deposit=self.deposit, amount=Decimal('50.00'),
            status=self.pending, due_date=date(2026, 12, 1))
        user = User.objects.create_superuser('return-payment', 'return-payment@example.com', 'x')
        self.client = APIClient()
        self.client.force_authenticate(user)
        self.url = reverse('paymentcommitment-return-payment')

    def post(self):
        return self.client.post(f'{self.url}?payment_id={self.payment.id}')

    def assert_untouched(self):
        self.payment.refresh_from_db()
        self.deposit.refresh_from_db()
        self.assertEqual(self.payment.status, self.pending)
        self.assertEqual(self.deposit.remaining, Decimal('0.00'))
        self.assertEqual(PaymentCommitment.objects.filter(commitment_deposit=self.deposit).count(), 1)
        self.assertTrue(pre_save.disconnect(payment_status_changed, sender=Payment))
        pre_save.connect(payment_status_changed, sender=Payment)

    def test_sense_configuracio_409_i_cap_escriptura(self):
        self.ConfigProject.objects.filter(token='payment_commitment_status_pending_token').delete()
        response = self.post()
        self.assertEqual(response.status_code, 409)
        self.assert_untouched()

    def test_configuracio_a_estat_inexistent_409(self):
        self.ConfigProject.objects.filter(token='commitment_deposit_status_partially_paid_token').update(value='NO-EXISTEIX')
        response = self.post()
        self.assertEqual(response.status_code, 409)
        self.assert_untouched()

    def test_pagament_sense_diposit_409(self):
        Payment.objects.filter(id=self.payment.id).update(commitment_deposit=None)
        response = self.post()
        self.assertEqual(response.status_code, 409)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, self.pending)

    def test_cas_feliç(self):
        response = self.post()
        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        self.payment.refresh_from_db()
        self.deposit.refresh_from_db()
        self.guide.refresh_from_db()
        self.assertEqual(self.payment.status, self.objs['payment_status_returned_token'])
        self.assertEqual(self.deposit.status, self.objs['commitment_deposit_status_partially_paid_token'])
        self.assertEqual(self.deposit.remaining, Decimal('50.00'))
        self.assertNotEqual(self.guide.status, self.objs['payment_commitment_status_paid_token'])
        self.assertEqual(self.guide.currently_paid, 0)

    def test_signals_reconnectats_despres_d_un_error(self):
        from unittest import mock

        with mock.patch('billing.views.payment_commitment_view.log_payment_status', side_effect=RuntimeError('boom')):
            response = self.post()
        self.assertEqual(response.status_code, 500)
        self.assertTrue(pre_save.disconnect(payment_status_changed, sender=Payment))
        pre_save.connect(payment_status_changed, sender=Payment)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, self.pending)

    def test_estat_duplicat_409_i_cap_escriptura(self):
        PaymentCommitmentStatus.objects.create(token='PC_PENDING', name='PC_PENDING bis')
        response = self.post()
        self.assertEqual(response.status_code, 409)
        self.assert_untouched()

    def test_error_a_l_ultima_escriptura_fa_rollback(self):
        from unittest import mock

        from logger.models import LogCommitmentDepositMovement, LogPaymentStatusChange

        counts = lambda: (
            PaymentCommitment.objects.count(), LogCommitmentDepositMovement.objects.count(),
            LogPaymentStatusChange.objects.count(), PaymentMovement.objects.count())
        before = counts()
        with mock.patch.object(CommitmentDeposit, 'save', side_effect=RuntimeError('boom')):
            response = self.post()
        self.assertEqual(response.status_code, 500)
        self.assertEqual(counts(), before)
        self.payment.refresh_from_db()
        self.deposit.refresh_from_db()
        self.guide.refresh_from_db()
        self.assertEqual(self.payment.status, self.pending)
        self.assertEqual(self.deposit.remaining, Decimal('0.00'))
        self.assertEqual(self.deposit.status, self.objs['commitment_deposit_status_paid_token'])
        self.assertEqual(self.guide.currently_paid, Decimal('50.00'))
        self.assertTrue(pre_save.disconnect(payment_status_changed, sender=Payment))
        pre_save.connect(payment_status_changed, sender=Payment)
