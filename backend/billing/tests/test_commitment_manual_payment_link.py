from datetime import date
from decimal import Decimal

from django.db import transaction
from django.test import TestCase
from rest_framework.exceptions import ValidationError

from billing.serializers.payment_commitment_serializer import PaymentCommitmentSaveSerializer

from billing.models import (
    CommitmentDeposit, CommitmentDepositStatus, Payment, PaymentCommitment, PaymentCommitmentStatus, PaymentStatus,
)
from contract.models import Contract, PaymentType, PiggyBank, PiggyBankMovement
from coredata.models import ConfigProject
from logger.models import LogCommitmentDepositMovement


class CommitmentManualPaymentLinkTests(TestCase):
    """«Introduir pagament» d'un compromís: vincula un pagament sol·licitat o crea'n un de nou només si queden quotes lliures."""

    @classmethod
    def setUpTestData(cls):
        payment_status_tokens = {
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
        }
        cls.payment_status = {}
        for config_token, (token, name) in payment_status_tokens.items():
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': token})
            cls.payment_status[token] = PaymentStatus.objects.create(token=token, name=name)

        for config_token, value in {
            'commitment_deposit_status_paid_token': 'CD_PAID',
            'commitment_deposit_status_partially_paid_token': 'CD_PARTIAL',
            'commitment_deposit_status_cancelled_token': 'CD_CANCELLED',
            'payment_commitment_status_paid_token': 'PC_PAID',
            'payment_commitment_status_partially_paid_token': 'PC_PARTIAL',
            'payment_commitment_status_pending_token': 'PC_PENDING',
            'payment_commitment_status_confirmed_token': 'PC_CONFIRMED',
            'payment_commitment_status_cancelled_token': 'PC_CANCELLED',
            'direct_debit_token': 'DIRECT_DEBIT',
            'bank_payment_token': 'BANK_PAYMENT',
            'contract_terminated_status': '0',
        }.items():
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': value})
        cls.deposit_status = {
            token: CommitmentDepositStatus.objects.create(token=token, name=token)
            for token in ('CD_PENDING', 'CD_PAID', 'CD_PARTIAL', 'CD_CANCELLED')
        }
        cls.pc_status = {
            token: PaymentCommitmentStatus.objects.create(token=token, name=token)
            for token in ('PC_PAID', 'PC_PARTIAL', 'PC_PENDING', 'PC_CONFIRMED', 'PC_CANCELLED')
        }
        PaymentType.objects.create(token='CARD', name='Targeta')
        PaymentType.objects.create(token='BALANCE', name='Saldo')

    def setUp(self):
        self.contract = Contract.objects.create(token='C-COMPROMIS')
        self.deposit = CommitmentDeposit.objects.create(
            token='CP0001', contract=self.contract, status=self.deposit_status['CD_PENDING'], total=Decimal('300.00'),
            remaining=Decimal('300.00'), remaining_to_share=Decimal('0.00'))

    def add_quota(self, index, status, amount='100.00'):
        return PaymentCommitment.objects.create(
            token=f'CP000100{index}', commitment_deposit=self.deposit, is_guide=True,
            amount=Decimal(amount), currently_paid=Decimal('0.00'), due_date=date(2026, 6 + index, 27),
            status=self.pc_status[status])

    def add_requested_payment(self, index, amount='100.00'):
        return Payment.objects.create(
            token=f'CP00010{index}', commitment_deposit=self.deposit, contract=self.contract,
            amount=Decimal(amount), status=self.payment_status['1'],
            payment_type='Targeta', payment_type_token='CARD', due_date=date(2026, 6 + index, 27))

    def enter_payment(self, amount='100.00', **extra):
        data = {
            'commitment_deposit_id': self.deposit.id, 'payment_date': '2026-11-11', 'currently_paid': amount,
            'payment_type_id': PaymentType.objects.get(token='CARD').id, 'is_guide': False, **extra,
        }
        serializer = PaymentCommitmentSaveSerializer(data=data, context={'user': None})
        serializer.is_valid(raise_exception=True)
        return serializer.save()

    def deposit_payments(self):
        return Payment.objects.filter(commitment_deposit=self.deposit)

    def test_linking_collects_the_requested_payment_without_creating_another(self):
        for index in range(3):
            self.add_quota(index, 'PC_CONFIRMED')
        requested = self.add_requested_payment(1)

        self.enter_payment(payment_id=requested.id, new_payer_name='Pagador Extern', new_payer_nif='X0000000')

        requested.refresh_from_db()
        self.assertEqual(self.deposit_payments().count(), 1)
        self.assertEqual(requested.status, self.payment_status['0'])
        self.assertEqual(requested.payment_date, date(2026, 11, 11))
        self.assertEqual(requested.payer_final, 'Pagador Extern')
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('200.00'))
        self.assertEqual(PaymentCommitment.objects.filter(
            commitment_deposit=self.deposit, is_guide=True, status=self.pc_status['PC_PAID']).count(), 1)
        self.assertEqual(PaymentCommitment.objects.filter(commitment_deposit=self.deposit, is_guide=False).count(), 1)

    def test_linking_ignores_the_amount_sent_by_the_client(self):
        for index in range(3):
            self.add_quota(index, 'PC_CONFIRMED')
        requested = self.add_requested_payment(1)

        self.enter_payment(amount='999.00', payment_id=requested.id)

        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('200.00'))

    def test_linking_rejects_payments_that_are_not_pending_requests_of_the_commitment(self):
        self.add_quota(0, 'PC_CONFIRMED')
        paid = self.add_requested_payment(1)
        Payment.objects.filter(id=paid.id).update(status=self.payment_status['0'])
        other_deposit = CommitmentDeposit.objects.create(token='CP0002', contract=self.contract, total=Decimal('100.00'))
        other = Payment.objects.create(
            token='CP000201', commitment_deposit=other_deposit, amount=Decimal('100.00'),
            status=self.payment_status['1'], payment_type='Targeta', payment_type_token='CARD')

        for payment in (paid, other):
            with self.assertRaises(ValidationError):
                self.enter_payment(payment_id=payment.id)

        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('300.00'))

    def test_new_payment_is_created_when_there_are_free_installments(self):
        self.add_quota(0, 'PC_CONFIRMED')
        self.add_quota(1, 'PC_PENDING')
        self.add_quota(2, 'PC_PENDING')

        self.enter_payment(amount='150.00')

        payment = self.deposit_payments().get()
        self.assertEqual(payment.status, self.payment_status['0'])
        self.assertEqual(payment.amount, Decimal('150.00'))
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('150.00'))

    def assert_validation_error_and_nothing_saved(self, config_token, missing, action, extra_checks=None):
        """Esborra la config (o fa que apunti a un estat inexistent), executa l'acció i comprova 400 i res desat."""
        with self.subTest(config_token=config_token, missing=missing):
            # Savepoint propi: l'estat inicial es recupera encara que el serializer ja faci rollback.
            with transaction.atomic():
                sid = transaction.savepoint()
                config = ConfigProject.objects.get(token=config_token)
                if missing == 'config':
                    config.delete()
                else:
                    config.value = 'MISSING_STATUS'
                    config.save()

                with self.assertRaises(ValidationError):
                    action()

                self.assertFalse(LogCommitmentDepositMovement.objects.filter(object=self.deposit).exists())
                self.deposit.refresh_from_db()
                self.assertEqual(self.deposit.remaining, Decimal('300.00'))
                self.assertEqual(self.deposit.status, self.deposit_status['CD_PENDING'])
                if extra_checks:
                    extra_checks()
                transaction.savepoint_rollback(sid)

    def test_missing_status_configuration_is_a_validation_error_and_changes_nothing(self):
        """Si falta la config d'un estat (o l'estat apuntat) no es pot respondre amb un 500 ni deixar res mig fet."""
        self.add_quota(0, 'PC_PENDING')
        # «cancelled» només es compara per token: aquí només té sentit esborrar-ne la fila (vegeu el test següent).
        for config_token, cases in [
            ('payment_commitment_status_paid_token', ('config', 'status')),
            ('payment_commitment_status_partially_paid_token', ('config', 'status')),
            ('payment_commitment_status_pending_token', ('config', 'status')),
            ('commitment_deposit_status_paid_token', ('config', 'status')),
            ('commitment_deposit_status_partially_paid_token', ('config', 'status')),
            ('commitment_deposit_status_cancelled_token', ('config',)),
            ('payment_status_paid_token', ('config', 'status')),
            ('payment_status_pending_token', ('config', 'status')),
        ]:
            for missing in cases:
                self.assert_validation_error_and_nothing_saved(
                    config_token, missing, lambda: self.enter_payment(amount='100.00'),
                    extra_checks=lambda: self.assertFalse(self.deposit_payments().exists()))

    def test_cancelled_config_pointing_to_a_missing_status_does_not_block_payments(self):
        """«cancelled» només es llegeix com a token per comparar-lo amb l'estat del compromís: no cal que existeixi l'estat."""
        self.add_quota(0, 'PC_PENDING')
        ConfigProject.objects.filter(token='commitment_deposit_status_cancelled_token').update(value='MISSING_STATUS')

        self.enter_payment(amount='100.00')

        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('200.00'))

    def test_missing_status_configuration_when_linking_a_requested_payment(self):
        self.add_quota(1, 'PC_CONFIRMED')
        requested = self.add_requested_payment(1)

        def nothing_collected():
            requested.refresh_from_db()
            self.assertEqual(requested.status, self.payment_status['1'])
            self.assertEqual(PaymentCommitment.objects.get(token='CP0001001').status, self.pc_status['PC_CONFIRMED'])

        for config_token, cases in [
            ('payment_status_pending_token', ('config',)),
            ('payment_commitment_status_confirmed_token', ('config',)),
            ('payment_status_paid_token', ('config', 'status')),
        ]:
            for missing in cases:
                self.assert_validation_error_and_nothing_saved(
                    config_token, missing, lambda: self.enter_payment(payment_id=requested.id),
                    extra_checks=nothing_collected)

    def test_missing_status_configuration_when_a_payment_is_set_to_paid(self):
        """El signal que cobra un pagament sol·licitat també ha de donar un error de validació, no un 500."""
        self.add_quota(1, 'PC_CONFIRMED')
        requested = self.add_requested_payment(1)

        def set_to_paid():
            payment = Payment.objects.get(id=requested.id)
            payment.status = self.payment_status['0']
            payment.save()

        def still_pending():
            self.assertEqual(Payment.objects.get(id=requested.id).status, self.payment_status['1'])

        for config_token, cases in [
            ('payment_status_paid_token', ('config', 'status')),
            ('payment_status_expired_token', ('config', 'status')),
            ('payment_status_piggy_token', ('config',)),
            ('commitment_deposit_status_cancelled_token', ('config',)),
        ]:
            for missing in cases:
                self.assert_validation_error_and_nothing_saved(
                    config_token, missing, set_to_paid, extra_checks=still_pending)

    def test_new_payment_cannot_exceed_the_free_installments(self):
        self.add_quota(0, 'PC_CONFIRMED')
        self.add_quota(1, 'PC_CONFIRMED')
        self.add_quota(2, 'PC_PENDING')

        with self.assertRaises(ValidationError):
            self.enter_payment(amount='100.01')

        self.assertFalse(self.deposit_payments().exists())
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('300.00'))

    def test_new_payment_is_blocked_when_all_installments_are_requested(self):
        for index in range(3):
            self.add_quota(index, 'PC_CONFIRMED')

        with self.assertRaises(ValidationError):
            self.enter_payment()

        self.assertFalse(self.deposit_payments().exists())
        self.assertFalse(PaymentCommitment.objects.filter(commitment_deposit=self.deposit, is_guide=False).exists())
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('300.00'))

    def test_deposit_sent_as_model_field_is_validated_too(self):
        for index in range(3):
            self.add_quota(index, 'PC_CONFIRMED')
        data = {
            'commitment_deposit': self.deposit.id, 'payment_date': '2026-11-11', 'currently_paid': '100.00',
            'payment_type_id': PaymentType.objects.get(token='CARD').id, 'is_guide': False,
        }
        serializer = PaymentCommitmentSaveSerializer(data=data, context={'user': None})
        serializer.is_valid(raise_exception=True)

        with self.assertRaises(ValidationError):
            serializer.save()

        self.assertFalse(self.deposit_payments().exists())
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('300.00'))

    def test_contradictory_deposit_ids_are_rejected(self):
        other = CommitmentDeposit.objects.create(token='CP0003', contract=self.contract, total=Decimal('100.00'))
        data = {
            'commitment_deposit': other.id, 'commitment_deposit_id': self.deposit.id, 'payment_date': '2026-11-11',
            'currently_paid': '100.00', 'payment_type_id': PaymentType.objects.get(token='CARD').id, 'is_guide': False,
        }
        serializer = PaymentCommitmentSaveSerializer(data=data, context={'user': None})
        self.assertFalse(serializer.is_valid())

    def test_linking_does_not_consume_free_installments(self):
        free = self.add_quota(0, 'PC_PENDING')
        confirmed = self.add_quota(1, 'PC_CONFIRMED')
        self.add_quota(2, 'PC_CONFIRMED')
        requested = self.add_requested_payment(1)

        self.enter_payment(payment_id=requested.id)

        free.refresh_from_db()
        confirmed.refresh_from_db()
        self.assertEqual(free.status, self.pc_status['PC_PENDING'])
        self.assertEqual(free.currently_paid, Decimal('0.00'))
        self.assertEqual(confirmed.status, self.pc_status['PC_PAID'])

    def test_linking_pays_the_installment_of_the_linked_payment(self):
        older = self.add_quota(0, 'PC_CONFIRMED')
        linked = self.add_quota(1, 'PC_CONFIRMED')
        requested = self.add_requested_payment(1)

        self.enter_payment(payment_id=requested.id)

        older.refresh_from_db()
        linked.refresh_from_db()
        self.assertEqual(older.status, self.pc_status['PC_CONFIRMED'])
        self.assertEqual(linked.status, self.pc_status['PC_PAID'])

    def test_linking_is_rejected_when_the_installment_cannot_be_identified(self):
        self.add_quota(0, 'PC_CONFIRMED')
        requested = self.add_requested_payment(1)  # cap quota confirmada amb el seu venciment

        with self.assertRaises(ValidationError):
            self.enter_payment(payment_id=requested.id)

        requested.refresh_from_db()
        self.assertEqual(requested.status, self.payment_status['1'])

    def test_linking_is_rejected_when_several_installments_match(self):
        self.add_quota(1, 'PC_CONFIRMED')
        PaymentCommitment.objects.create(
            token='CP0001009', commitment_deposit=self.deposit, is_guide=True, amount=Decimal('100.00'),
            currently_paid=Decimal('0.00'), due_date=date(2026, 7, 27), status=self.pc_status['PC_CONFIRMED'])
        requested = self.add_requested_payment(1)

        with self.assertRaises(ValidationError):
            self.enter_payment(payment_id=requested.id)

    def give_balance(self, amount):
        piggy_bank = PiggyBank.objects.create(token='PB0001', amount=Decimal(amount))
        self.contract.piggy_bank = piggy_bank
        self.contract.save()
        return piggy_bank

    def test_linking_with_balance_discounts_it_once(self):
        for index in range(3):
            self.add_quota(index, 'PC_CONFIRMED')
        requested = self.add_requested_payment(1)
        piggy_bank = self.give_balance('300.00')

        self.enter_payment(payment_id=requested.id, payment_type_id=PaymentType.objects.get(token='BALANCE').id)

        piggy_bank.refresh_from_db()
        self.assertEqual(piggy_bank.amount, Decimal('200.00'))
        self.assertEqual(PiggyBankMovement.objects.filter(piggy_bank=piggy_bank, is_positive=False).count(), 1)

    def test_linking_with_balance_that_does_not_cover_the_payment_is_rejected(self):
        for index in range(3):
            self.add_quota(index, 'PC_CONFIRMED')
        requested = self.add_requested_payment(1)
        piggy_bank = self.give_balance('50.00')

        with self.assertRaises(ValidationError):
            self.enter_payment(payment_id=requested.id, payment_type_id=PaymentType.objects.get(token='BALANCE').id)

        piggy_bank.refresh_from_db()
        requested.refresh_from_db()
        self.assertEqual(piggy_bank.amount, Decimal('50.00'))
        self.assertEqual(requested.status, self.payment_status['1'])
        self.assertFalse(PiggyBankMovement.objects.filter(piggy_bank=piggy_bank).exists())

    def test_partial_payment_on_a_deposit_without_status_marks_it_as_partially_paid(self):
        # L'estat del dipòsit és nullable: un pagament parcial no ha de petar
        CommitmentDeposit.objects.filter(id=self.deposit.id).update(status=None)
        for index in range(3):
            self.add_quota(index, 'PC_PENDING')

        self.enter_payment(amount='100.00')

        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.status, self.deposit_status['CD_PARTIAL'])
        self.assertEqual(self.deposit.remaining, Decimal('200.00'))

    def test_full_payment_on_a_deposit_without_status_marks_it_as_paid(self):
        CommitmentDeposit.objects.filter(id=self.deposit.id).update(status=None)
        for index in range(3):
            self.add_quota(index, 'PC_PENDING')

        self.enter_payment(amount='300.00')

        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.status, self.deposit_status['CD_PAID'])
        self.assertEqual(self.deposit.remaining, Decimal('0.00'))
