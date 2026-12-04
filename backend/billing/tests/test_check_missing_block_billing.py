import datetime

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from billing.models import Biller, Billing, Reading
from billing.views.billing_view import BillingViewSet
from contract.models import Contract, ContractStatus, ContractTerminationStatus
from coredata.models import ConfigProject, Person
from service.models import Company, Property, Route, RoutePosition, SupplyPoint


class CheckMissingFixture(TestCase):
    """Dades i helper comuns als tests de «Possibles contractes no facturats»."""

    @classmethod
    def setUpTestData(cls):
        for token, value in (
            ('contract_active_token', 'ACTIVE'),
            ('contract_terminated_status', 'TERMINATED'),
            ('contract_termination_completed_token', 'COMPLETED'),
            ('invoice_status_pending_token', 'PENDING'),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={'value': value})
        active, _ = ContractStatus.objects.get_or_create(token='ACTIVE', defaults={'name': 'Actiu'})
        ContractStatus.objects.get_or_create(token='TERMINATED', defaults={'name': 'Baixa'})
        ContractTerminationStatus.objects.get_or_create(token='COMPLETED', defaults={'name': 'Finalitzada'})

        company = Company.objects.create(name='Company check missing')
        holder = Person.objects.create(name='Holder', surname='Check', token='holder-check-missing')
        cls.biller = Biller.objects.create(token='biller-check-missing', name='Biller', period_type='mensual')
        route = Route.objects.create(token='route-check-missing', biller=cls.biller)
        position = RoutePosition.objects.create(route=route, position=1)
        prop = Property.objects.create(token='property-check-missing')

        cls.contracts = {}
        for key, block_billing in (('billable', False), ('blocked', True)):
            sp = SupplyPoint.objects.create(token=f'sp-check-missing-{key}', property=prop, route_position=position)
            contract = Contract.objects.create(
                company=company,
                token=f'CON-CHECK-MISSING-{key}',
                status=active,
                is_active=True,
                holder=holder,
                supply_point_default=sp,
                block_billing=block_billing,
            )
            contract.supply_points.add(sp)
            cls.contracts[key] = contract

        today = timezone.now().date()
        cls.billing = Billing.objects.create(
            token=f'FACT-CHECK-{today.month}{today.year}', biller=cls.biller
        )
        cls.user = get_user_model().objects.create_superuser(
            username='check-missing', password='x', email=''
        )

    def _check_missing(self, params=None):
        request = APIRequestFactory().get(f'/billing/billing/{self.billing.id}/check-missing/', params or {})
        force_authenticate(request, user=self.user)
        view = BillingViewSet.as_view({'get': 'check_missing'})
        response = view(request, pk=self.billing.id)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data



