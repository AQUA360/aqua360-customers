from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models.signals import post_save
from django.test import TestCase
from rest_framework.exceptions import ValidationError

from billing.models import CommitmentDeposit, CommitmentDepositStatus, Invoice, Payment, PaymentStatus
from billing.serializers.payment_serializer import PaymentSaveSerializer
from billing.signals import update_payment
from billing.utils.commitment_deposit_service import update_deposit
from billing.utils.payment_service import disconnect_payment_signals, reconnect_payment_signals
from contract.models import Contract
from coredata.models import ConfigProject


class UpdateDepositMissingStatusesTests(TestCase):
    """update_deposit en actualitzar un pagament: sense estats de dipòsit configurats és un error de validació (400), no un 500."""

    @classmethod
    def setUpTestData(cls):
        cls.paid = PaymentStatus.objects.create(token='0', name='Pagat')
        cls.pending = PaymentStatus.objects.create(token='1', name='Pendent')
        ConfigProject.objects.update_or_create(token='payment_status_paid_token', defaults={'value': '0'})
        # El crea-contracte dispara un signal que llegeix aquesta config
        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': '0'})
        for config_token, value in {
            'commitment_deposit_status_paid_token': 'CD_PAID',
            'commitment_deposit_status_partially_paid_token': 'CD_PARTIAL',
            'commitment_deposit_status_cancelled_token': 'CD_CANCELLED',
        }.items():
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': value})
        cls.deposit_status = {
            token: CommitmentDepositStatus.objects.create(token=token, name=token)
            for token in ('CD_PENDING', 'CD_PAID', 'CD_PARTIAL', 'CD_CANCELLED')
        }

    def setUp(self):
        self.contract = Contract.objects.create(token='C-COMPROMIS')
        # Els signals de factura necessiten molta configuració que aquí no importa: es crea sense ells
        disconnect_payment_signals()
        try:
            self.invoice = Invoice.objects.create(contract=self.contract, total_final=100)
        finally:
            reconnect_payment_signals()
        self.payment = Payment.objects.create(
            token='P0001', contract=self.contract, invoice=self.invoice, amount=Decimal('100.00'),
            status=self.pending, payment_type='Targeta', payment_type_token='CARD', due_date=date(2026, 11, 27))

    def add_deposit(self):
        deposit = CommitmentDeposit.objects.create(
            token='CP0001', contract=self.contract, status=self.deposit_status['CD_PENDING'],
            total=Decimal('100.00'), remaining=Decimal('0.00'), remaining_to_share=Decimal('0.00'))
        deposit.invoices.add(self.invoice)
        return deposit

    def set_status(self, status):
        # Update directe: no es volen disparar els signals, només provar update_deposit
        Payment.objects.filter(id=self.payment.id).update(status=status)
        self.payment.refresh_from_db()

    def remove_config(self, config_token, missing):
        config = ConfigProject.objects.get(token=config_token)
        if missing == 'config':
            config.delete()
        else:
            config.value = 'MISSING_STATUS'
            config.save()

    def assert_validation_error_and_nothing_saved(self, config_token, missing, action, deposit):
        """Esborra la config (o fa que apunti a un estat inexistent), executa l'acció i comprova 400 i res desat."""
        with self.subTest(config_token=config_token, missing=missing):
            with transaction.atomic():
                sid = transaction.savepoint()
                self.remove_config(config_token, missing)
                with self.assertRaises(ValidationError):
                    action()
                deposit.refresh_from_db()
                self.assertEqual(deposit.status, self.deposit_status['CD_PENDING'])
                transaction.savepoint_rollback(sid)

    def test_paid_payment_without_deposit_does_not_need_the_deposit_statuses(self):
        self.set_status(self.paid)
        CommitmentDepositStatus.objects.all().delete()
        ConfigProject.objects.filter(token__startswith='commitment_deposit_status_').delete()

        update_deposit(self.payment)

    def test_payment_without_invoice_is_ignored(self):
        deposit = self.add_deposit()
        deposit.invoices.clear()
        Payment.objects.filter(id=self.payment.id).update(invoice=None, status=self.paid)
        self.payment.refresh_from_db()

        update_deposit(self.payment)

        deposit.refresh_from_db()
        self.assertEqual(deposit.status, self.deposit_status['CD_PENDING'])

    def test_unpaid_payment_does_not_touch_the_deposit(self):
        deposit = self.add_deposit()
        ConfigProject.objects.filter(token__startswith='commitment_deposit_status_').delete()

        update_deposit(self.payment)

        deposit.refresh_from_db()
        self.assertEqual(deposit.status, self.deposit_status['CD_PENDING'])

    def test_paid_payment_updates_the_deposit_status(self):
        deposit = self.add_deposit()
        self.set_status(self.paid)

        update_deposit(self.payment)

        deposit.refresh_from_db()
        self.assertEqual(deposit.status, self.deposit_status['CD_PAID'])

    def test_missing_deposit_status_configuration_is_a_validation_error_and_changes_nothing(self):
        deposit = self.add_deposit()
        self.set_status(self.paid)
        for config_token, cases in [
            ('commitment_deposit_status_paid_token', ('config', 'status')),
            ('commitment_deposit_status_partially_paid_token', ('config', 'status')),
            ('commitment_deposit_status_cancelled_token', ('config',)),
        ]:
            for missing in cases:
                self.assert_validation_error_and_nothing_saved(
                    config_token, missing, lambda: update_deposit(self.payment), deposit)

    def test_missing_paid_payment_status_is_a_validation_error(self):
        deposit = self.add_deposit()
        self.set_status(self.paid)
        for missing in ('config', 'status'):
            self.assert_validation_error_and_nothing_saved(
                'payment_status_paid_token', missing, lambda: update_deposit(self.payment), deposit)

    def test_serializer_rolls_back_and_reconnects_signals_after_a_missing_status(self):
        """Amb els signals desconnectats (is_excluded) i un error, el pagament no es desa i els signals tornen a estar connectats."""
        deposit = self.add_deposit()
        Payment.objects.filter(id=self.payment.id).update(status=self.paid)
        self.payment.refresh_from_db()
        CommitmentDepositStatus.objects.filter(token='CD_PAID').delete()

        serializer = PaymentSaveSerializer(self.payment, data={'is_excluded': True}, partial=True)
        serializer.is_valid(raise_exception=True)
        with self.assertRaises(ValidationError):
            serializer.save()

        self.payment.refresh_from_db()
        self.assertFalse(self.payment.is_excluded)
        deposit.refresh_from_db()
        self.assertEqual(deposit.status, self.deposit_status['CD_PENDING'])
        # disconnect() torna True només si el receptor estava connectat; després es deixa com estava
        self.assertTrue(post_save.disconnect(update_payment, sender=Payment))
        post_save.connect(update_payment, sender=Payment)

    def test_serializer_with_a_missing_payment_status_row_is_a_validation_error_and_changes_nothing(self):
        """Config present però sense la fila de l'estat pagat: 400 en lloc d'un 500, res desat i signals reconnectats."""
        deposit = self.add_deposit()
        Payment.objects.filter(id=self.payment.id).update(status=self.pending)
        self.payment.refresh_from_db()
        PaymentStatus.objects.filter(token='0').delete()

        serializer = PaymentSaveSerializer(self.payment, data={'status_token': '0'}, partial=True)
        serializer.is_valid(raise_exception=True)
        with self.assertRaises(ValidationError):
            serializer.save()

        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, self.pending)
        deposit.refresh_from_db()
        self.assertEqual(deposit.status, self.deposit_status['CD_PENDING'])
        self.assertTrue(post_save.disconnect(update_payment, sender=Payment))
        post_save.connect(update_payment, sender=Payment)
