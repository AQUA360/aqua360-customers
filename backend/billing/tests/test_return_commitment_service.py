import json
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.db.models.signals import pre_save
from django.test import TestCase
from django.urls import reverse
from django.utils.translation import gettext
from rest_framework.test import APIClient

from billing.models import (
    CommitmentDeposit, CommitmentDepositStatus, InvoiceStatus, Payment, PaymentCommitment,
    PaymentCommitmentAllocation, PaymentCommitmentStatus, PaymentMovement, PaymentStatus, RejectMotive,
)
from billing.serializers.commitment_deposit_serializer import CommitmentDepositSaveSerializer
from billing.serializers.payment_commitment_serializer import PaymentCommitmentSaveSerializer
from billing.signals import payment_status_changed
from billing.utils.commitment_return_service import CommitmentReturnConflict
from contract.models import Contract, PaymentType
from coredata.models import ConfigProject
from logger.models import LogCommitmentDepositMovement


class ReturnCommitmentServiceTests(TestCase):
    """Retorn (manual i bancari) d'un pagament de compromís: les quotes es reobren, no se'n creen de noves."""

    @classmethod
    def setUpTestData(cls):
        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': '0'})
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
        for config_token, (token, name) in {
            'invoice_status_paid_token': ('PAID', 'Pagada'),
            'invoice_status_confirmed_token': ('CONFIRMED', 'Confirmada'),
            'invoice_status_expired_token': ('EXPIRED', 'Vençuda'),
        }.items():
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': token})
            InvoiceStatus.objects.create(token=token, name=name)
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
        cls.card = PaymentType.objects.create(token='CARD', name='Targeta')
        cls.direct_debit = PaymentType.objects.create(token='DIRECT_DEBIT', name='Domiciliació')
        cls.motive = RejectMotive.objects.create(token='AM04', name='Fons insuficients')
        cls.user = get_user_model().objects.create_superuser(username='admin-retorn-compromis', password='x')

    def setUp(self):
        self.contract = Contract.objects.create(token='C-COMPROMIS')
        self.deposit = CommitmentDeposit.objects.create(
            token='CP0001', contract=self.contract, status=self.deposit_status['CD_PENDING'], total=Decimal('300.00'),
            remaining=Decimal('300.00'), remaining_to_share=Decimal('0.00'))
        self.quotas = [self.add_quota(index) for index in range(3)]
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    # --- Ajudes ---------------------------------------------------------------------------------

    def add_quota(self, index, status='PC_PENDING', amount='100.00', paid='0.00'):
        return PaymentCommitment.objects.create(
            token=f'CP000100{index}', commitment_deposit=self.deposit, is_guide=True,
            amount=Decimal(amount), currently_paid=Decimal(paid), due_date=date(2026, 6 + index, 27),
            status=self.pc_status[status])

    def enter_payment(self, amount, payment_type=None):
        """Cobrament manual d'un import lliure: crea un pagament pagat i l'aplica a les quotes."""
        serializer = PaymentCommitmentSaveSerializer(data={
            'commitment_deposit_id': self.deposit.id, 'payment_date': '2026-11-11', 'currently_paid': amount,
            'payment_type_id': (payment_type or self.card).id, 'is_guide': False,
        }, context={'user': self.user})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Payment.objects.filter(commitment_deposit=self.deposit).order_by('-id').first()

    def return_manual(self, payment):
        url = reverse('paymentcommitment-return-payment')
        return self.client.post(f'{url}?payment_id={payment.id}')

    def return_bank(self, payment):
        rejection = {'id': payment.id, 'skip_return': False, 'rjt_dt': '2026-12-01',
                     'motive_id': self.motive.id, 'motive': self.motive.name}
        data = {
            'payments_to_return': json.dumps([rejection]),
            'return_payments': json.dumps([payment.id]),
            'claim_payments': json.dumps([]),
            'return_date': '2026-12-01',
        }
        return self.client.post(reverse('payment-manage-rejection-payments'), data, format='multipart')

    def guide_quotas(self):
        return PaymentCommitment.objects.filter(commitment_deposit=self.deposit, is_guide=True).order_by('due_date')

    def assert_signals_connected(self):
        self.assertTrue(pre_save.disconnect(payment_status_changed, sender=Payment))
        pre_save.connect(payment_status_changed, sender=Payment)

    def assert_quotas_pending_and_unchanged_in_number(self):
        quotas = list(self.guide_quotas())
        self.assertEqual(len(quotas), 3)
        self.assertEqual(sum(q.amount for q in quotas), self.deposit.total)
        for quota in quotas:
            self.assertEqual(quota.currently_paid, Decimal('0.00'))
            self.assertEqual(quota.status, self.pc_status['PC_PENDING'])

    # --- Tests ----------------------------------------------------------------------------------

    def test_retorn_manual_de_250_sobre_3_quotes_de_100_no_crea_quotes(self):
        payment = self.enter_payment('250.00')
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('50.00'))

        response = self.return_manual(payment)

        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        self.deposit.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(payment.status, self.payment_status['-2'])
        self.assertEqual(self.deposit.remaining, Decimal('300.00'))
        self.assertEqual(self.deposit.remaining_to_share, Decimal('0.00'))
        self.assert_quotas_pending_and_unchanged_in_number()

    def test_retorn_manual_parcial_deixa_la_quota_parcialment_pagada(self):
        first = self.enter_payment('100.00')
        second = self.enter_payment('50.00')
        quotas = list(self.guide_quotas())
        self.assertEqual(quotas[1].currently_paid, Decimal('50.00'))
        self.assertEqual(quotas[1].status, self.pc_status['PC_PARTIAL'])

        # El segon pagament (50) torna la quota 2 a pendent; el primer queda pagat
        self.assertEqual(self.return_manual(second).status_code, 200)

        quotas = list(self.guide_quotas())
        self.assertEqual(quotas[0].status, self.pc_status['PC_PAID'])
        self.assertEqual(quotas[1].currently_paid, Decimal('0.00'))
        self.assertEqual(quotas[1].status, self.pc_status['PC_PENDING'])
        first.refresh_from_db()
        self.assertEqual(first.status, self.payment_status['0'])

    def test_allocations_s_omplen_en_aplicar_el_pagament(self):
        payment = self.enter_payment('250.00')

        allocations = list(PaymentCommitmentAllocation.objects.filter(payment=payment).order_by('payment_commitment__due_date'))
        self.assertEqual([a.amount for a in allocations], [Decimal('100.00'), Decimal('100.00'), Decimal('50.00')])
        self.assertEqual([a.payment_commitment_id for a in allocations], [q.id for q in self.quotas])

    def test_allocations_s_omplen_en_cobrar_un_pagament_sollicitat(self):
        for quota in self.quotas:
            PaymentCommitment.objects.filter(id=quota.id).update(status=self.pc_status['PC_CONFIRMED'])
        requested = Payment.objects.create(
            token='CP000101', commitment_deposit=self.deposit, contract=self.contract, amount=Decimal('100.00'),
            status=self.payment_status['1'], payment_type='Targeta', payment_type_token='CARD',
            due_date=self.quotas[1].due_date)
        serializer = PaymentCommitmentSaveSerializer(data={
            'commitment_deposit_id': self.deposit.id, 'payment_date': '2026-11-11', 'currently_paid': '100.00',
            'payment_type_id': self.card.id, 'is_guide': False, 'payment_id': requested.id,
        }, context={'user': self.user})
        serializer.is_valid(raise_exception=True)
        serializer.save()

        allocations = PaymentCommitmentAllocation.objects.filter(payment=requested)
        self.assertEqual([(a.payment_commitment_id, a.amount) for a in allocations],
                         [(self.quotas[1].id, Decimal('100.00'))])

    def test_doble_retorn_manual_el_segon_es_409_i_no_canvia_res(self):
        payment = self.enter_payment('250.00')
        self.assertEqual(self.return_manual(payment).status_code, 200)
        movements = PaymentMovement.objects.filter(payment=payment).count()
        logs = LogCommitmentDepositMovement.objects.filter(object=self.deposit).count()

        response = self.return_manual(payment)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(str(response.data['detail']), gettext(
            "This payment has already been returned; it cannot be returned twice."))
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('300.00'))
        self.assertEqual(PaymentMovement.objects.filter(payment=payment).count(), movements)
        self.assertEqual(LogCommitmentDepositMovement.objects.filter(object=self.deposit).count(), logs)
        self.assertEqual(PaymentCommitment.objects.filter(
            commitment_deposit=self.deposit, is_guide=False, currently_paid__lt=0).count(), 1)
        self.assert_quotas_pending_and_unchanged_in_number()
        self.assert_signals_connected()

    def test_retorn_manual_i_despres_bancari_no_es_duplica(self):
        payment = self.enter_payment('250.00', payment_type=self.direct_debit)
        self.assertEqual(self.return_manual(payment).status_code, 200)

        response = self.return_bank(payment)

        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('300.00'))
        self.assertEqual(PaymentCommitment.objects.filter(
            commitment_deposit=self.deposit, is_guide=False, currently_paid__lt=0).count(), 1)
        self.assert_quotas_pending_and_unchanged_in_number()

    def test_retorn_bancari_i_despres_manual_no_es_duplica(self):
        payment = self.enter_payment('250.00', payment_type=self.direct_debit)
        response = self.return_bank(payment)
        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        payment.refresh_from_db()
        self.assertEqual(payment.status, self.payment_status['-2'])
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('300.00'))
        self.assert_quotas_pending_and_unchanged_in_number()

        response = self.return_manual(payment)

        self.assertEqual(response.status_code, 409)
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('300.00'))
        self.assertEqual(PaymentCommitment.objects.filter(
            commitment_deposit=self.deposit, is_guide=False, currently_paid__lt=0).count(), 1)
        self.assert_quotas_pending_and_unchanged_in_number()

    def test_retorn_de_compromis_cancellat_es_rebutja_manual(self):
        payment = self.enter_payment('250.00')
        CommitmentDeposit.objects.filter(id=self.deposit.id).update(status=self.deposit_status['CD_CANCELLED'])
        before = list(self.guide_quotas().values_list('id', 'status_id', 'currently_paid'))

        response = self.return_manual(payment)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(str(response.data['detail']), gettext(
            "The payment cannot be returned because the payment commitment is cancelled. When a commitment "
            "is cancelled its installments are voided and cannot be reopened; the payment is not modified."))
        self.deposit.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('50.00'))
        self.assertEqual(payment.status, self.payment_status['0'])
        self.assertEqual(list(self.guide_quotas().values_list('id', 'status_id', 'currently_paid')), before)
        self.assertEqual(PaymentCommitment.objects.filter(commitment_deposit=self.deposit, is_guide=False).count(), 1)
        self.assert_signals_connected()

    def test_retorn_bancari_de_compromis_cancellat_se_salta_i_processa_la_resta(self):
        payment = self.enter_payment('250.00', payment_type=self.direct_debit)
        CommitmentDeposit.objects.filter(id=self.deposit.id).update(status=self.deposit_status['CD_CANCELLED'])
        before = list(self.guide_quotas().values_list('id', 'status_id', 'currently_paid'))
        # Un segon compromís, actiu, al mateix fitxer
        other = CommitmentDeposit.objects.create(
            token='CP0002', contract=self.contract, status=self.deposit_status['CD_PAID'], total=Decimal('100.00'),
            remaining=Decimal('0.00'))
        quota = PaymentCommitment.objects.create(
            token='CP0002001', commitment_deposit=other, is_guide=True, amount=Decimal('100.00'),
            currently_paid=Decimal('100.00'), due_date=date(2026, 7, 27), status=self.pc_status['PC_PAID'])
        other_payment = Payment.objects.create(
            token='CP000201', commitment_deposit=other, contract=self.contract, amount=Decimal('100.00'),
            status=self.payment_status['0'], payment_type='Domiciliació', payment_type_token='DIRECT_DEBIT',
            payment_date=date(2026, 11, 11), due_date=date(2026, 7, 27))

        rejections = [
            {'id': p.id, 'skip_return': False, 'rjt_dt': '2026-12-01', 'motive_id': self.motive.id, 'motive': self.motive.name}
            for p in (payment, other_payment)]
        response = self.client.post(reverse('payment-manage-rejection-payments'), {
            'payments_to_return': json.dumps(rejections),
            'return_payments': json.dumps([payment.id, other_payment.id]),
            'claim_payments': json.dumps([]),
            'return_date': '2026-12-01',
        }, format='multipart')

        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        by_payment = {r['payment_id']: r for r in response.data['rejections']}
        # Compromís cancel·lat: avís, i ni quotes, ni saldo ni estat del compromís canvien
        self.assertTrue(by_payment[payment.id]['commitment_return_skipped'])
        self.assertEqual(by_payment[payment.id]['commitment_return_message'], gettext(
            "The payment has not been returned to the commitment because the payment commitment is cancelled; "
            "the commitment is not modified."))
        self.assertFalse(by_payment[other_payment.id]['commitment_return_skipped'])
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('50.00'))
        self.assertEqual(self.deposit.status, self.deposit_status['CD_CANCELLED'])
        self.assertEqual(list(self.guide_quotas().values_list('id', 'status_id', 'currently_paid')), before)
        self.assertEqual(PaymentCommitment.objects.filter(commitment_deposit=self.deposit, is_guide=False).count(), 1)
        self.assertTrue(PaymentCommitmentAllocation.objects.filter(payment=payment).exists())
        # El pagament en si consta retornat (el banc l'ha retornat)
        payment.refresh_from_db()
        self.assertEqual(payment.status, self.payment_status['-2'])
        # La resta del fitxer es processa amb normalitat
        other.refresh_from_db()
        quota.refresh_from_db()
        other_payment.refresh_from_db()
        self.assertEqual(other_payment.status, self.payment_status['-2'])
        self.assertEqual(other.remaining, Decimal('100.00'))
        self.assertEqual(quota.status, self.pc_status['PC_PENDING'])
        self.assertEqual(quota.currently_paid, Decimal('0.00'))
        self.assert_signals_connected()

    def test_doble_cancellacio_no_crea_un_segon_registre(self):
        def cancel():
            instance = CommitmentDeposit.objects.get(id=self.deposit.id)
            serializer = CommitmentDepositSaveSerializer(
                instance, data={'status_token': 'CD_CANCELLED'}, partial=True, context={})
            serializer.is_valid(raise_exception=True)
            serializer.save()

        cancel()
        logs = LogCommitmentDepositMovement.objects.filter(object=self.deposit).count()
        self.assertEqual(logs, 1)
        self.assertEqual(CommitmentDeposit.objects.get(id=self.deposit.id).status, self.deposit_status['CD_CANCELLED'])

        with self.assertRaises(CommitmentReturnConflict) as raised:
            cancel()

        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(LogCommitmentDepositMovement.objects.filter(object=self.deposit).count(), logs)

    def test_pagament_sense_allocations_es_reparteix_a_l_inrevés_sense_crear_quotes(self):
        # Pagament anterior al registre d'allocations: quotes 1 i 2 pagades senceres i la 3 a mitges
        PaymentCommitment.objects.all().delete()
        quotas = [
            self.add_quota(0, 'PC_PAID', paid='100.00'),
            self.add_quota(1, 'PC_PAID', paid='100.00'),
            self.add_quota(2, 'PC_PARTIAL', paid='50.00'),
        ]
        CommitmentDeposit.objects.filter(id=self.deposit.id).update(
            remaining=Decimal('50.00'), remaining_to_share=Decimal('250.00'), status=self.deposit_status['CD_PARTIAL'])
        payment = Payment.objects.create(
            token='CP000101', commitment_deposit=self.deposit, contract=self.contract, amount=Decimal('150.00'),
            status=self.payment_status['0'], payment_type='Targeta', payment_type_token='CARD',
            payment_date=date(2026, 11, 11), due_date=date(2026, 8, 27))
        self.assertFalse(PaymentCommitmentAllocation.objects.filter(payment=payment).exists())

        response = self.return_manual(payment)

        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        for quota in quotas:
            quota.refresh_from_db()
        # Primer es buida la quota més recent (50) i després la del mig (100); la primera queda pagada
        self.assertEqual([q.currently_paid for q in quotas], [Decimal('100.00'), Decimal('0.00'), Decimal('0.00')])
        self.assertEqual([q.status for q in quotas],
                         [self.pc_status['PC_PAID'], self.pc_status['PC_PENDING'], self.pc_status['PC_PENDING']])
        self.assertEqual(self.guide_quotas().count(), 3)
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining, Decimal('200.00'))
        self.assertEqual(self.deposit.remaining_to_share, Decimal('100.00'))

    def test_retorn_d_un_de_dos_pagaments_de_la_mateixa_quota_la_deixa_parcialment_pagada(self):
        first = self.enter_payment('50.00')
        self.enter_payment('50.00')
        self.assertEqual(self.guide_quotas()[0].status, self.pc_status['PC_PAID'])

        response = self.return_manual(first)

        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        quota = self.guide_quotas()[0]
        self.assertEqual(quota.currently_paid, Decimal('50.00'))
        self.assertEqual(quota.status, self.pc_status['PC_PARTIAL'])

    def test_repartiment_historic_no_desfa_el_que_reserva_un_altre_pagament(self):
        # La quota 1 té 100 pagats: 60 d'un pagament sense repartiment i 40 d'un altre amb repartiment vigent
        PaymentCommitment.objects.all().delete()
        quota = self.add_quota(0, 'PC_PAID', paid='100.00')
        old_payment = Payment.objects.create(
            token='CP000102', commitment_deposit=self.deposit, contract=self.contract, amount=Decimal('100.00'),
            status=self.payment_status['0'], payment_type='Targeta', payment_type_token='CARD',
            payment_date=date(2026, 11, 11), due_date=date(2026, 8, 27))
        other_payment = Payment.objects.create(
            token='CP000103', commitment_deposit=self.deposit, contract=self.contract, amount=Decimal('40.00'),
            status=self.payment_status['0'], payment_type='Targeta', payment_type_token='CARD',
            payment_date=date(2026, 11, 12), due_date=date(2026, 8, 27))
        PaymentCommitmentAllocation.objects.create(
            payment=other_payment, payment_commitment=quota, amount=Decimal('40.00'))
        CommitmentDeposit.objects.filter(id=self.deposit.id).update(
            remaining=Decimal('200.00'), remaining_to_share=Decimal('100.00'),
            status=self.deposit_status['CD_PARTIAL'])

        response = self.return_manual(old_payment)

        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        quota.refresh_from_db()
        # Només es desfan els 60 no reservats; els 40 de l'altre pagament continuen cobrats
        self.assertEqual(quota.currently_paid, Decimal('40.00'))
        self.assertEqual(quota.status, self.pc_status['PC_PARTIAL'])

    def test_signals_reconnectats_despres_d_un_error_al_retorn_bancari(self):
        payment = self.enter_payment('250.00', payment_type=self.direct_debit)

        with mock.patch('billing.views.payment_view.apply_commitment_return', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                self.return_bank(payment)

        self.assert_signals_connected()
        payment.refresh_from_db()
        self.deposit.refresh_from_db()
        self.assertEqual(payment.status, self.payment_status['0'])
        self.assertEqual(self.deposit.remaining, Decimal('50.00'))
