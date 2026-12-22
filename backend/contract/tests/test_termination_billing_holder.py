from unittest.mock import patch

from django.test import TestCase

from contract.models import Contract, ContractRequest, ContractStatus, ContractTerminationRequest
from contract.serializers.contract_termination_request_serializer import ContractTerminationRequestSerializer
from coredata.models import ConfigProject, Person
from service.models import Company


class TerminationBillingHolderNameTest(TestCase):
    """El destinatari que es mostra ha de ser el mateix que farà servir el generador."""

    @classmethod
    def setUpTestData(cls):
        # Les necessiten els senyals i el serialitzador de la baixa
        for token in ('contract_terminated_status', 'invoice_type_invoice_token', 'token_returned_invoice_serie'):
            ConfigProject.objects.update_or_create(token=token, defaults={'value': f'BH_{token}'})
        contract = Contract.objects.create(
            company=Company.objects.create(name='Company BH'), token='CON-BH',
            status=ContractStatus.objects.create(token='BH_ACTIVE', name='Actiu'), is_active=True,
        )
        cls.termination = ContractTerminationRequest.objects.create(contract=contract)

    def link_request(self, name, **kwargs):
        holder = Person.objects.create(name=name, surname='Test', token=f'P-{name}')
        request = ContractRequest.objects.create(holder=holder, token=f'CR-{name}', **kwargs)
        request.contract_termination_requests.add(self.termination)

    def billing_holder_name(self):
        # El detall del contracte no es prova aquí (demana tota la configuració d'estats)
        with patch('contract.serializers.contract_termination_request_serializer.import_string') as contract_serializer:
            contract_serializer.return_value.return_value.data = {}
            return ContractTerminationRequestSerializer(self.termination).data['billing_holder_name']

    def test_holder_of_the_active_request_billing_the_cut_reading(self):
        self.link_request('NoCut', bill_cut_reading=False)
        self.link_request('Inactive', bill_cut_reading=True, is_active=False)
        self.link_request('Billing', bill_cut_reading=True)

        self.assertEqual(self.billing_holder_name(), 'Billing Test')

    def test_none_when_no_request_bills_the_cut_reading(self):
        self.link_request('NoCut', bill_cut_reading=False)

        self.assertIsNone(self.billing_holder_name())
