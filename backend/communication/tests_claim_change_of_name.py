from django.test import TestCase

from communication.views import manage_communication_process_view as view
from contract.models import (
    Contract, ContractStatus, ContractTerminationRequest, ContractTerminationStatus,
    ContractTerminationType,
)
from coredata.models import ConfigProject, Person


class FilterByContractChangeOfNameTests(TestCase):
    """La gestió d'impagats comunica els contractes de baixa per canvi de nom finalitzat;
    la resta de contractes que no estan d'alta continuen fora."""

    def setUp(self):
        view._CONFIG_CACHE.clear()
        ConfigProject.objects.update_or_create(token='contract_active_token', defaults={'value': 'active'})
        ConfigProject.objects.update_or_create(
            token='contract_termination_completed_token', defaults={'value': 'completed'})
        ConfigProject.objects.update_or_create(
            token='contract_termination_cancelled_token', defaults={'value': 'cancelled'})
        # El senyal de Contract exigeix aquesta configuració; un valor que no coincideix amb
        # l'estat de baixa evita generar la devolució de fiances
        ConfigProject.objects.update_or_create(
            token='contract_terminated_status', defaults={'value': 'not-used'})
        self.terminated = ContractStatus.objects.create(token='terminated', name='Baixa')
        completed = ContractTerminationStatus.objects.create(token='completed', name='Finalitzada')
        name_change = ContractTerminationType.objects.create(token='nc', name='Canvi de nom', is_change_of_name=True)
        definitive = ContractTerminationType.objects.create(token='def', name='Baixa')
        holder = Person.objects.create(token='P-OLD', name='Titular antic')
        self.name_change_contract = self.terminated_contract('C-NC', holder, name_change, completed)
        self.definitive_contract = self.terminated_contract('C-DEF', holder, definitive, completed)

    def terminated_contract(self, token, holder, type_, status):
        contract = Contract.objects.create(token=token, holder=holder, status=self.terminated, is_active=True)
        ContractTerminationRequest.objects.create(contract=contract, type=type_, status=status, is_active=True)
        return contract

    def dropped(self, **extra):
        excluded = []
        data = {
            'contracts': [{'id': self.name_change_contract.id}, {'id': self.definitive_contract.id}],
            'person_type': ['holder'], 'address_type': 'contract', 'message_types': [], **extra,
        }
        view.filter_by_contract(data, [], excluded=excluded)
        return {
            contract['token'] for entry in excluded if 'contract_not_active' in entry['reasons']
            for contract in entry['contracts']
        }

    def test_terminated_contracts_are_dropped_by_default(self):
        self.assertEqual(self.dropped(), {'C-NC', 'C-DEF'})

    def test_completed_change_of_name_is_kept_for_claims(self):
        self.assertEqual(self.dropped(include_change_of_name=True), {'C-DEF'})
