import datetime
from io import StringIO
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from contract.models import Bail, BailStatus, Contract, ContractStatus
from contract.utils.contract_service import create_bails
from coredata.models import ConfigProject, Person
from pricing.models import BillingRange, LineItemType, PriceRate
from service.models import Company


class BailDeclaredHolderTest(TestCase):
    """La fiança desa la persona declarada en crear-se; un canvi de titular posterior no la canvia."""

    @classmethod
    def setUpTestData(cls):
        ConfigProject.objects.update_or_create(token='bail_status_unreturned_token', defaults={'value': 'B_UNRETURNED'})
        ConfigProject.objects.update_or_create(
            token='contract_terminated_status', defaults={'value': 'BDH_UNUSED_TERMINATED'}
        )
        cls.unreturned = BailStatus.objects.create(token='B_UNRETURNED', name='No retornat')
        cls.active, _ = ContractStatus.objects.get_or_create(token='ACTIVE', defaults={'name': 'Actiu'})
        cls.company = Company.objects.create(name='Company bail holder')
        cls.old_holder = Person.objects.create(token='11111111H', name='Anna', surname='Primera')
        cls.new_holder = Person.objects.create(token='22222222J', name='Berta', surname='Segona')

    def _contract(self, token):
        return Contract.objects.create(
            company=self.company, token=token, status=self.active, is_active=True, holder=self.old_holder,
        )

    def test_create_bails_stores_holder_at_creation(self):
        contract = self._contract('CON-CREATE')
        price_rate = PriceRate.objects.create(name='Fiança', is_bail=True)
        billing_range = BillingRange.objects.create(price_rate=price_rate)
        price_rate.billing_range_active = billing_range
        price_rate.save()
        LineItemType.objects.create(billing_range=billing_range, price=50)
        contract.registration_price_rates.add(price_rate)

        create_bails(contract, None)

        bail = Bail.objects.get(contract=contract)
        self.assertEqual(bail.holder_token_final, '11111111H')
        self.assertEqual(bail.holder_name_final, 'Anna')
        self.assertEqual(bail.holder_surname_final, 'Primera')

    def test_holder_change_keeps_declared_holder(self):
        contract = self._contract('CON-SURR')
        bail = Bail(token='B-SURR', contract=contract, status=self.unreturned, amount=Decimal('50.00'))
        bail.set_declared_holder(contract.holder)
        bail.save()

        # Subrogació o canvi directe de titular: el contracte canvia de titular
        contract.holder = self.new_holder
        contract.save()
        bail.refresh_from_db()

        self.assertEqual(bail.get_declared_holder(), ('11111111H', 'Primera', 'Anna'))

    def test_declared_holder_without_token_survives_holder_change(self):
        for token in (None, ''):
            contract = self._contract('CON-NOTOKEN-%s' % ('N' if token is None else 'E'))
            person = Person.objects.create(token=token, name='Carla', surname='Tercera')
            contract.holder = person
            contract.save()
            bail = Bail(token='B-NT-%s' % token, contract=contract, status=self.unreturned, amount=Decimal('50.00'))
            bail.set_declared_holder(person)
            bail.save()

            contract.holder = self.new_holder
            contract.save()
            bail.refresh_from_db()

            self.assertEqual(bail.get_declared_holder(), ('', 'Tercera', 'Carla'))

    def test_old_bail_without_declared_holder_uses_current_holder(self):
        contract = self._contract('CON-OLD')
        bail = Bail.objects.create(token='B-OLD', contract=contract, status=self.unreturned, amount=Decimal('50.00'))

        contract.holder = self.new_holder
        contract.save()
        bail.refresh_from_db()

        # Com fins ara: les fiances anteriors al camp segueixen el titular actual
        self.assertEqual(bail.get_declared_holder(), ('22222222J', 'Segona', 'Berta'))

    def test_bail_without_contract_holder_returns_empty(self):
        contract = Contract.objects.create(company=self.company, token='CON-NOHOLDER', status=self.active, is_active=True)
        bail = Bail.objects.create(token='B-NOHOLDER', contract=contract, status=self.unreturned, amount=Decimal('5.00'))

        self.assertEqual(bail.get_declared_holder(), ('', '', ''))

    @patch('statistics.utils.report_incasol_liquidation_service.save_report', return_value=None)
    def test_incasol_liquidation_report_uses_declared_holder(self, _save_report):
        from statistics.utils.report_incasol_liquidation_service import generate_incasol_liquidation_report

        contract = self._contract('CON-REPORT')
        bail = Bail(token='B-REPORT', contract=contract, status=self.unreturned, amount=Decimal('50.00'))
        bail.set_declared_holder(contract.holder)
        bail.save()
        contract.holder = self.new_holder
        contract.save()

        now = datetime.datetime.utcnow()
        fmt = '%Y-%m-%dT%H:%M:%S.%fZ'
        request = SimpleNamespace(data={'date_range': [
            (now - datetime.timedelta(days=1)).strftime(fmt), (now + datetime.timedelta(days=1)).strftime(fmt),
        ]})

        response, _document_id, _ = generate_incasol_liquidation_report(request)

        content = response.content.decode('utf-8')
        self.assertIn('11111111H', content)
        self.assertIn('PRIMERA', content.upper())
        self.assertNotIn('22222222J', content)


    def test_backfill_command_declares_original_contract_holder(self):
        # Família de canvi de nom: el contracte antic porta el sufix i el titular original
        old_contract = Contract.objects.create(
            company=self.company, token='CON-BF/0001', status=self.active, is_active=True,
            holder=self.old_holder, registration_date=datetime.date(2010, 5, 1),
        )
        current_contract = Contract.objects.create(
            company=self.company, token='CON-BF', status=self.active, is_active=True,
            holder=self.new_holder, registration_date=datetime.date(2015, 5, 1),
        )

        call_command('backfill_bails_from_price_table', stdout=StringIO())

        bail = Bail.objects.get(contract=current_contract)
        self.assertFalse(Bail.objects.filter(contract=old_contract).exists())
        self.assertEqual(bail.amount, Decimal('20.00'))
        self.assertEqual(bail.get_declared_holder(), ('11111111H', 'Primera', 'Anna'))
        self.assertEqual(bail.holder_token_final, '11111111H')

    def test_backfill_command_falls_back_to_current_holder(self):
        Contract.objects.create(
            company=self.company, token='CON-BF2/0001', status=self.active, is_active=True,
            holder=None, registration_date=datetime.date(2010, 5, 1),
        )
        current_contract = Contract.objects.create(
            company=self.company, token='CON-BF2', status=self.active, is_active=True,
            holder=self.new_holder, registration_date=datetime.date(2015, 5, 1),
        )

        call_command('backfill_bails_from_price_table', stdout=StringIO())

        bail = Bail.objects.get(contract=current_contract)
        self.assertEqual(bail.holder_token_final, '22222222J')
