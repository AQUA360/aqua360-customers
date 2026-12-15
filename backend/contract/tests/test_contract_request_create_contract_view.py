from unittest import mock

from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from contract.models import Contract, ContractRequest
from contract.views.contract_request_view import ContractRequestCreateContractView
from coredata.models import ConfigProject


class ContractRequestCreateContractViewTest(TestCase):
    """La vista ha de respondre amb la sol·licitud serialitzada, no amb el contracte."""

    def setUp(self):
        # El serialitzador llegeix aquests tokens de configuració; la base de proves és buida.
        for token in ("order_status_completed_token", "order_status_cancelled_token", "invoice_type_invoice_token"):
            ConfigProject.objects.create(token=token, name=token, value=token)

    def test_response_is_the_contract_request(self):
        contract_request = ContractRequest.objects.create(token="REQ-CC")
        fake_contract = Contract(id=999)
        view = ContractRequestCreateContractView.as_view()
        request = APIRequestFactory().put(f"/contract/contract-request/contract-create/{contract_request.id}")
        force_authenticate(request, user=mock.Mock(is_authenticated=True))
        with mock.patch.object(ContractRequestCreateContractView, "permission_classes", []), \
             mock.patch("contract.utils.contract_request_service.contract_request_validate_data", return_value=[]), \
             mock.patch("contract.views.contract_request_view.contract_create", return_value=fake_contract):
            response = view(request, id=contract_request.id)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["id"], contract_request.id)
