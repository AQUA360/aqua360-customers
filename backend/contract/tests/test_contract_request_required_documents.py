from django.test import TestCase

from contract.models import (
    ContractDocumentationType, ContractRequest, ContractRequestDocumentation,
    ContractRequestDocumentationType, ContractRequestType,
)
from contract.utils.contract_request_service import contract_request_validate_data

MISSING = "document obligatori"


def missing_documents(contract_request):
    return [e for e in contract_request_validate_data(contract_request) if MISSING in e]


class ContractRequestRequiredDocumentsTest(TestCase):
    """Els documents obligatoris configurats al tipus de sol·licitud els imposa el servidor."""

    def setUp(self):
        self.request_type = ContractRequestType.objects.create(name="Tipus")
        self.other_type = ContractRequestType.objects.create(name="Altre")
        self.mandatory = ContractRequestDocumentationType.objects.create(
            token="dni", name="DNI", is_mandatory=True, contract_request_type=self.request_type)
        self.optional = ContractRequestDocumentationType.objects.create(
            token="extra", name="Extra", is_mandatory=False, contract_request_type=self.request_type)
        self.foreign = ContractRequestDocumentationType.objects.create(
            token="altre", name="Altre doc", is_mandatory=True, contract_request_type=self.other_type)
        self.contract_request = ContractRequest.objects.create(type=self.request_type)

    def test_missing_mandatory_document_is_reported(self):
        errors = missing_documents(self.contract_request)
        self.assertEqual(len(errors), 1)
        self.assertIn("DNI", errors[0])

    def test_delivered_mandatory_document_is_not_reported(self):
        ContractRequestDocumentation.objects.create(contract_request=self.contract_request, type=self.mandatory)
        self.assertEqual(missing_documents(self.contract_request), [])

    def test_inactive_mandatory_document_is_not_required(self):
        self.mandatory.is_active = False
        self.mandatory.save()
        self.assertEqual(missing_documents(self.contract_request), [])

    def test_general_catalogue_document_with_same_token_satisfies_it(self):
        general = ContractDocumentationType.objects.create(token="DNI", name="DNI")
        ContractRequestDocumentation.objects.create(contract_request=self.contract_request, contract_type=general)
        self.assertEqual(missing_documents(self.contract_request), [])

    def test_general_catalogue_document_with_other_token_does_not(self):
        general = ContractDocumentationType.objects.create(token="altre-token", name="Altre")
        ContractRequestDocumentation.objects.create(contract_request=self.contract_request, contract_type=general)
        self.assertEqual(len(missing_documents(self.contract_request)), 1)
