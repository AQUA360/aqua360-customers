from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIClient

from pricing.models import AccountingConcept, AccountingPricing, AccountingType
from service.models import Company, Exploitation

FIND_EXISTING_URL = '/pricing/accounting-pricing/find-existing/'


class FindExistingExploitationScopeTests(TestCase):
    """Same invoice config on another exploitation must not count as existing."""

    def setUp(self):
        user = User.objects.create_user(username='accounting', password='x')
        user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label='billing',
                codename='add_billing',
            )
        )
        self.client = APIClient()
        self.client.force_authenticate(user)

        self.company = Company.objects.create(name='Aigües Test', vat='B00000001')
        self.exploitation_gurb = Exploitation.objects.create(token='GURB', name='Gurb')
        self.exploitation_cecilia = Exploitation.objects.create(
            token='CECILIA', name='St Cecilia',
        )
        accounting_type = AccountingType.objects.create(
            token='clients',
            name='Clients',
            add_taxes=True,
            add_subtotals=True,
        )
        self.concept = AccountingConcept.objects.create(
            token='430',
            name='Abonats',
            category='invoice',
            type=accounting_type,
        )
        AccountingPricing.objects.create(
            token='2000',
            name='Abonats Gurb',
            accounting_concept=self.concept,
            company=self.company,
            exploitation=self.exploitation_gurb,
            invoice_category='normal',
            is_default=True,
            is_active=True,
            declared_as='FACTURACIÓ',
        )

    def test_same_invoice_config_on_other_exploitation_is_not_existing(self):
        response = self.client.post(
            FIND_EXISTING_URL,
            {
                'accounting_concept': self.concept.id,
                'category': 'invoice',
                'invoice_category': 'normal',
                'exploitation': self.exploitation_cecilia.id,
                'company': self.company.id,
                'contract_types': [],
                'origins': [],
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['results'], [])

    def test_same_invoice_config_on_same_exploitation_is_existing(self):
        response = self.client.post(
            FIND_EXISTING_URL,
            {
                'accounting_concept': self.concept.id,
                'category': 'invoice',
                'invoice_category': 'normal',
                'exploitation': self.exploitation_gurb.id,
                'company': self.company.id,
                'contract_types': [],
                'origins': [],
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        results = response.data['results']
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['token'], '2000')
        self.assertEqual(results[0]['exploitation']['id'], self.exploitation_gurb.id)