class TestCheckMissingBlockBilling(CheckMissingFixture):
    """Els contractes no facturables no han de sortir a «Possibles contractes no facturats»."""

    def test_block_billing_contracts_are_counted_apart(self):
        data = self._check_missing()

        listed_ids = {c['contract_id'] for c in data['missing_contracts_with_reason']}
        self.assertEqual(listed_ids, {self.contracts['billable'].id})
        self.assertEqual(data['missing_contracts'], 1)
        self.assertEqual(data['missing_by_route'], 1)
        self.assertEqual(data['block_billing'], 1)

    def test_block_billing_contracts_not_in_filtered_list(self):
        data = self._check_missing({'type': 'missing_by_route'})

        listed_ids = {c['contract_id'] for c in data['results']}
        self.assertNotIn(self.contracts['blocked'].id, listed_ids)
        self.assertIn(self.contracts['billable'].id, listed_ids)

    def test_explicit_period_is_used(self):
        self.billing.period_start = datetime.date(2025, 10, 1)
        self.billing.period_end = datetime.date(2025, 12, 31)
        self.billing.save()

        data = self._check_missing()

        self.assertEqual(str(data['start_date']), '2025-10-01')
        self.assertEqual(str(data['end_date']), '2025-12-31')

    def test_without_period_keeps_legacy_behaviour(self):
        self.billing.period_start = None
        self.billing.period_end = None
        self.billing.save()

        data = self._check_missing()

        self.assertTrue(data['start_date'])
        self.assertLessEqual(str(data['end_date']), str(timezone.localdate()))

    def test_reading_after_period_is_not_a_reason(self):
        self.billing.period_start = datetime.date(2025, 10, 1)
        self.billing.period_end = datetime.date(2025, 12, 31)
        self.billing.save()
        contract = self.contracts['billable']
        Reading.objects.create(
            contract=contract,
            reading_date=datetime.date(2026, 1, 15),
            is_initial=False,
            is_control=False,
        )
        # Les lectures anteriors a `created_at` del contracte no compten, així que
        # es força la data de creació perquè la lectura de gener sigui elegible.
        Contract.objects.filter(id=contract.id).update(
            created_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc)
        )

        data = self._check_missing()

        entry = next(
            c for c in data['missing_contracts_with_reason']
            if c['contract_id'] == contract.id
        )
        # La lectura de gener és del període següent: no compta, així que el motiu és «sense lectura».
        self.assertIn('no_reading', entry['missing_reasons'])
        self.assertNotIn('no_batch', entry['missing_reasons'])


class TestCheckMissingTolerance(CheckMissingFixture):
    """Una factura de la mateixa facturació amb la lectura just fora del període compta."""

    def setUp(self):
        ConfigProject.objects.update_or_create(
            token='invoice_status_cancelled_token', defaults={'value': 'CANCELLED'}
        )
        self.billing.period_start = datetime.date(2025, 10, 1)
        self.billing.period_end = datetime.date(2025, 12, 31)
        self.billing.save()
        self.contract = self.contracts['billable']
        Contract.objects.filter(id=self.contract.id).update(
            created_at=datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc)
        )

    def _invoice_with_reading(self, reading_date, linked, reading_billing=None, invoice_billing=None):
        from billing.models import Invoice

        reading = Reading.objects.create(
            contract=self.contract,
            reading_date=reading_date,
            is_initial=False,
            is_control=False,
            billing=reading_billing if reading_billing is not None else (self.billing if linked else None),
        )
        invoice = Invoice.objects.create(
            contract=self.contract, token=f'INV-TOL-{reading_date}-{linked}', billing=invoice_billing
        )
        invoice.readings.add(reading)
        return invoice

    def _listed_ids(self):
        data = self._check_missing()
        return {c['contract_id'] for c in data['missing_contracts_with_reason']}

    def test_linked_reading_inside_tolerance_is_invoiced(self):
        self._invoice_with_reading(datetime.date(2026, 1, 1), linked=True)

        self.assertNotIn(self.contract.id, self._listed_ids())

    def test_linked_reading_outside_tolerance_is_still_missing(self):
        # El període dura 92 dies: el marge del 33% són 30 dies.
        self._invoice_with_reading(datetime.date(2026, 2, 15), linked=True)

        self.assertIn(self.contract.id, self._listed_ids())

    def test_reading_inside_tolerance_without_link_is_still_missing(self):
        self._invoice_with_reading(datetime.date(2026, 1, 1), linked=False)

        self.assertIn(self.contract.id, self._listed_ids())

    def test_reading_of_another_billing_inside_tolerance_is_still_missing(self):
        other = Billing.objects.create(token='FACT-ALTRA-TOL', biller=self.biller)
        self._invoice_with_reading(
            datetime.date(2026, 1, 1), linked=True, reading_billing=other, invoice_billing=self.billing
        )

        self.assertIn(self.contract.id, self._listed_ids())

    def test_invoice_of_billing_with_unassigned_reading_inside_tolerance_is_invoiced(self):
        self._invoice_with_reading(datetime.date(2026, 1, 1), linked=False, invoice_billing=self.billing)

        self.assertNotIn(self.contract.id, self._listed_ids())
