from unittest.mock import patch
from billing.utils.commitment_deposit_resolvers import get_deposit_exploitation, get_deposit_holder
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from billing.models import (
    CommitmentDeposit, CommitmentDepositStatus, Invoice, InvoiceStatus, PaymentCommitment, PaymentCommitmentStatus,
    PaymentStatus,
)
from contract.models import Contract
from coredata.models import ConfigProject, Person


def create_statuses():
    """Estats i configuració que necessiten els senyals de factura i compromís."""
    for config_token, model, token in [
        ('invoice_status_paid_token', InvoiceStatus, 'I_PAID'),
        ('invoice_status_payoff_token', InvoiceStatus, 'I_PAYOFF'),
        ('invoice_status_dropped_token', InvoiceStatus, 'I_DROPPED'),
        ('invoice_status_pending_token', InvoiceStatus, 'I_PENDING'),
        ('invoice_status_commitment_token', InvoiceStatus, 'I_COMMITMENT'),
        ('invoice_status_cancelled_token', InvoiceStatus, 'I_CANCELLED'),
        ('invoice_status_expired_token', InvoiceStatus, 'I_EXPIRED'),
        ('payment_status_commitment_token', PaymentStatus, 'P_COMMITMENT'),
        ('payment_status_paid_token', PaymentStatus, 'P_PAID'),
        ('commitment_deposit_status_partially_paid_token', CommitmentDepositStatus, 'CD_PARTIAL'),
        ('commitment_deposit_status_pending_token', CommitmentDepositStatus, 'CD_PENDING'),
        ('payment_commitment_status_pending_token', PaymentCommitmentStatus, 'PC_PENDING'),
    ]:
        ConfigProject.objects.update_or_create(token=config_token, defaults={'value': token})
        model.objects.create(token=token, name=token)



