"""Informes de cartera amb un compromís de pagament: els diners surten una sola vegada, amb o sense filtres.

Les quotes surten si totes les factures del compromís passen els filtres; si només una part, surten els rebuts
originals."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TestCase
from django.utils import timezone, translation
from rest_framework.test import APIClient

from billing.models import (Billing, CommitmentDeposit, CommitmentDepositStatus, Invoice, InvoiceStatus, Payment,
                            PaymentMovement, PaymentRemittance)
from billing.tests import test_commitment_auto_close as auto_close
from billing.tests import test_commitment_paid_payment_edit as paid_edit
from billing.utils.commitment_close_service import (exclude_commitment_settlement_logs, liquidate_original_payments,
                                                    settled_by_commitment)
from billing.utils.invoice_list_queryset import invoice_list_config_tokens
from contract.models import Contract, PaymentType
from coredata.models import ConfigProject, Person
from logger.models import LogCommitmentDepositMovement, LogPaymentStatusChange
from service.models import Company, Exploitation
from statistics.utils import report_wallet_service as rws

BANK_ORIG = 'ES0000490000000000000000'
BANKS_QUOTA = ('ES0021000000000000000000', 'ES0021000000000000000000', 'ES0000810000000000000000')
Q = ['CP000101', 'CP000102', 'CP000103']
O = ['O1', 'O2', 'O3']
NONE = (0, 0, [])
NOT_SENT = object()


def res(tokens, amount=None):
    return (len(tokens), 100 * len(tokens) if amount is None else amount, sorted(tokens))


class ReportFixtures(auto_close.Fixtures, TestCase):
    """Compromís de tres quotes de 100 sobre tres factures de 100."""

    @classmethod
    def setUpTestData(cls):
        cls.create_base_data()
        ConfigProject.objects.update_or_create(token='invoice_type_invoice_token', defaults={'value': 'FACT'})
        # El mateix valor que initial_data (els informes d'impagats porten el '-1' fix al codi)
        ConfigProject.objects.update_or_create(
            token='commitment_deposit_status_cancelled_token', defaults={'value': '-1'})

    def setUp(self):
        translation.deactivate_all()
        self.today = timezone.localdate()
        # Memoritzat per procés: el 'FACT' d'aquests tests no ha d'arribar als mòduls següents
        self.addCleanup(invoice_list_config_tokens.cache_clear)

    def build(self, orig='CARD', quota='CASH', paid=3, liquidate=True, spec=({}, {}, {}), confirmed=False):
        """spec: un dict per factura amb contract (A/B/None) i company (1/2/None).

        confirmed: els originals porten payment_date = data de factura, com en confirmar-la."""
        paid_edit.CommitmentDepositPaymentCollectionTests.setUp(self)
        self.companies = [Company.objects.create(vat=f'CO{i}', name=f'Co{i}') for i in (1, 2)]
        self.expls = [Exploitation.objects.create(token=f'EXP{i}', name=f'Exp{i}', company=c)
                      for i, c in zip((1, 2), self.companies)]
        self.persons = [Person.objects.create(token=f'P{i}', name='Test', surname=f'Person{i}') for i in (1, 2)]
        Contract.objects.filter(id=self.contract.id).update(holder=self.persons[0])
        self.contract_b = Contract.objects.create(token='C-B', holder=self.persons[1])
        contracts = {'A': self.contract, 'B': self.contract_b, None: None}
        self.billings, self.invoices, self.originals = [], [], []
        for i, row in enumerate(spec):
            billing = Billing.objects.create(token=f'LOT{i + 1}', name=f'LOT{i + 1}')
            company = row.get('company', 1)
            invoice = Invoice.objects.bulk_create([Invoice(
                token=f'INV{i + 1}', serie_final=f'F-{i + 1}', type_final='FACT',
                issue_date=self.today,
                status=InvoiceStatus.objects.get(token='IS_commitment'), total_final=Decimal('100.00'),
                exploitation=self.expls[0],
                company=self.companies[company - 1] if company else None, billing=billing,
                contract=contracts[row.get('contract', 'A')], payment_type_token_final=orig)])[0]
            self.billings.append(billing)
            self.invoices.append(invoice)
            self.originals.append(Payment.objects.create(
                token=f'O{i + 1}', invoice=invoice, amount=Decimal('100.00'), status=self.payment_status['4'],
                payment_type=orig, payment_type_token=orig, payment_bank=BANK_ORIG,
                payment_date=invoice.issue_date if confirmed else None, due_date=self.today))
            self.deposit.invoices.add(invoice)
        self.quotas = [self.payment]
        for index in (2, 3):
            self.quotas.append(Payment.objects.create(
                token=f'CP00010{index}', commitment_deposit=self.deposit, contract=self.deposit.contract,
                amount=Decimal('100.00'), status=self.payment_status['1'], payment_type=quota,
                payment_type_token=quota, due_date=self.today))
        user = get_user_model().objects.create_superuser(f'u{self.deposit.id}', 'u@example.com', 'x')
        self.client = APIClient()
        self.client.force_authenticate(user)
        for index, q in enumerate(self.quotas):
            p = Payment.objects.get(id=q.id)
            p.payment_type_token = p.payment_type = quota
            p.payment_bank = BANKS_QUOTA[index]
            if index < paid:
                p.status = self.payment_status['0']
                p.payment_date = self.today - timedelta(days=(2 - index) * 5)
            with self.captureOnCommitCallbacks(execute=True):
                p.save()
        if paid == 3 and liquidate and not settled_by_commitment().exists():
            liquidate_original_payments(self.deposit)

    def give_back(self, *indexes):
        response = self.client.post('/billing/payment/manage-rejection-payments/', {'payments_to_return': [
            {'id': self.quotas[i].id, 'payment_id': self.quotas[i].id, 'rjt_dt': self.today.isoformat()}
            for i in indexes]}, format='json')
        self.assertEqual(response.status_code, 200)

    def cancelled_deposit(self, *invoices):
        status, _ = CommitmentDepositStatus.objects.get_or_create(token='-1', defaults={'name': 'Cancelled'})
        old = CommitmentDeposit.objects.create(token='CP-OLD', status=status, total=Decimal('100.00'))
        old.invoices.add(*invoices)
        quota = Payment.objects.create(
            token='CPOLD', commitment_deposit=old, amount=Decimal('100.00'), status=self.payment_status['-6'],
            payment_type_token='DIRECT_DEBIT', payment_bank=BANKS_QUOTA[0], due_date=self.today)
        return old, quota

    def run_report(self, name, **extra):
        """(nombre, total, rebuts) de l'Excel que genera l'informe."""
        captured, seen = {}, []

        def wrap(real):
            def inner(payment):
                seen.append(payment.token)
                return real(payment)
            return inner

        data = {'date_range': [f'{(self.today - timedelta(days=30)).isoformat()}T00:00:00.000Z',
                               f'{(self.today + timedelta(days=30)).isoformat()}T00:00:00.000Z'], **extra}
        if name == 'summary' and 'payment_type_ids' not in data:
            data['payment_type_ids'] = ','.join(str(t.id) for t in PaymentType.objects.all())
        if data.get('payment_type_ids') is NOT_SENT:
            del data['payment_type_ids']
        with mock.patch.object(rws, 'save_report', side_effect=lambda content, **kw: captured.update(book=content)), \
                mock.patch.object(rws, '_get_payment_invoice', side_effect=wrap(rws._get_payment_invoice)), \
                mock.patch.object(rws, '_wallet_payment_contract', side_effect=wrap(rws._wallet_payment_contract)):
            getattr(rws, f'generate_wallet_{name}')(mock.Mock(data=data, query_params={}), None, None)
        self.assertIn('book', captured, f'{name}: no workbook')
        book = self.book = captured['book']
        rows = [list(r) for r in book.worksheets[0].iter_rows(values_only=True)]
        total = next(r for r in rows if r[0] in ('TOTAL', 'TOTALS', 'TOTALES'))
        col_n, col_t = {'summary': (2, 4), 'bank_list': (2, 3), 'bank_summary': (2, 3),
                        'bank_detailed_summary': (1, 8), 'cash_detailed_summary': (1, 4),
                        'unpaid_summary': (3, 5), 'all_unpaid_summary': (3, 5)}[name]
        number, amount = int(total[col_n]), float(str(total[col_t]).split()[0])
        if name == 'summary':
            seen = [r[1] for r in rows if r[0] == '00']
        elif name == 'bank_list':
            seen = [r[0] for s in book.worksheets[1:] for r in s.iter_rows(values_only=True)
                    if str(r[0]).startswith(('O', 'CP', 'X'))]
        elif name == 'bank_summary':
            start = next(i for i, r in enumerate(rows) if r[0] == 'BANC')
            banks = [r for r in rows[start + 1:] if r[2] is not None and r[0] != 'TOTALS']
            self.assertEqual(number, sum(int(r[2]) for r in banks))
            self.assertEqual(amount, sum(float(r[3].split()[0]) for r in banks))
            return number, amount, sorted(f'{r[0]}x{r[2]}' for r in banks)
        return number, amount, sorted(seen)

    def check(self, expected_by_case, reports, cases):
        for report in reports:
            for label, extra in cases:
                with self.subTest(report=report, filter=label):
                    self.assertEqual(self.run_report(report, **extra), expected_by_case(report, label))

    def cases(self):
        a, b = self.contract.id, self.contract_b.id
        lots = [x.id for x in self.billings]
        co, person = self.companies[0].id, self.persons[0].id
        return [('none', {}), ('contract', {'contract_ids': [a]}), ('person', {'person_ids': [person]}),
                ('company', {'company_ids': [co]}), ('lots123', {'billing_ids': lots}),
                ('exploitation', {'exploitation_id': self.expls[0].id}),
                ('all combined', {'contract_ids': [a], 'person_ids': [person], 'company_ids': [co],
                                  'billing_ids': lots, 'exploitation_id': self.expls[0].id}),
                ('lot1', {'billing_ids': lots[:1]}), ('lot12', {'billing_ids': lots[:2]}),
                ('contract+lot1', {'contract_ids': [a], 'billing_ids': lots[:1]}),
                ('company+lot12', {'company_ids': [co], 'billing_ids': lots[:2]}),
                ('other contract', {'contract_ids': [b]})]


FULL = ('none', 'contract', 'person', 'company', 'lots123', 'exploitation', 'all combined')
PARTIAL = {'lot1': ['O1'], 'contract+lot1': ['O1'], 'lot12': ['O1', 'O2'], 'company+lot12': ['O1', 'O2']}


def banks(pairs):
    return (sum(n for _, n in pairs), 100.0 * sum(n for _, n in pairs), sorted(f'{b}x{n}' for b, n in pairs))


QUOTA_BANKS = banks([('2100', 2), ('0081', 1)])


class SettledTests(ReportFixtures):

    def test_card_originals_cash_quotas(self):
        self.build()

        def expected(report, label):
            if label in FULL:
                return res(Q)
            return res(PARTIAL[label]) if label in PARTIAL else NONE
        self.check(expected, ['summary', 'cash_detailed_summary'], self.cases())

    def test_summary_exploitation_is_only_filtered_when_chosen(self):
        self.build()
        lot1 = [self.billings[0].id]
        e1, e2 = [e.id for e in self.expls]
        for extra, expected in (({}, res(Q)), ({'billing_ids': lot1}, res(['O1'])),
                                ({'exploitation_id': e1}, res(Q)),
                                ({'exploitation_id': e1, 'billing_ids': lot1}, res(['O1'])),
                                ({'exploitation_id': e2}, NONE)):
            with self.subTest(extra=extra):
                self.assertEqual(self.run_report('summary', **extra), expected)

    def test_dd_quotas_bank_reports(self):
        for orig in ('CARD', 'DIRECT_DEBIT'):
            with self.subTest(orig=orig):
                sid = transaction.savepoint()
                try:
                    self.build(orig=orig, quota='DIRECT_DEBIT')
                    self.assertTrue(settled_by_commitment().exists())

                    def expected(report, label):
                        # Els originals liquidats no són domiciliats: amb una part dels lots no surt res
                        if label not in FULL:
                            return (0, 0.0, []) if report == 'bank_summary' else NONE
                        return QUOTA_BANKS if report == 'bank_summary' else res(Q)
                    self.check(expected, ['bank_list', 'bank_summary', 'bank_detailed_summary'], self.cases())
                finally:
                    transaction.savepoint_rollback(sid)

    def test_fully_paid_dd_not_liquidated(self):
        self.build(orig='DIRECT_DEBIT', quota='DIRECT_DEBIT', liquidate=False)

        def expected(report, label):
            if report == 'bank_summary':
                if label in FULL:
                    return QUOTA_BANKS
                return banks([('0049', len(PARTIAL[label]))]) if label in PARTIAL else (0, 0.0, [])
            return res(Q) if label in FULL else NONE
        self.check(expected, ['bank_list', 'bank_summary', 'bank_detailed_summary'], self.cases())


class PaymentTypeSelectionTests(ReportFixtures):
    """«Resum de rebuts domiciliats»: la pantalla envia payment_type_ids buit."""

    def setUp(self):
        super().setUp()
        self.build()
        self.cash, _ = PaymentType.objects.get_or_create(token='CASH', defaults={'name': 'Cash'})
        self.balance, _ = PaymentType.objects.get_or_create(token='BALANCE', defaults={'name': 'Balance'})
        # Rebuts cobrats fora del compromís: en efectiu, amb saldo i sense forma de pagament
        invoice = Invoice.objects.bulk_create([Invoice(
            token='INVX', serie_final='F-X', type_final='FACT', issue_date=self.today,
            total_final=Decimal('300.00'), exploitation=self.expls[0], company=self.companies[0],
            contract=self.contract)])[0]
        Payment.objects.bulk_create([Payment(
            token=token, invoice=invoice, amount=Decimal('100.00'), status=self.payment_status['0'],
            payment_type=method, payment_type_token=method, payment_date=self.today)
            for token, method in (('XCASH', 'CASH'), ('XBAL', 'BALANCE'), ('XNULL', None))])

    def assert_summary(self, ids, expected):
        e1, e2 = [e.id for e in self.expls]
        for label, extra, want in (('all', {}, expected), ('exploitation', {'exploitation_id': e1}, expected),
                                   ('other exploitation', {'exploitation_id': e2}, NONE)):
            with self.subTest(ids=ids, filter=label):
                self.assertEqual(self.run_report('summary', payment_type_ids=ids, **extra), want)

    def test_no_payment_type_chosen_lists_every_type_but_balance(self):
        for ids in ('', None, NOT_SENT):
            self.assert_summary(ids, res(Q + ['XCASH', 'XNULL']))

    def test_chosen_payment_types_still_filter(self):
        self.assert_summary(str(self.cash.id), res(Q + ['XCASH']))
        self.assert_summary(str(self.balance.id), res(['XBAL']))
        self.assert_summary(f'{self.cash.id},{self.balance.id}', res(Q + ['XBAL', 'XCASH']))


class HalfPaidTests(ReportFixtures):

    def test_cash(self):
        self.build(paid=1)
        self.check(lambda r, label: res(Q[:1]) if label in FULL else NONE,
                   ['summary', 'cash_detailed_summary'], self.cases())

    def test_direct_debit(self):
        self.build(orig='DIRECT_DEBIT', quota='DIRECT_DEBIT', paid=1)

        def expected(report, label):
            if report == 'bank_summary':
                # sense filtre d'estat: les quotes pendents compten; amb una part, els originals en compromís
                if label in FULL:
                    return QUOTA_BANKS
                return banks([('0049', len(PARTIAL[label]))]) if label in PARTIAL else (0, 0.0, [])
            return res(Q[:1]) if label in FULL else NONE
        self.check(expected, ['bank_list', 'bank_summary', 'bank_detailed_summary'], self.cases())


class UnpaidTests(ReportFixtures):
    REPORTS = ['unpaid_summary', 'all_unpaid_summary']

    def test_all_quotas_returned(self):
        self.build(quota='DIRECT_DEBIT')
        self.give_back(0, 1, 2)
        # amb una part no surten les quotes, i els originals tornen a «en compromís», que no és impagat
        self.check(lambda r, label: res(Q) if label in FULL else NONE, self.REPORTS, self.cases())

    def test_one_quota_returned(self):
        self.build(quota='DIRECT_DEBIT')
        self.give_back(1)
        self.check(lambda r, label: res(Q[1:2]) if label in FULL else NONE, self.REPORTS, self.cases())

    def test_half_paid_returned(self):
        self.build(orig='DIRECT_DEBIT', quota='DIRECT_DEBIT', paid=1)
        self.give_back(0)
        self.check(lambda r, label: res(Q[:1]) if label in FULL else NONE, self.REPORTS, self.cases())


class SplitDimensionTests(ReportFixtures):
    """Factures diferents: dos contractes i titulars, dues societats, valors buits."""

    def both(self, extra, tokens):
        for report in ('summary', 'cash_detailed_summary'):
            with self.subTest(report=report, extra=extra):
                self.assertEqual(self.run_report(report, **extra), res(tokens) if tokens else NONE)

    def test_two_contracts_two_persons(self):
        self.build(spec=({}, {}, {'contract': 'B'}))
        a, b, lots = self.contract.id, self.contract_b.id, [x.id for x in self.billings]
        self.both({'contract_ids': [a]}, O[:2])
        self.both({'contract_ids': [b]}, O[2:])
        self.both({'contract_ids': [a, b]}, Q)
        self.both({'person_ids': [self.persons[0].id]}, O[:2])
        self.both({'person_ids': [p.id for p in self.persons]}, Q)
        # cada condició la compleix una factura diferent: no en surt cap
        self.both({'contract_ids': [b], 'billing_ids': lots[:1]}, [])
        self.both({'person_ids': [self.persons[1].id], 'billing_ids': lots[:2]}, [])
        self.both({'contract_ids': [a], 'billing_ids': lots}, O[:2])

    def test_null_contract_and_company_fail(self):
        self.build(spec=({}, {}, {'contract': None, 'company': None}))
        self.both({'contract_ids': [self.contract.id]}, O[:2])
        self.both({'person_ids': [self.persons[0].id]}, O[:2])
        self.both({'company_ids': [self.companies[0].id]}, O[:2])
        self.both({}, Q)

    def test_two_companies(self):
        self.build(spec=({}, {}, {'company': 2}))
        ids = [c.id for c in self.companies]
        self.both({'company_ids': ids[:1]}, O[:2])
        self.both({'company_ids': ids[1:]}, O[2:])
        self.both({'company_ids': ids}, Q)

    def test_commitment_without_invoices_never_matches(self):
        self.build()
        empty = CommitmentDeposit.objects.create(token='CP-EMPTY', status=self.deposit_status['CD_PENDING'])
        Payment.objects.create(token='CPEMPTY', commitment_deposit=empty, amount=Decimal('5.00'),
                               status=self.payment_status['0'], payment_type_token='CASH',
                               payment_date=self.today)
        self.both({'contract_ids': [self.contract.id]}, Q)
        self.assertEqual(self.run_report('cash_detailed_summary'), (4, 305.0, Q + ['CPEMPTY']))


class EdgeTests(ReportFixtures):

    def test_invoice_also_in_a_cancelled_commitment(self):
        self.build()
        self.cancelled_deposit(self.invoices[0])
        for label, extra in self.cases():
            with self.subTest(filter=label):
                expected = res(Q) if label in FULL else res(PARTIAL[label]) if label in PARTIAL else NONE
                self.assertEqual(self.run_report('cash_detailed_summary', **extra), expected)
                self.assertEqual(self.run_report('summary', **extra), expected)

    def test_cancelled_commitment_in_unpaid_and_bank_summary(self):
        self.build(orig='DIRECT_DEBIT', quota='DIRECT_DEBIT', paid=0)
        self.cancelled_deposit(self.invoices[0])
        Payment.objects.filter(token='CPOLD').update(status=self.payment_status['-2'], reject_date=self.today)
        lot1 = {'billing_ids': [self.billings[0].id]}
        self.assertEqual(self.run_report('unpaid_summary'), NONE)
        self.assertEqual(self.run_report('unpaid_summary', **lot1), NONE)
        # el compromís anul·lat no amaga l'original (bank_summary no filtra per estat i també llista el seu rebut)
        self.assertEqual(self.run_report('bank_summary', **lot1), banks([('0049', 1), ('2100', 1)]))

    def test_only_in_a_cancelled_commitment_stays_visible(self):
        self.build(paid=0)
        self.deposit.invoices.clear()
        self.cancelled_deposit(self.invoices[0])
        Payment.objects.filter(id=self.originals[0].id).update(
            status=self.payment_status['0'], payment_date=self.today)
        for extra in ({}, {'billing_ids': [self.billings[0].id]}):
            with self.subTest(extra=extra):
                self.assertEqual(self.run_report('cash_detailed_summary', **extra), res(['O1']))
                self.assertEqual(self.run_report('summary', **extra), res(['O1']))

    def test_commitment_without_quota_receipts_hides_nothing(self):
        self.build(paid=0)
        Payment.objects.filter(id__in=[q.id for q in self.quotas]).delete()
        Payment.objects.filter(id__in=[o.id for o in self.originals]).update(
            status=self.payment_status['0'], payment_date=self.today)
        for extra in ({}, {'contract_ids': [self.contract.id]}):
            with self.subTest(extra=extra):
                self.assertEqual(self.run_report('cash_detailed_summary', **extra), res(O))
                self.assertEqual(self.run_report('summary', **extra), res(O))

    def test_original_paid_on_its_own_is_kept(self):
        self.build(paid=1)
        Payment.objects.filter(id=self.originals[0].id).update(
            status=self.payment_status['0'], payment_date=self.today)
        PaymentMovement.objects.create(
            payment=self.originals[0], previous_status=self.payment_status['4'],
            current_status=self.payment_status['0'], movement_date=self.today)
        both = res(['O1', 'CP000101'])
        for label, extra in self.cases():
            with self.subTest(filter=label):
                expected = both if label in FULL else res(['O1']) if label in PARTIAL else NONE
                self.assertEqual(self.run_report('cash_detailed_summary', **extra), expected)
                self.assertEqual(self.run_report('summary', **extra), expected)

    def remittance(self, token, payments):
        remittance = PaymentRemittance.objects.create(token=token)
        remittance.payments.add(*payments)
        return remittance.id

    def test_remittance_filter_stays_on_the_receipt(self):
        self.build()
        rem_o, rem_q = self.remittance('REM-O', self.originals), self.remittance('REM-Q', self.quotas)
        a, lot1 = [self.contract.id], [self.billings[0].id]
        for report in ('summary', 'cash_detailed_summary'):
            for extra, tokens in (
                    ({'remittance_ids': [rem_q]}, Q), ({'remittance_ids': [rem_o]}, O),
                    ({'remittance_ids': [rem_q], 'contract_ids': a}, Q),
                    ({'remittance_ids': [rem_o], 'contract_ids': a}, O),
                    ({'remittance_ids': [rem_o], 'billing_ids': lot1}, ['O1']),
                    ({'remittance_ids': [rem_q], 'billing_ids': lot1}, [])):
                with self.subTest(report=report, extra=extra):
                    self.assertEqual(self.run_report(report, **extra), res(tokens) if tokens else NONE)

    def test_remittance_filter_bank_and_unpaid(self):
        self.build(orig='DIRECT_DEBIT', quota='DIRECT_DEBIT', paid=1)
        rem_o, rem_q = self.remittance('REM-O', self.originals), self.remittance('REM-Q', self.quotas)
        self.assertEqual(self.run_report('bank_summary', remittance_ids=[rem_o]), banks([('0049', 3)]))
        self.assertEqual(self.run_report('bank_summary', remittance_ids=[rem_o], contract_ids=[self.contract.id]),
                         banks([('0049', 3)]))
        self.assertEqual(self.run_report('bank_summary', remittance_ids=[rem_q]), QUOTA_BANKS)
        self.give_back(0)
        for report in ('unpaid_summary', 'all_unpaid_summary'):
            with self.subTest(report=report):
                self.assertEqual(self.run_report(report, remittance_id=rem_q, date_range=None), res(Q[:1]))
                self.assertEqual(self.run_report(report, remittance_id=rem_q, date_range=None,
                                                 contract_ids=[self.contract.id]), res(Q[:1]))

    def test_bank_summary_totals_two_banks(self):
        self.build(quota='DIRECT_DEBIT')
        self.assertEqual(self.run_report('bank_summary'), (3, 300.0, ['0081x1', '2100x2']))

    def test_receipt_without_amount_counts_as_zero(self):
        self.build(quota='DIRECT_DEBIT')
        invoice = Invoice.objects.bulk_create([Invoice(
            token='INVX', serie_final='F-X', type_final='FACT', issue_date=self.today,
            total_final=Decimal('300.00'), exploitation=self.expls[0], company=self.companies[0],
            contract=self.contract)])[0]
        # L'informe d'efectiu exclou els domiciliats: cal un rebut de cada forma de pagament
        Payment.objects.bulk_create([Payment(
            token=token, invoice=invoice, amount=None, status=self.payment_status['0'], payment_type=method,
            payment_type_token=method, payment_bank=BANK_ORIG, payment_date=self.today)
            for token, method in (('XDD', 'DIRECT_DEBIT'), ('XCASH', 'CASH'))])
        # (informe, resultat esperat, referència de la fila sense import, columna de l'import)
        for report, expected, key, column in (
                ('summary', res(Q + ['XCASH', 'XDD'], 300), 'XDD', 4),
                ('bank_list', res(Q + ['XDD'], 300), 'XDD', 5),
                ('bank_summary', (4, 300.0, ['0049x1', '0081x1', '2100x2']), None, None),
                ('cash_detailed_summary', res(['XCASH'], 0), 'F-X', 4)):
            with self.subTest(report=report):
                self.assertEqual(self.run_report(report), expected)
                if key:
                    row = next(r for s in self.book.worksheets for r in s.iter_rows(values_only=True) if key in r)
                    self.assertEqual(row[column], 0)


class LiquidatePaymentTests(ReportFixtures):

    def setUp(self):
        super().setUp()
        # la resposta del PUT serialitza la factura
        for key, value in (('invoice_type_budget_token', 'PRES'), ('debt_vulnerable_token', 'VUL')):
            ConfigProject.objects.get_or_create(token=key, defaults={'value': value})

    def liquidate_button(self, index=0):
        """«Liquidar pagament»: la petició de PayCommitmentInvoice.vue."""
        response = self.client.put(f'/billing/payment/{self.originals[index].id}/',
                                   {'status_token': '0', 'is_piggy_contract': False}, format='json')
        self.assertEqual(response.status_code, 200, response.data)

    def cancel(self):
        CommitmentDepositStatus.objects.get_or_create(token='-1', defaults={'name': 'Cancelled'})
        response = self.client.patch(
            f'/billing/commitment-deposit/{self.deposit.id}/', {'status_token': '-1'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)

    def by_filter(self, report, full, partial):
        """full: amb tot el compromís dins del filtre; partial: només amb el primer lot."""
        for label, extra in self.cases():
            if label not in FULL and label not in ('lot1', 'contract+lot1'):
                continue
            with self.subTest(report=report, filter=label):
                self.assertEqual(self.run_report(report, **extra), full if label in FULL else partial)

    def cancel_after_liquidating(self, confirmed):
        """Quota retornada, un original liquidat i compromís anul·lat: 200 cobrats."""
        self.build(quota='DIRECT_DEBIT', liquidate=False, confirmed=confirmed)
        self.give_back(0)
        self.liquidate_button()
        self.cancel()

    def check_after_cancel(self):
        two = res(Q[1:])
        self.by_filter('summary', two, res(['O1']))
        self.by_filter('cash_detailed_summary', NONE, res(['O1']))
        self.by_filter('bank_list', two, NONE)

    def test_cancelled_after_liquidating(self):
        self.cancel_after_liquidating(confirmed=False)
        self.check_after_cancel()

    def test_cancelled_after_liquidating_confirmed_originals(self):
        self.cancel_after_liquidating(confirmed=True)
        self.check_after_cancel()

    def button_case(self, orig, quota):
        """Compromís viu, una quota cobrada i «Liquidar pagament» d'un original: 100 cobrats."""
        self.build(orig=orig, quota=quota, paid=1, confirmed=True)
        self.liquidate_button()

    def test_button_cash_quota(self):
        for orig in ('CASH', 'CARD', 'DIRECT_DEBIT'):
            with self.subTest(orig=orig):
                sid = transaction.savepoint()
                try:
                    self.button_case(orig, 'CASH')
                    for report in ('summary', 'cash_detailed_summary'):
                        self.by_filter(report, res(Q[:1]), res(['O1']))
                    for report in ('bank_list', 'bank_detailed_summary'):
                        self.by_filter(report, NONE, NONE)
                finally:
                    transaction.savepoint_rollback(sid)

    def test_button_dd_quota(self):
        for orig in ('CASH', 'CARD', 'DIRECT_DEBIT'):
            with self.subTest(orig=orig):
                sid = transaction.savepoint()
                try:
                    self.button_case(orig, 'DIRECT_DEBIT')
                    self.by_filter('summary', res(Q[:1]), res(['O1']))
                    for report in ('bank_list', 'bank_detailed_summary'):
                        self.by_filter(report, res(Q[:1]), NONE)
                    self.by_filter('cash_detailed_summary', NONE, res(['O1']))
                finally:
                    transaction.savepoint_rollback(sid)

    def test_button_leaves_no_collection_and_reopens_on_return(self):
        self.build(quota='DIRECT_DEBIT', paid=1, confirmed=True)
        self.liquidate_button()
        o1 = self.originals[0]
        self.assertFalse(PaymentMovement.objects.filter(payment=o1).exists())
        self.assertTrue(settled_by_commitment().filter(id=o1.id).exists())
        logs = LogPaymentStatusChange.objects.filter(object_id=o1.id)
        self.assertEqual(logs.count(), 1)
        self.assertEqual(exclude_commitment_settlement_logs(logs).count(), 0)
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining_to_share, Decimal('0.00'))
        self.assertEqual(Invoice.objects.get(id=self.invoices[0].id).status.token, 'IS_paid')
        self.assertEqual(LogCommitmentDepositMovement.objects.filter(paid_invoice_payment=o1).count(), 1)

        self.give_back(0)
        o1.refresh_from_db()
        self.assertEqual(o1.status.token, '4')
        self.assertEqual(Invoice.objects.get(id=self.invoices[0].id).status.token, 'IS_commitment')
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining_to_share, Decimal('0.00'))

    def statuses(self):
        return [Payment.objects.get(id=o.id).status.token for o in self.originals]

    def test_button_only_touches_the_chosen_original(self):
        self.build(paid=1, confirmed=True)
        self.liquidate_button(1)
        self.assertEqual(self.statuses(), ['4', '0', '4'])
        self.assertEqual(
            [Invoice.objects.get(id=i.id).status.token for i in self.invoices],
            ['IS_commitment', 'IS_paid', 'IS_commitment'])
        self.assertFalse(PaymentMovement.objects.filter(payment__in=self.originals).exists())

    def test_button_cannot_liquidate_more_than_the_balance(self):
        """Una quota cobrada (100) i dues pestanyes amb el mateix saldo carregat: el segon original no hi cap."""
        self.build(paid=1, confirmed=True)
        self.liquidate_button(0)
        response = self.client.put(f'/billing/payment/{self.originals[1].id}/', {'status_token': '0'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('detail', response.data)
        self.assertEqual(self.statuses(), ['0', '4', '4'])
        self.assertEqual(Invoice.objects.get(id=self.invoices[1].id).status.token, 'IS_commitment')
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.remaining_to_share, Decimal('0.00'))

    def test_button_keeps_the_excluded_mark(self):
        self.build(paid=1, confirmed=True)
        response = self.client.put(f'/billing/payment/{self.originals[0].id}/',
                                   {'status_token': '0', 'is_excluded': True}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        original = Payment.objects.get(id=self.originals[0].id)
        self.assertEqual((original.status.token, original.is_excluded), ('0', True))

    def test_button_on_every_original_counts_the_quotas_once(self):
        self.build(liquidate=False, confirmed=True)
        for index in range(3):
            self.liquidate_button(index)
        self.assertEqual(self.statuses(), ['0', '0', '0'])
        self.assertEqual(settled_by_commitment().count(), 3)
        self.by_filter('summary', res(Q), res(['O1']))
        self.by_filter('cash_detailed_summary', res(Q), res(['O1']))

    def test_original_of_a_cancelled_commitment_is_not_liquidated_from_it(self):
        self.build(paid=1, confirmed=True)
        self.cancel()
        self.liquidate_button()
        self.assertFalse(LogCommitmentDepositMovement.objects.filter(paid_invoice_payment=self.originals[0]).exists())

    def test_original_collected_with_new_money_is_kept(self):
        self.build(paid=1, confirmed=True)
        cash = PaymentType.objects.get(token='CASH')
        response = self.client.post('/billing/payment/manual-payment/', {
            'id': self.originals[0].id, 'payment_date': self.today.isoformat(), 'payment_method': cash.id},
            format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(PaymentMovement.objects.filter(payment=self.originals[0]).exists())
        both = res(['O1', 'CP000101'])
        self.by_filter('cash_detailed_summary', both, res(['O1']))
        self.by_filter('summary', both, res(['O1']))

    def test_old_cancelled_commitment_with_collected_quota(self):
        """O1 liquidat pel compromís vigent; un d'anterior anul·lat també tenia una quota cobrada."""
        self.build()
        old, quota = self.cancelled_deposit(self.invoices[0])
        Payment.objects.filter(id=quota.id).update(status=self.payment_status['0'], payment_date=self.today)
        lot1 = {'billing_ids': [self.billings[0].id]}
        self.assertEqual(self.run_report('cash_detailed_summary', **lot1), res(['O1']))
        self.assertEqual(self.run_report('cash_detailed_summary'), res(Q))

    def test_bank_summary_nothing_collected_yet(self):
        self.build(orig='DIRECT_DEBIT', quota='DIRECT_DEBIT', paid=0, confirmed=True)
        for extra in ({}, {'contract_ids': [self.contract.id]}):
            with self.subTest(extra=extra):
                self.assertEqual(self.run_report('bank_summary', **extra), QUOTA_BANKS)
                self.assertEqual(self.run_report('bank_detailed_summary', **extra), NONE)

    def test_bank_detailed_confirmed_originals(self):
        for paid in (1, 3):
            with self.subTest(paid=paid):
                sid = transaction.savepoint()
                try:
                    self.build(orig='DIRECT_DEBIT', quota='DIRECT_DEBIT', paid=paid, liquidate=False, confirmed=True)
                    self.by_filter('bank_detailed_summary', res(Q[:paid]), res(['O1']))
                finally:
                    transaction.savepoint_rollback(sid)

    def test_inactive_quotas(self):
        """Els informes llisten les quotes inactives, o sigui que continuen substituint els originals."""
        self.build()
        Payment.objects.filter(id__in=[q.id for q in self.quotas]).update(is_active=False)
        self.by_filter('summary', res(Q), res(['O1']))
        self.by_filter('cash_detailed_summary', res(Q), res(['O1']))
