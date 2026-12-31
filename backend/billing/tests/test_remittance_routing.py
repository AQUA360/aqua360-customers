from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from billing.models import CommitmentDeposit, Payment
from billing.utils.remittance_routing import resolve_payment_banks
from contract.models import Contract
from coredata.models import Bank, Person
from billing.models import Invoice
from service.models import (
    Company, CompanyBank, CompanyBankRouting, Connection, Exploitation, SupplyPoint,
)

SPANISH_IBAN = 'ES9121000418450200051332'
FOREIGN_IBAN = 'DE89370400440532013000'


class TestRemittanceRoutingByOperation(TestCase):
    """Les remeses de cobrament i les transferències de retorn tenen mapes
    d'encaminament independents (`CompanyBankRouting.operation`).

    Cas de referència: es cobra als clients nacionals pel compte X i als
    estrangers pel Y, però els retorns es paguen a l'inrevés.
    """

    def setUp(self):
        self.company = Company.objects.create(name='Empresa')
        self.bank_x = CompanyBank.objects.create(
            company=self.company, iban='ES0000000000000000000001', is_active=True, is_default=True)
        self.bank_y = CompanyBank.objects.create(
            company=self.company, iban='ES0000000000000000000002', is_active=True)

        self.national = Payment.objects.create(payment_bank=SPANISH_IBAN)
        self.foreign = Payment.objects.create(payment_bank=FOREIGN_IBAN)
        self.payments = Payment.objects.filter(id__in=[self.national.id, self.foreign.id])

    def add_routing(self, operation, match_type, company_bank, bank=None):
        CompanyBankRouting.objects.create(
            company=self.company, company_bank=company_bank, bank=bank,
            match_type=match_type, operation=operation)

    def resolve(self, is_return):
        # Rebuts sense factura: s'atribueixen a l'única empresa seleccionada.
        assignments, _ = resolve_payment_banks(
            self.payments, companies=[self.company.id], is_return=is_return)
        return assignments[str(self.national.id)], assignments[str(self.foreign.id)]

    def configure_crossed_routing(self):
        collection = CompanyBankRouting.OPERATION_COLLECTION
        transfer = CompanyBankRouting.OPERATION_TRANSFER
        self.add_routing(collection, CompanyBankRouting.MATCH_DEFAULT, self.bank_x)
        self.add_routing(collection, CompanyBankRouting.MATCH_FOREIGN, self.bank_y)
        self.add_routing(transfer, CompanyBankRouting.MATCH_DEFAULT, self.bank_y)
        self.add_routing(transfer, CompanyBankRouting.MATCH_FOREIGN, self.bank_x)

    def test_cobrament_fa_servir_el_mapa_de_cobraments(self):
        self.configure_crossed_routing()
        self.assertEqual(self.resolve(is_return=False), (self.bank_x.id, self.bank_y.id))

    def test_retorn_fa_servir_el_mapa_de_transferencies(self):
        self.configure_crossed_routing()
        self.assertEqual(self.resolve(is_return=True), (self.bank_y.id, self.bank_x.id))

    def test_entitat_del_pagador_es_independent_per_operacio(self):
        entity = Bank.objects.create(token='2100')
        self.add_routing(CompanyBankRouting.OPERATION_COLLECTION,
                         CompanyBankRouting.MATCH_PAYER_BANK, self.bank_y, bank=entity)

        self.assertEqual(self.resolve(is_return=False)[0], self.bank_y.id)
        # Als retorns l'entitat no té fila: va al compte per defecte.
        self.assertEqual(self.resolve(is_return=True)[0], self.bank_x.id)

    def test_retorn_sense_mapa_propi_no_hereta_el_de_cobraments(self):
        self.add_routing(CompanyBankRouting.OPERATION_COLLECTION,
                         CompanyBankRouting.MATCH_FOREIGN, self.bank_y)

        self.assertEqual(self.resolve(is_return=True), (self.bank_x.id, self.bank_x.id))

    def test_mateixa_fila_especial_a_les_dues_operacions(self):
        self.add_routing(CompanyBankRouting.OPERATION_COLLECTION,
                         CompanyBankRouting.MATCH_DEFAULT, self.bank_x)
        # Abans de separar les operacions això xocava amb la restricció única.
        self.add_routing(CompanyBankRouting.OPERATION_TRANSFER,
                         CompanyBankRouting.MATCH_DEFAULT, self.bank_y)

        self.assertEqual(CompanyBankRouting.objects.filter(company=self.company).count(), 2)


