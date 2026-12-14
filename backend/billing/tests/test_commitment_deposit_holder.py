from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from billing.models import CommitmentDepositStatus, InvoiceStatus, PaymentCommitmentStatus, PaymentStatus
from contract.models import Contract
from coredata.models import ConfigProject, Person


class CommitmentDepositHolderTests(TestCase):
    """Pas 1 de la vista de compromisos: titular quan s'entra des del contracte."""

    @classmethod
    def setUpTestData(cls):
        for config_token, model, token in [
            ('invoice_status_paid_token', InvoiceStatus, 'I_PAID'),
            ('invoice_status_payoff_token', InvoiceStatus, 'I_PAYOFF'),
            ('invoice_status_dropped_token', InvoiceStatus, 'I_DROPPED'),
            ('invoice_status_pending_token', InvoiceStatus, 'I_PENDING'),
            ('invoice_status_commitment_token', InvoiceStatus, 'I_COMMITMENT'),
            ('invoice_status_cancelled_token', InvoiceStatus, 'I_CANCELLED'),
            ('invoice_status_expired_token', InvoiceStatus, 'I_EXPIRED'),
            ('payment_status_commitment_token', PaymentStatus, 'P_COMMITMENT'),
            ('payment_status_paid_token', PaymentStatus, 'P_PAID'),
            ('commitment_deposit_status_partially_paid_token', CommitmentDepositStatus, 'CD_PARTIAL'),
            ('commitment_deposit_status_pending_token', CommitmentDepositStatus, 'CD_PENDING'),
            ('payment_commitment_status_pending_token', PaymentCommitmentStatus, 'PC_PENDING'),
        ]:
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': token})
            model.objects.create(token=token, name=token)
        CommitmentDepositStatus.objects.filter(token='CD_PENDING').update(is_default=True)
        PaymentCommitmentStatus.objects.filter(token='PC_PENDING').update(is_default=True)

        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': '0'})
        cls.holder = Person.objects.create(token='HOLDER', name='Anna', surname='Serra')
        cls.contract = Contract.objects.create(token='CONTRACT', holder=cls.holder)

        cls.user = User.objects.create_user('tester', password='x')
        cls.user.user_permissions.add(*Permission.objects.filter(codename__in=[
            'add_commitmentdeposit', 'change_commitmentdeposit', 'view_commitmentdeposit']))

    def _step1(self, selected_contract):
        client = APIClient()
        client.force_authenticate(self.user)
        response = client.post(reverse('manage-commitment-deposit-request'), {
            'step': '1', 'selected_contract': selected_contract,
        }, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_holder_sent_by_screen_is_used(self):
        data = self._step1({
            'id': self.contract.id, 'token': self.contract.token,
            'holder': self.holder.id, 'holder_token': self.holder.token, 'holder_full_name': 'Nom enviat',
        })
        self.assertEqual(data['holder'], {'id': self.holder.id, 'token': 'HOLDER', 'name': 'Nom enviat'})

    def test_holder_taken_from_contract_when_name_missing(self):
        data = self._step1({
            'id': self.contract.id, 'token': self.contract.token, 'holder_token': self.holder.token,
        })
        self.assertEqual(data['holder'], {'id': self.holder.id, 'token': 'HOLDER', 'name': 'Anna Serra'})
