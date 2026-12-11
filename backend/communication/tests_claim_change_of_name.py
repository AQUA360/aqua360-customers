from django.test import TestCase

from communication.views import manage_communication_process_view as view
from contract.models import (
    Contract, ContractStatus, ContractTerminationRequest, ContractTerminationStatus,
    ContractTerminationType,
)
from coredata.models import ConfigProject, Person, PersonContact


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
        ConfigProject.objects.update_or_create(token='message_type_email_token', defaults={'value': 'email'})
        old_holder = Person.objects.create(token='P-OLD', name='Titular antic')
        other_holder = Person.objects.create(token='P-DEF', name='Titular d\'una baixa definitiva')
        self.name_change_contract = self.terminated_contract('C-NC', old_holder, name_change, completed)
        self.definitive_contract = self.terminated_contract('C-DEF', other_holder, definitive, completed)

    def terminated_contract(self, token, holder, type_, status):
        email = PersonContact.objects.create(person=holder, email=f'{token.lower()}@example.test')
        contract = Contract.objects.create(
            token=token, holder=holder, status=self.terminated, is_active=True, person_contact_email=email)
        ContractTerminationRequest.objects.create(contract=contract, type=type_, status=status, is_active=True)
        return contract

    def filter_contracts(self, **extra):
        excluded = []
        data = {
            'contracts': [{'id': self.name_change_contract.id}, {'id': self.definitive_contract.id}],
            'person_type': ['holder'], 'address_type': 'contract', 'message_types': ['email'], **extra,
        }
        persons = view.filter_by_contract(data, [], excluded=excluded)
        dropped = {
            contract['token'] for entry in excluded if 'contract_not_active' in entry['reasons']
            for contract in entry['contracts']
        }
        recipients = {(person['token'], contract['token']) for person in persons for contract in person['contracts']}
        return dropped, recipients

    def test_terminated_contracts_are_dropped_by_default(self):
        dropped, recipients = self.filter_contracts()
        self.assertEqual(dropped, {'C-NC', 'C-DEF'})
        self.assertEqual(recipients, set())

    def test_completed_change_of_name_is_kept_for_claims(self):
        dropped, recipients = self.filter_contracts(include_change_of_name=True)
        self.assertEqual(dropped, {'C-DEF'})
        # El destinatari és el titular antic, el de la baixa; el de la baixa definitiva no hi és
        self.assertEqual(recipients, {('P-OLD', 'C-NC')})
