"""Les rutes antigues de l'OV (`contract/contract-ov/...` i
`billing/billing-data-ov/...`) tampoc poden retornar l'IBAN sencer."""

from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from django.test import TestCase

from billing.models import GeneralPayment
from contract.models import Contract, PaymentType
from contract.models import SupplyPoint
from coredata.models import ConfigProject, Person, PersonBank
from service.models import Meter

User = get_user_model()

IBAN = "ES0000000000000000001234"
NEW_IBAN = "ES0000000000000000005678"


class LegacyOVRoutesIbanMaskTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(
            username="ov-legacy-iban-test", password="not-used", is_superuser=True
        )
        for token, value in (
            ("direct_debit_token", "DIRECT_DEBIT"),
            ("contract_termination_completed_token", "3"),
            ("contract_terminated_status", "-1"),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={"value": value})
        cls.payment_type = PaymentType.objects.create(token="DIRECT_DEBIT")
        cls.holder = Person.objects.create(token="TEST-HOLDER", name="Test", surname="Holder")
        bank = PersonBank.objects.create(person=cls.holder, dni="TEST-HOLDER", iban=IBAN)
        cls.payment = GeneralPayment.objects.create(type=cls.payment_type, IBAN=bank)
        supply_point = SupplyPoint.objects.create(
            token="TEST-SP-1", meter=Meter.objects.create(code="TEST-METER")
        )
        cls.contract = Contract.objects.create(
            token="TEST-LEGACY-1",
            holder=cls.holder,
            payment=cls.payment,
            supply_point_default=supply_point,
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _assert_masked(self, response, iban="******1234", full=IBAN):
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        self.assertEqual(response.data["iban"], iban)
        self.assertNotIn(full, response.content.decode())

    def test_contract_ov_get_and_post_mask_the_iban(self):
        url = "/contract/contract-ov/TEST-LEGACY-1/"
        self._assert_masked(self.client.get(url))
        self._assert_masked(self.client.post(url, {"paper_invoice": True}, format="json"))

    def test_contract_ov_billing_post_masks_the_new_iban(self):
        response = self.client.post(
            "/contract/contract-ov/billing/TEST-LEGACY-1/",
            {"nif": "TEST-HOLDER", "iban": NEW_IBAN},
            format="json",
        )
        self._assert_masked(response, iban="******5678", full=NEW_IBAN)

    def test_billing_data_ov_get_and_post_mask_the_iban(self):
        url = "/billing/billing-data-ov/TEST-LEGACY-1/"
        self._assert_masked(self.client.get(url))
        self._assert_masked(self.client.post(url, {"paper_invoice": True}, format="json"))
