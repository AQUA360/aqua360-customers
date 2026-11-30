"""Observacions del contracte: només l'autor en pot editar el text (#3080)."""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from contract.models import Contract, ContractObservation
from contract.views.contract_observation_view import ContractObservationViewSet


def _user(username):
    user = User.objects.create_user(username, f'{username}@example.com', 'x')
    user.user_permissions.add(*Permission.objects.filter(
        content_type__app_label='contract', codename__in=['view_contract', 'change_contract']))
    return user


class ContractObservationAuthorEditTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = _user('author-3080')
        cls.other = _user('other-3080')
        # bulk_create: sense els senyals de Contract.save(), que demanen configuració.
        cls.contract = Contract.objects.bulk_create([Contract()])[0]
        cls.observation = ContractObservation.objects.create(
            contract=cls.contract, observation='Original', user=cls.author)
        cls.factory = APIRequestFactory()

    def _patch(self, user, data):
        request = self.factory.patch(f'/contract-observation/{self.observation.pk}/', data, format='json')
        force_authenticate(request, user=User.objects.get(pk=user.pk))
        view = ContractObservationViewSet.as_view({'patch': 'partial_update'})
        return view(request, pk=self.observation.pk)

    def _list(self, user):
        request = self.factory.get('/contract-observation/', {'contract': self.contract.pk})
        force_authenticate(request, user=User.objects.get(pk=user.pk))
        response = ContractObservationViewSet.as_view({'get': 'list'})(request)
        data = response.data
        return data['results'] if isinstance(data, dict) else data

    def test_author_can_edit(self):
        response = self._patch(self.author, {'observation': 'Nova'})
        self.assertEqual(response.status_code, 200)
        self.observation.refresh_from_db()
        self.assertEqual(self.observation.observation, 'Nova')

    def test_other_user_cannot_edit_text(self):
        response = self._patch(self.other, {'observation': 'Nova'})
        self.assertEqual(response.status_code, 400)
        self.observation.refresh_from_db()
        self.assertEqual(self.observation.observation, 'Original')

    def test_other_user_can_still_mark_important(self):
        response = self._patch(self.other, {'is_important': True})
        self.assertEqual(response.status_code, 200)
        self.observation.refresh_from_db()
        self.assertTrue(self.observation.is_important)

    def test_can_edit_flag(self):
        self.assertTrue(self._list(self.author)[0]['can_edit'])
        self.assertFalse(self._list(self.other)[0]['can_edit'])