class TestRemittanceRoutingByExploitation(TestCase):
    """El mapa propi d'una explotació es mira abans que el general; el que no
    resol segueix el general."""

    def setUp(self):
        self.company = Company.objects.create(name='Empresa')
        self.bank_x = CompanyBank.objects.create(company=self.company, is_active=True, is_default=True)
        self.bank_y = CompanyBank.objects.create(company=self.company, is_active=True)
        self.bank_z = CompanyBank.objects.create(company=self.company, is_active=True)
        self.own = Exploitation.objects.create(name='Amb mapa propi', company=self.company)
        self.other = Exploitation.objects.create(name='Sense mapa propi', company=self.company)
        self.entity = Bank.objects.create(token='2100')
        self.add_routing(CompanyBankRouting.MATCH_PAYER_BANK, self.bank_z, bank=self.entity)

        # `bulk_create`: només calen l'empresa i l'explotació de la factura, sense
        # els senyals que demanen la configuració d'estats.
        invoices = Invoice.objects.bulk_create(
            [Invoice(company=self.company, exploitation=e) for e in (self.own, self.other)])
        self.payments = {
            invoice.exploitation: Payment.objects.create(payment_bank=SPANISH_IBAN, invoice=invoice)
            for invoice in invoices
        }

    def add_routing(self, match_type, company_bank, **kwargs):
        CompanyBankRouting.objects.create(
            company=self.company, company_bank=company_bank, match_type=match_type, **kwargs)

    def resolve(self, is_return=False):
        payments = Payment.objects.filter(id__in=[payment.id for payment in self.payments.values()])
        assignments, _ = resolve_payment_banks(payments, is_return=is_return)
        return tuple(assignments[str(self.payments[e].id)] for e in (self.own, self.other))

    def test_sense_mapa_propi_segueix_el_general(self):
        self.assertEqual(self.resolve(), (self.bank_z.id, self.bank_z.id))

    def test_el_per_defecte_propi_mana_sobre_les_entitats_del_general(self):
        self.add_routing(CompanyBankRouting.MATCH_DEFAULT, self.bank_y, exploitation=self.own)
        self.assertEqual(self.resolve(), (self.bank_y.id, self.bank_z.id))

    def test_l_entitat_propia_mana_sobre_el_per_defecte_propi(self):
        self.add_routing(CompanyBankRouting.MATCH_DEFAULT, self.bank_y, exploitation=self.own)
        self.add_routing(CompanyBankRouting.MATCH_PAYER_BANK, self.bank_x,
                         bank=self.entity, exploitation=self.own)
        self.assertEqual(self.resolve(), (self.bank_x.id, self.bank_z.id))

    def test_compromis_per_persona_amb_l_explotacio_al_contracte_de_la_factura(self):
        # Sense contracte al compromís ni explotació a la factura: només la dona
        # el contracte facturat.
        supply_point = SupplyPoint.objects.create(connection=Connection.objects.create(exploitation=self.own))
        # `bulk_create` també aquí: el senyal del contracte demana configuració d'estats.
        contract = Contract.objects.bulk_create(
            [Contract(token='CT-OWN', supply_point_default=supply_point)])[0]
        deposit = CommitmentDeposit.objects.create(token='CD', person=Person.objects.create(token='P'))
        invoice = Invoice.objects.bulk_create([Invoice(company=self.company, contract=contract)])[0]
        invoice.payment_commitments.add(deposit)
        self.add_routing(CompanyBankRouting.MATCH_DEFAULT, self.bank_y, exploitation=self.own)
        payment = Payment.objects.create(payment_bank=SPANISH_IBAN, commitment_deposit=deposit)

        assignments, _ = resolve_payment_banks(Payment.objects.filter(id=payment.id))

        self.assertEqual(assignments[str(payment.id)], self.bank_y.id)

    def test_els_retorns_no_hereten_el_mapa_de_cobraments(self):
        self.add_routing(CompanyBankRouting.MATCH_DEFAULT, self.bank_y, exploitation=self.own)
        self.assertEqual(self.resolve(is_return=True), (self.bank_x.id, self.bank_x.id))


