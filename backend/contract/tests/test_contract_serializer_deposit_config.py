from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from billing.models import CommitmentDeposit, CommitmentDepositStatus, PaymentStatus
from contract.models import Contract, ContractRequestType
from contract.serializers.contract_serializer import ContractSerializer
from contract.views.contract_view import ContractViewSet
from coredata.models import ConfigProject
from service.models import Exploitation

PAID_TOKEN = 'commitment_deposit_status_paid_token'
CANCELLED_TOKEN = 'commitment_deposit_status_cancelled_token'


class ContractSerializerDepositConfigTests(TestCase):
    """Fitxa de contracte: no peta si falta la configuració o l'estat dels dipòsits de compromís."""

    def setUp(self):
        user = get_user_model().objects.create_superuser('dep-cfg', 'dep-cfg@example.com', 'x')
        self.client = APIClient()
        self.client.force_authenticate(user)
        # El signal post_save de Contract la llegeix; no es prova el flux de baixa
        ConfigProject.objects.create(token='contract_terminated_status', value='DEP_UNUSED_TERMINATED')
        self.contract = Contract.objects.create(token='CT-DEP-CFG', is_active=True)

    def _deposit(self, token, status=None, remaining='10.00'):
        return CommitmentDeposit.objects.create(
            token=token, contract=self.contract, status=status, remaining=Decimal(remaining)
        )

    def _active(self):
        return ContractSerializer().get_active_commitment_deposits(self.contract)

    def _total(self):
        return ContractSerializer().get_total_in_commitment_deposits(self.contract)

    def test_sense_cap_config(self):
        self.assertEqual(self._active(), 0)
        self.assertEqual(self._total(), 0)

    def test_nomes_falta_config_pagat(self):
        cancelled = CommitmentDepositStatus.objects.create(token='CANCELLED')
        ConfigProject.objects.create(token=CANCELLED_TOKEN, value='CANCELLED')
        self._deposit('CD-1', cancelled)
        self._deposit('CD-2', None)
        self.assertEqual(self._active(), 1)
        self.assertEqual(self._total(), Decimal('10.00'))

    def test_nomes_falta_config_cancellat(self):
        paid = CommitmentDepositStatus.objects.create(token='PAID')
        ConfigProject.objects.create(token=PAID_TOKEN, value='PAID')
        self._deposit('CD-1', paid)
        self._deposit('CD-2', None)
        self.assertEqual(self._active(), 1)
        self.assertEqual(self._total(), Decimal('20.00'))

    def test_config_apuntant_a_estat_inexistent(self):
        ConfigProject.objects.create(token=PAID_TOKEN, value='NO-EXISTEIX')
        ConfigProject.objects.create(token=CANCELLED_TOKEN, value='NO-EXISTEIX-2')
        self._deposit('CD-1')
        self.assertEqual(self._active(), 1)
        self.assertEqual(self._total(), Decimal('10.00'))

    def test_cas_normal_amb_estats_i_config(self):
        paid = CommitmentDepositStatus.objects.create(token='PAID')
        cancelled = CommitmentDepositStatus.objects.create(token='CANCELLED')
        pending = CommitmentDepositStatus.objects.create(token='PENDING')
        ConfigProject.objects.create(token=PAID_TOKEN, value='PAID')
        ConfigProject.objects.create(token=CANCELLED_TOKEN, value='CANCELLED')
        self._deposit('CD-PAID', paid, '5.00')
        self._deposit('CD-CANCELLED', cancelled, '7.00')
        self._deposit('CD-PENDING-1', pending, '10.00')
        self._deposit('CD-PENDING-2', pending, '20.00')
        self.assertEqual(self._active(), 2)
        # El total només exclou els cancel·lats (els pagats hi compten pel seu romanent)
        self.assertEqual(self._total(), Decimal('35.00'))

    def test_sense_config_amb_diposits(self):
        self._deposit('CD-1', remaining='3.00')
        self._deposit('CD-2', remaining='4.00')
        self.assertEqual(self._active(), 2)
        self.assertEqual(self._total(), Decimal('7.00'))

    def test_detall_api_sense_config(self):
        self._deposit('CD-1')
        # Configuració aliena als dipòsits que el detall necessita (sense config de dipòsits)
        for token in (
            'claim_request_status_accepted_token', 'claim_request_status_pending_token',
            'contract_termination_cancelled_token', 'contract_termination_completed_token',
            'invoice_type_invoice_token', 'vulnerability_request_status_pending_token',
        ):
            ConfigProject.objects.create(token=token, value='DEP_UNUSED_' + token)
        for token in ('payment_status_expired_token', 'payment_status_returned_token'):
            PaymentStatus.objects.create(token='DEP_' + token)
            ConfigProject.objects.create(token=token, value='DEP_' + token)
        exploitation = Exploitation.objects.create(name='Explotacio prova')
        self.contract.contract_request_type = ContractRequestType.objects.create(
            token='DEP-TYPE', name='Tipus prova', exploitation=exploitation
        )
        self.contract.save()
        # El queryset del llistat exigeix configuració aliena als dipòsits: aquí es prova el detall
        with patch.object(ContractViewSet, 'get_queryset', return_value=Contract.objects.all()):
            response = self.client.get(f'/contract/contract/{self.contract.id}/')
        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        self.assertEqual(response.data['active_commitment_deposits'], 1)