class CommitmentDepositPersonTests(TestCase):
    """Compromisos sense contracte: la persona i l'explotació es resolen sense petar."""

    @classmethod
    def setUpTestData(cls):
        create_statuses()
        CommitmentDepositStatus.objects.filter(token='CD_PENDING').update(is_default=True)
        PaymentCommitmentStatus.objects.filter(token='PC_PENDING').update(is_default=True)
        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': '0'})

        cls.person = Person.objects.create(token='PERSON', name='Anna', surname='Serra')
        cls.user = User.objects.create_user('tester', password='x')
        cls.user.user_permissions.add(*Permission.objects.filter(codename__in=[
            'add_commitmentdeposit', 'change_commitmentdeposit', 'view_commitmentdeposit']))

    def test_holder_falls_back_to_person_without_contract(self):
        deposit = CommitmentDeposit.objects.create(token='D1', person=self.person)
        self.assertEqual(get_deposit_holder(deposit), self.person)

    def test_holder_prefers_contract_holder(self):
        other = Person.objects.create(token='OTHER', name='Pere')
        contract = Contract.objects.create(token='C1', holder=other)
        deposit = CommitmentDeposit.objects.create(token='D2', person=self.person, contract=contract)
        self.assertEqual(get_deposit_holder(deposit), other)

    def test_exploitation_is_none_without_contract_nor_invoices(self):
        deposit = CommitmentDeposit.objects.create(token='D3', person=self.person)
        self.assertIsNone(get_deposit_exploitation(deposit))

    def test_step4_creates_deposit_without_contract(self):
        invoice = Invoice.objects.create(
            token='INV1', person=self.person, customer_final='Anna Serra', customer_token_final='PERSON')
        client = APIClient()
        client.force_authenticate(self.user)
        response = client.post(reverse('manage-commitment-deposit-request'), {
            'step': '4',
            'holder': {'id': self.person.id, 'token': 'PERSON', 'name': 'Anna Serra'},
            'contract': None,
            'invoices': [{'id': invoice.id, 'customer_final': 'Anna Serra', 'customer_token_final': 'PERSON'}],
            'payments': [{'amount': 10, 'due_date': '2030-01-01'}],
            'days_next_payment': 30,
            'due_date_commitment': '2030-01-01',
        }, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        deposit = CommitmentDeposit.objects.get()
        self.assertIsNone(deposit.contract)
        self.assertEqual(deposit.person, self.person)
        self.assertEqual(list(deposit.invoices.all()), [invoice])
        self.assertEqual(PaymentCommitment.objects.filter(commitment_deposit=deposit, is_guide=True).count(), 1)


class CommitmentDepositPiggyBankTests(TestCase):
    """Saldo del compromís: moneder del contracte o, sense contracte, el de la persona."""

    @classmethod
    def setUpTestData(cls):
        from contract.models import PiggyBank
        from coredata.models import PersonPiggyBank
        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': '0'})
        cls.person_piggy = PersonPiggyBank.objects.create(token='PPB', amount=50)
        cls.person = Person.objects.create(token='PERSON', name='Anna', piggy_bank=cls.person_piggy)
        cls.contract_piggy = PiggyBank.objects.create(token='CPB', amount=30)
        cls.holder = Person.objects.create(token='HOLDER', name='Pere')
        cls.contract = Contract.objects.create(token='C1', holder=cls.holder, piggy_bank=cls.contract_piggy)
        cls.person_deposit = CommitmentDeposit.objects.create(token='DP', person=cls.person, remaining_to_share=20)
        cls.contract_deposit = CommitmentDeposit.objects.create(
            token='DC', contract=cls.contract, person=cls.holder, remaining_to_share=10)

    def test_piggy_bank_resolution(self):
        from billing.utils.commitment_piggy_service import get_deposit_balance, get_deposit_piggy_bank
        self.assertEqual(get_deposit_piggy_bank(self.person_deposit), self.person_piggy)
        self.assertEqual(get_deposit_piggy_bank(self.contract_deposit), self.contract_piggy)
        self.assertEqual(get_deposit_balance(self.person_deposit), 50)
        self.assertEqual(get_deposit_balance(CommitmentDeposit.objects.create(token='DN')), 0)

    def test_debit_person_deposit_balance(self):
        from billing.utils.commitment_piggy_service import debit_deposit_balance
        from coredata.models import PersonPiggyBankMovement
        debit_deposit_balance(self.person_deposit, 20, '2030-01-01')
        self.person_piggy.refresh_from_db()
        self.assertEqual(self.person_piggy.amount, 30)
        movement = PersonPiggyBankMovement.objects.get()
        self.assertFalse(movement.is_positive)
        self.assertEqual(movement.commitment_deposit, self.person_deposit)

    def test_credit_is_rolled_back_if_the_movement_fails(self):
        from unittest import mock
        from billing.utils.commitment_piggy_service import credit_deposit_balance
        with mock.patch('billing.utils.commitment_piggy_service._create_movement', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                credit_deposit_balance(self.person_deposit, 20, '2030-01-01')
        self.person_piggy.refresh_from_db()
        self.assertEqual(self.person_piggy.amount, 50)

    def test_debit_is_rolled_back_if_the_movement_fails(self):
        from unittest import mock
        from billing.utils.commitment_piggy_service import debit_deposit_balance
        with mock.patch('billing.utils.commitment_piggy_service._create_movement', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                debit_deposit_balance(self.person_deposit, 20, '2030-01-01')
        self.person_piggy.refresh_from_db()
        self.assertEqual(self.person_piggy.amount, 50)

    def test_debit_never_goes_below_zero(self):
        from billing.utils.commitment_piggy_service import debit_deposit_balance
        debit_deposit_balance(self.person_deposit, 80, '2030-01-01')
        self.person_piggy.refresh_from_db()
        self.assertEqual(self.person_piggy.amount, 0)

    def test_debit_contract_deposit_uses_contract_piggy_bank(self):
        from billing.utils.commitment_piggy_service import debit_deposit_balance
        from contract.models import PiggyBankMovement
        debit_deposit_balance(self.contract_deposit, 10, '2030-01-01')
        self.contract_piggy.refresh_from_db()
        self.person_piggy.refresh_from_db()
        self.assertEqual(self.contract_piggy.amount, 20)
        self.assertEqual(self.person_piggy.amount, 50)
        self.assertEqual(PiggyBankMovement.objects.get().commitment_deposit, self.contract_deposit)

    def test_save_balance_credits_person_piggy_bank(self):
        from coredata.models import PersonPiggyBankMovement
        user = User.objects.create_user('tester', password='x')
        user.user_permissions.add(*Permission.objects.filter(codename__in=[
            'add_commitmentdeposit', 'change_commitmentdeposit', 'view_commitmentdeposit']))
        client = APIClient()
        client.force_authenticate(user)
        response = client.put(reverse('commitmentdeposit-save-balance', args=[self.person_deposit.id]))
        self.assertEqual(response.status_code, 200, response.content)
        self.person_piggy.refresh_from_db()
        self.person_deposit.refresh_from_db()
        self.assertEqual(self.person_piggy.amount, 70)
        self.assertEqual(self.person_deposit.remaining_to_share, 0)
        self.assertTrue(PersonPiggyBankMovement.objects.get().is_positive)


class CommitmentDepositPersonRoutingAndBanksTests(TestCase):
    """Empresa i comptes d'un compromís sense contracte."""

    @classmethod
    def setUpTestData(cls):
        create_statuses()
        from coredata.models import PersonBank
        from service.models import Company, CompanyBank, Exploitation
        cls.company = Company.objects.create(name='COMP')
        cls.exploitation = Exploitation.objects.create(token='7', company=cls.company)
        cls.company_bank = CompanyBank.objects.create(company=cls.company, iban='ES0000000000000000000001', is_active=True)
        cls.person = Person.objects.create(token='PERSON', name='Anna')
        cls.person_bank = PersonBank.objects.create(person=cls.person, iban='ES0000000000000000000002')
        cls.invoice = Invoice.objects.create(token='INV1', person=cls.person, exploitation=cls.exploitation)
        cls.deposit = CommitmentDeposit.objects.create(token='D1', person=cls.person)
        cls.deposit.invoices.add(cls.invoice)

    def test_exploitation_from_invoices_without_contract(self):
        self.assertEqual(get_deposit_exploitation(self.deposit), self.exploitation)

    def test_remittance_company_from_deposit_invoices(self):
        from billing.models import Payment
        from billing.utils.remittance_routing import build_payments_values, get_payment_company_id
        payment = Payment.objects.create(token='P1', commitment_deposit=self.deposit, amount=10)
        rows = list(build_payments_values(Payment.objects.filter(id=payment.id)))
        self.assertEqual(len(rows), 1)
        self.assertEqual(get_payment_company_id(rows[0]), self.company.id)

    def test_person_and_company_banks_without_contract(self):
        from billing.utils.commitment_payment_method_service import get_deposit_company_banks, get_deposit_person_banks
        self.assertEqual(list(get_deposit_person_banks(self.deposit)), [self.person_bank])
        self.assertEqual(list(get_deposit_company_banks(self.deposit)), [self.company_bank])

    def test_no_person_banks_and_single_company_fallback_without_person_nor_invoices(self):
        from billing.utils.commitment_payment_method_service import get_deposit_company_banks, get_deposit_person_banks
        empty = CommitmentDeposit.objects.create(token='D2')
        self.assertEqual(list(get_deposit_person_banks(empty)), [])
        # Només hi ha una empresa: és l'última via per deduir-la
        self.assertEqual(list(get_deposit_company_banks(empty)), [self.company_bank])


class CommitmentDepositCompanyResolutionTests(TestCase):
    """Cadena d'empresa d'un compromís per persona: contracte → explotació/adreça → empresa principal."""

    @classmethod
    def setUpTestData(cls):
        create_statuses()
        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': '0'})
        from coredata.models import City
        from service.models import Company, Connection, Exploitation, SupplyPoint
        cls.person = Person.objects.create(token='PERSON2', name='Berta')
        cls.company_a = Company.objects.create(name='A', vat='A11111111')
        cls.company_b = Company.objects.create(name='B', vat='B22222222')
        cls.city = City.objects.create(token='CITY1', name='Girona')
        cls.exploitation_a = Exploitation.objects.create(token='A1', company=cls.company_a)
        cls.exploitation_b = Exploitation.objects.create(token='B1', company=cls.company_b)
        cls.exploitation_b.cities.add(cls.city)
        cls.connection_a = Connection.objects.create(exploitation=cls.exploitation_a)
        cls.supply_point_a = SupplyPoint.objects.create(connection=cls.connection_a)
        cls.contract = Contract.objects.create(token='CT-A', holder=cls.person, supply_point_default=cls.supply_point_a)

    def _deposit(self, token, **invoice_kwargs):
        deposit = CommitmentDeposit.objects.create(token=token, person=self.person)
        if invoice_kwargs is not None:
            invoice = Invoice.objects.create(token='INV-' + token, person=self.person, **invoice_kwargs)
            deposit.invoices.add(invoice)
        return deposit

    def test_invoice_contract_wins_over_invoice_exploitation(self):
        from billing.utils.commitment_deposit_resolvers import get_deposit_company
        deposit = self._deposit('C1', contract=self.contract, exploitation=self.exploitation_b)
        self.assertEqual(get_deposit_exploitation(deposit), self.exploitation_a)
        self.assertEqual(get_deposit_company(deposit), self.company_a)

    def test_invoice_exploitation_without_contract(self):
        from billing.utils.commitment_deposit_resolvers import get_deposit_company
        deposit = self._deposit('C2', exploitation=self.exploitation_b)
        self.assertEqual(get_deposit_company(deposit), self.company_b)

    def test_address_city_gives_exploitation_company(self):
        from billing.utils.commitment_deposit_resolvers import get_deposit_company
        from coredata.models import Address
        from service.models import Connection, SupplyPoint
        address = Address.objects.create(city=self.city)
        supply_point = SupplyPoint.objects.create(address=address, connection=Connection.objects.create())
        contract = Contract.objects.create(token='CT-CITY', supply_point_default=supply_point)
        deposit = self._deposit('C3', contract=contract)
        self.assertEqual(get_deposit_company(deposit), self.company_b)

    def test_main_company_when_nothing_else(self):
        from billing.utils.commitment_deposit_resolvers import get_deposit_company
        ConfigProject.objects.update_or_create(token='main_company_token', defaults={'value': 'b-22222222'})
        deposit = CommitmentDeposit.objects.create(token='C4', person=Person.objects.create(token='LONELY'))
        self.assertEqual(get_deposit_company(deposit), self.company_b)

    def test_person_contract_is_last_resort_before_main_company(self):
        from billing.utils.commitment_deposit_resolvers import get_deposit_company
        deposit = CommitmentDeposit.objects.create(token='C5', person=self.person)
        self.assertEqual(get_deposit_company(deposit), self.company_a)

    def test_none_without_any_data_and_several_companies(self):
        from billing.utils.commitment_deposit_resolvers import get_deposit_company
        deposit = CommitmentDeposit.objects.create(token='C6', person=Person.objects.create(token='LONELY2'))
        self.assertIsNone(get_deposit_company(deposit))

    def test_remittance_routing_uses_fallback_chain(self):
        from billing.models import Payment
        from billing.utils.remittance_routing import build_payments_values, get_payment_company_id
        deposit = self._deposit('C7', contract=self.contract)
        payment = Payment.objects.create(token='PC7', commitment_deposit=deposit, amount=10)
        rows = list(build_payments_values(Payment.objects.filter(id=payment.id)))
        self.assertEqual(get_payment_company_id(rows[0]), self.company_a.id)


class ManageCommitmentDepositByPersonTests(TestCase):
    """Assistent de compromisos «per persona»: una persona amb diversos contractes i factures soltes."""

    @classmethod
    def setUpTestData(cls):
        create_statuses()
        CommitmentDepositStatus.objects.filter(token='CD_PENDING').update(is_default=True)
        PaymentCommitmentStatus.objects.filter(token='PC_PENDING').update(is_default=True)
        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': '0'})
        cls.user = User.objects.create_user('wizard', password='x')
        cls.user.user_permissions.add(*Permission.objects.filter(codename__in=[
            'add_commitmentdeposit', 'change_commitmentdeposit', 'view_commitmentdeposit']))
        cls.person = Person.objects.create(token='P-WIZ', name='Carla', surname='Puig')
        cls.other = Person.objects.create(token='P-OTHER', name='Altre')
        cls.contract_1 = Contract.objects.create(token='W1', holder=cls.person)
        cls.contract_2 = Contract.objects.create(token='W2', holder=cls.person)
        cls.invoice_c1 = Invoice.objects.create(token='WI1', person=cls.person, contract=cls.contract_1)
        cls.invoice_c2 = Invoice.objects.create(token='WI2', contract=cls.contract_2)  # només via titular del contracte
        cls.invoice_free = Invoice.objects.create(token='WI3', person=cls.person)
        cls.invoice_snapshot = Invoice.objects.create(token='WI4', customer_token_final='P-WIZ')
        cls.invoice_other = Invoice.objects.create(token='WI5', person=cls.other)
        cls.open_deposit = CommitmentDeposit.objects.create(
            token='WD1', person=cls.person, status=CommitmentDepositStatus.objects.get(token='CD_PENDING'))
        cls.foreign_deposit = CommitmentDeposit.objects.create(
            token='WD2', person=cls.other, status=CommitmentDepositStatus.objects.get(token='CD_PENDING'))

    def _post(self, data):
        # El serialitzador complet de factura exigeix tota la configuració de tipus i estats de
        # factura; aquí només interessa quines factures es llisten.
        class FakeInvoiceSerializer:
            def __init__(self, queryset, many=True):
                self.data = [{'id': invoice.id} for invoice in queryset]

        client = APIClient()
        client.force_authenticate(self.user)
        with patch('billing.views.manage_commitment_deposit_request_view.InvoiceFullSerializer', FakeInvoiceSerializer):
            return client.post(reverse('manage-commitment-deposit-request'), data, format='json')

    def test_step1_lists_person_invoices_across_contracts_and_without_contract(self):
        response = self._post({'step': '1', 'selected_person': {'id': self.person.id}})
        self.assertEqual(response.status_code, 200, response.content)
        ids = {invoice['id'] for invoice in response.data['invoices']}
        self.assertEqual(ids, {self.invoice_c1.id, self.invoice_c2.id, self.invoice_free.id, self.invoice_snapshot.id})
        self.assertIsNone(response.data['contract'])
        self.assertEqual(response.data['holder']['id'], self.person.id)
        self.assertEqual([d['id'] for d in response.data['deposits']], [self.open_deposit.id])

    def test_step1_person_by_token(self):
        response = self._post({'step': '1', 'selected_person': {'token': 'P-WIZ'}})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data['holder']['id'], self.person.id)

    def test_step1_unknown_person(self):
        response = self._post({'step': '1', 'selected_person': {'id': 999999}})
        self.assertEqual(response.status_code, 400)

    def test_step4_one_deposit_for_invoices_of_several_contracts(self):
        invoices = [self.invoice_c1, self.invoice_c2, self.invoice_free]
        response = self._post({
            'step': '4',
            'holder': {'id': self.person.id, 'token': 'P-WIZ', 'name': 'Carla Puig'},
            'contract': None,
            'invoices': [{'id': i.id} for i in invoices],
            'payments': [{'amount': 30, 'due_date': '2030-01-01'}],
            'days_next_payment': 30,
            'due_date_commitment': '2030-01-01',
        })
        self.assertEqual(response.status_code, 200, response.content)
        deposit = CommitmentDeposit.objects.exclude(id__in=[self.open_deposit.id, self.foreign_deposit.id]).get()
        self.assertIsNone(deposit.contract)
        self.assertEqual(deposit.person, self.person)
        self.assertEqual(set(deposit.invoices.values_list('id', flat=True)), {i.id for i in invoices})


class DigitalCommunicationFilterTests(TestCase):
    """Filtre SEPA «només comunicació digital» amb compromisos sense contracte."""

    @classmethod
    def setUpTestData(cls):
        create_statuses()
        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': '0'})
        cls.person = Person.objects.create(token='P-DIG')

    def _payment(self, token, person=None, invoice_contract=None, digital_person_contract=None):
        from billing.models import Payment
        deposit = CommitmentDeposit.objects.create(token='D-' + token, person=person)
        if invoice_contract:
            deposit.invoices.add(Invoice.objects.create(token='I-' + token, contract=invoice_contract))
        else:
            deposit.invoices.add(Invoice.objects.create(token='I-' + token))
        return Payment.objects.create(token='P-' + token, commitment_deposit=deposit, amount=5)

    def _matches(self, payment):
        from billing.models import Payment
        from billing.views.sepa_payment_document_generate_view import digital_communication_filter
        return Payment.objects.filter(digital_communication_filter(), id=payment.id).exists()

    def test_invoice_contract_digital(self):
        contract = Contract.objects.create(token='DG1', communication_type='DIGITAL')
        self.assertTrue(self._matches(self._payment('1', invoice_contract=contract)))

    def test_invoice_contract_paper(self):
        contract = Contract.objects.create(token='DG2', communication_type='PAPER')
        self.assertFalse(self._matches(self._payment('2', invoice_contract=contract)))

    def test_person_contract_used_when_invoices_have_no_contract(self):
        Contract.objects.create(token='DG3', holder=self.person, communication_type='BOTH')
        self.assertTrue(self._matches(self._payment('3', person=self.person)))

    def test_person_contract_ignored_when_invoice_contract_is_paper(self):
        Contract.objects.create(token='DG4', holder=self.person, communication_type='DIGITAL')
        paper = Contract.objects.create(token='DG5', communication_type='PAPER')
        self.assertFalse(self._matches(self._payment('4', person=self.person, invoice_contract=paper)))

    def test_no_contract_at_all_is_not_digital(self):
        self.assertFalse(self._matches(self._payment('5', person=Person.objects.create(token='P-NONE'))))


class CommitmentDepositSerializerPersonTests(TestCase):
    """Sense contracte, el titular que veu la pantalla és la persona del compromís."""

    @classmethod
    def setUpTestData(cls):
        create_statuses()
        ConfigProject.objects.update_or_create(token='contract_active_token', defaults={'value': 'ACTIVE'})
        cls.person = Person.objects.create(token='P-SER', name='Dolors', surname='Mas')
        cls.deposit = CommitmentDeposit.objects.create(token='SD1', person=cls.person)

    def test_detail_contract_holder_is_person_without_contract(self):
        from billing.serializers.commitment_deposit_serializer import CommitmentDepositSerializer
        data = CommitmentDepositSerializer().get_contract(self.deposit)
        self.assertIsNone(data['id'])
        self.assertEqual(data['holder']['id'], self.person.id)

    def test_list_contract_holder_ids_from_person(self):
        from billing.serializers.commitment_deposit_serializer import CommitmentDepositListSerializer
        data = CommitmentDepositListSerializer().get_contract(self.deposit)
        self.assertEqual(data['holder_id'], self.person.id)
        self.assertEqual(data['holder_token'], 'P-SER')


class InvoicePersonAnyFilterTests(TestCase):
    """`person_any`: mateix criteri que l'assistent per persona, per poder afegir factures al compromís."""

    @classmethod
    def setUpTestData(cls):
        create_statuses()
        ConfigProject.objects.update_or_create(token='contract_terminated_status', defaults={'value': '0'})
        cls.person = Person.objects.create(token='P-ANY')
        other = Person.objects.create(token='P-OTH')
        contract = Contract.objects.create(token='ANY1', holder=cls.person)
        cls.own = Invoice.objects.create(token='A1', person=cls.person)
        cls.by_contract = Invoice.objects.create(token='A2', contract=contract)
        cls.by_token = Invoice.objects.create(token='A3', customer_token_final='P-ANY')
        cls.foreign = Invoice.objects.create(token='A4', person=other, customer_token_final='P-ANY')

    def test_filter_returns_own_contract_holder_and_token_invoices(self):
        from billing.filter.invoice_filter import InvoiceFilter
        qs = InvoiceFilter({'person_any': str(self.person.id)}, queryset=Invoice.objects.all()).qs
        self.assertEqual(set(qs.values_list('id', flat=True)), {self.own.id, self.by_contract.id, self.by_token.id})
