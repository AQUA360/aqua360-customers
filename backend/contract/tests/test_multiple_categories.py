from django.contrib.auth import get_user_model
from django.test import TestCase

from communication.views.manage_communication_process_view import filter_by_contract
from contract.filters.contract_filter import ContractFilter
from contract.filters.contract_request_filter import ContractRequestFilter
from contract.models import Contract, ContractCategory, ContractRequest, ContractStatus
from contract.serializers.contract_request_base_serializer import ContractRequestSerializer
from contract.serializers.contract_request_serializer import ContractRequestSaveSerializer
from contract.serializers.contract_serializer import (
    ContractListSerializer, ContractMinimalListSerializer, ContractSerializer,
)
from contract.utils.contract_csv_export import contract_row_values
from contract.utils.contract_list_queryset import _termination_status_tokens, contract_list_page_queryset
from coredata.models import ConfigProject


class MultipleCategoriesTest(TestCase):
    """Un contracte i una sol·licitud poden tenir diverses categories."""

    @classmethod
    def setUpTestData(cls):
        # Un valor que no coincideix amb cap estat evita el flux de fiances de baixa del signal.
        ConfigProject.objects.update_or_create(
            token='contract_terminated_status', defaults={'value': 'CAT_UNUSED_TERMINATED'}
        )
        for token in ('contract_termination_cancelled_token', 'contract_termination_finished_token',
                      'contract_termination_completed_token'):
            ConfigProject.objects.get_or_create(token=token, defaults={'value': token})
        # Guarda els estats en memòria: que no passin d'aquesta prova a les altres.
        _termination_status_tokens.cache_clear()
        cls.addClassCleanup(_termination_status_tokens.cache_clear)
        cls.status = ContractStatus.objects.create(token='CAT_ACTIVE', name='Actiu')
        cls.main, cls.b, cls.a, cls.other = [
            ContractCategory.objects.create(token=f'CAT-{name}', name=name)
            for name in ('Principal', 'Beta', 'Alfa', 'Altra')
        ]
        cls.user = get_user_model().objects.create_superuser('cat-user', 'cat@example.com', 'x')

    def _contract(self, token='CAT-1', categories=()):
        contract = Contract.objects.create(token=token, status=self.status, is_active=True)
        contract.set_categories(categories)
        contract.save()
        return contract

    def _save_request(self, data, instance=None):
        if instance is None:
            data = {'token': 'CAT-REQ', **data}
        serializer = ContractRequestSaveSerializer(instance, data=data, partial=instance is not None)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return ContractRequest.objects.get(pk=serializer.instance.pk)

    def _update_contract(self, contract, data):
        class Request:
            user = self.user
        serializer = ContractSerializer(contract, data=data, partial=True, context={'request': Request()})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Contract.objects.get(pk=contract.pk)

    def test_main_goes_first_and_is_not_repeated(self):
        contract = self._contract(categories=[self.main, self.b, self.a, self.main])
        self.assertEqual(contract.category, self.main)
        self.assertEqual(contract.all_categories, [self.main, self.a, self.b])
        # Un importador que només escriu la categoria única no la duplica.
        Contract.objects.filter(pk=contract.pk).update(category=self.b)
        contract = Contract.objects.get(pk=contract.pk)
        self.assertEqual(contract.all_categories, [self.b, self.a])

    def test_request_create_update_and_clear(self):
        request = self._save_request({'category_ids': [self.main.id, self.a.id]})
        self.assertEqual(request.all_categories, [self.main, self.a])
        names = [c['name'] for c in ContractRequestSerializer(request).get_fields()['categories'].to_representation(
            request.all_categories)]
        self.assertEqual(names, ['Principal', 'Alfa'])

        request = self._save_request({'total_persons': 2}, request)
        self.assertEqual(request.all_categories, [self.main, self.a])
        request = self._save_request({'category_ids': [self.b.id]}, request)
        self.assertEqual(request.all_categories, [self.b])
        request = self._save_request({'category_ids': []}, request)
        self.assertEqual(request.all_categories, [])

    def test_request_still_accepts_single_category(self):
        request = self._save_request({'category': self.main.id})
        self.assertEqual(request.all_categories, [self.main])

    def test_unknown_category_is_rejected(self):
        serializer = ContractRequestSaveSerializer(data={'token': 'X', 'category_ids': [0]})
        self.assertFalse(serializer.is_valid())
        self.assertIn('category_ids', serializer.errors)

    def test_contract_update_and_clear(self):
        contract = self._contract(categories=[self.main])
        contract = self._update_contract(contract, {'category_ids': [self.a.id, self.main.id]})
        self.assertEqual(contract.all_categories, [self.a, self.main])
        contract = self._update_contract(contract, {'category_id': self.main.id})
        self.assertEqual(contract.all_categories, [self.main])
        contract = self._update_contract(contract, {'category_ids': []})
        self.assertEqual(contract.all_categories, [])

    def test_filters_match_any_category_without_duplicates(self):
        contract = self._contract(categories=[self.main, self.a, self.b])
        self._contract('CAT-2', [self.other])
        request = self._save_request({'category_ids': [self.main.id, self.a.id, self.b.id]})
        for ids in ([self.a.id], [self.main.id], [self.main.id, self.a.id, self.b.id]):
            value = ','.join(map(str, ids))
            contracts = ContractFilter(data={'category': value}, queryset=Contract.objects.all()).qs
            self.assertEqual(list(contracts), [contract])
            requests = ContractRequestFilter(data={'category': value}, queryset=ContractRequest.objects.all()).qs
            self.assertEqual(list(requests), [request])
        found = ContractRequestFilter(data={'search': 'Alfa'}, queryset=ContractRequest.objects.all()).qs
        self.assertEqual(list(found), [request])

    def test_lists_and_export_show_all_names(self):
        contract = self._contract(categories=[self.main, self.b, self.a])
        for serializer in (ContractMinimalListSerializer, ContractListSerializer):
            field = serializer().fields['category_name']
            self.assertEqual(field.get_attribute(contract), 'Principal, Alfa, Beta')
        self.assertIn('Principal, Alfa, Beta', contract_row_values(contract, [], {}, {}))

    def test_list_does_not_query_per_contract(self):
        for i in range(3):
            self._contract(f'CAT-N{i}', [self.main, self.a])
        contracts = list(contract_list_page_queryset().filter(token__startswith='CAT-N'))
        with self.assertNumQueries(0):
            self.assertEqual({c.category_names for c in contracts}, {'Principal, Alfa'})