class TestCompanyBankRoutingApiOperation(TestCase):
    """L'API de configuració desa i torna cada operació per separat, i les
    peticions sense `operation` continuen actuant sobre els cobraments."""

    def setUp(self):
        user = get_user_model().objects.create_superuser(
            username='test_routing', password='test_routing', email='test@example.com')
        self.client = APIClient()
        self.client.force_authenticate(user)

        self.company = Company.objects.create(name='Empresa')
        self.bank_x = CompanyBank.objects.create(company=self.company, is_active=True, is_default=True)
        self.bank_y = CompanyBank.objects.create(company=self.company, is_active=True)
        self.entity = Bank.objects.create(token='2100')

    def post(self, action, data):
        return self.client.post(reverse(f'companybankrouting-{action}'), data, format='json')

    def test_set_special_i_bulk_per_operacio(self):
        response = self.post('set-special', {
            'company': self.company.id, 'match_type': 'foreign', 'company_bank': self.bank_y.id,
        })
        self.assertIn(response.status_code, (200, 201))
        response = self.post('set-special', {
            'company': self.company.id, 'match_type': 'foreign', 'company_bank': self.bank_x.id,
            'operation': 'transfer',
        })
        self.assertIn(response.status_code, (200, 201))
        response = self.post('bulk', {
            'company': self.company.id, 'company_bank': self.bank_y.id, 'banks': [self.entity.id],
            'operation': 'transfer',
        })
        self.assertEqual(response.status_code, 200)

        response = self.client.get(reverse('companybankrouting-matrix'), {'company': self.company.id, 'only_used': 'false'})
        self.assertEqual(response.status_code, 200)
        data = response.json()

        self.assertEqual(data['special']['foreign']['company_bank'], self.bank_y.id)
        self.assertEqual(data['transfer']['special']['foreign']['company_bank'], self.bank_x.id)

        row = next(row for row in data['banks'] if row['bank'] == self.entity.id)
        self.assertIsNone(row['company_bank'])
        self.assertEqual(row['transfer']['company_bank'], self.bank_y.id)

    def test_operacio_desconeguda(self):
        response = self.post('set-special', {
            'company': self.company.id, 'match_type': 'foreign', 'company_bank': self.bank_y.id,
            'operation': 'other',
        })
        self.assertEqual(response.status_code, 400)

    def test_mapa_propi_d_una_explotacio(self):
        exploitation = Exploitation.objects.create(name='A', company=self.company)
        for target, bank in ((None, self.bank_x), (exploitation.id, self.bank_y)):
            response = self.post('set-special', {
                'company': self.company.id, 'exploitation': target,
                'match_type': 'default', 'company_bank': bank.id,
            })
            self.assertEqual(response.status_code, 201)
            response = self.post('bulk', {
                'company': self.company.id, 'exploitation': target,
                'company_bank': bank.id, 'banks': [self.entity.id],
            })
            self.assertEqual(response.status_code, 200)

        def matrix(**params):
            return self.client.get(reverse('companybankrouting-matrix'), {
                'company': self.company.id, 'only_used': 'false', **params}).json()

        general = matrix()
        own = matrix(exploitation=exploitation.id)
        self.assertEqual(general['special']['default']['company_bank'], self.bank_x.id)
        self.assertEqual(own['special']['default']['company_bank'], self.bank_y.id)
        self.assertEqual(own['banks'][0]['inherited']['collection'], self.bank_x.id)
        self.assertEqual(own['exploitations'], [{'id': exploitation.id, 'name': 'A'}])

        self.post('bulk', {
            'company': self.company.id, 'exploitation': exploitation.id,
            'company_bank': None, 'banks': [self.entity.id],
        })
        self.assertIsNone(matrix(exploitation=exploitation.id)['banks'][0]['company_bank'])
        self.assertEqual(matrix()['banks'][0]['company_bank'], self.bank_x.id)
