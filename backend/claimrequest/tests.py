from types import SimpleNamespace

from django.contrib.auth.models import User
from django.db.models import Q
from django.test import SimpleTestCase, TestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.test import APIClient

from billing.models import Invoice, InvoiceStatus, ReadingBatchTemplate
from claimrequest.tasks import _build_claim_request_filters
from claimrequest.views.claim_request_view import _read_contract_tokens
from claimrequest.utils.claim_request_service import (
    change_of_name_contract_ids,
    claim_contract_invoices_q,
    closed_termination_not_claimable_q,
    contract_from_finished_request,
    is_claimable_contract,
    resolve_invoice_contract,
)
from contract.models import (
    Contract, ContractRequest, ContractRequestStatus, ContractStatus, ContractTerminationRequest,
    ContractTerminationStatus, ContractTerminationType,
)
from coredata.models import ConfigProject, Person
from service.models import Route, RouteZone, SupplyPoint


def q_lookups(q):
    """Totes les condicions (lookup, valor) d'un Q, incloses les dels Q niats."""
    lookups = []
    for child in q.children:
        if isinstance(child, Q):
            lookups.extend(q_lookups(child))
        else:
            lookups.append(child)
    return lookups


class ClaimRequestReadingBatchTemplateFilterTests(TestCase):
    """El filtre de reclamació d'impagats per plantilla de lot de lectura
    restringeix els contractes per la ruta del punt de subministrament."""

    def setUp(self):
        for token in (
            'payment_status_expired_token',
            'payment_status_returned_token',
            'payment_status_endowment_token',
            'payment_status_irrecoverable_token',
            'claim_request_status_accepted_token',
            'claim_request_status_pending_token',
        ):
            ConfigProject.objects.get_or_create(token=token, defaults={'value': token.upper()})
        expired = ConfigProject.objects.get_or_create(
            token='invoice_status_expired_token', defaults={'value': 'EXPIRED'}
        )[0].value
        InvoiceStatus.objects.get_or_create(token=expired, defaults={'name': expired})

    def test_filter_by_reading_batch_template(self):
        filters, *_ = _build_claim_request_filters({'selectedReadingBatchTemplatesIds': [3, 5]})
        self.assertIn(
            ('supply_point_default__route_position__route__reading_batch_template__id__in', [3, 5]),
            q_lookups(filters),
        )

    def test_no_filter_without_reading_batch_template(self):
        filters, *_ = _build_claim_request_filters({})
        self.assertFalse(any('reading_batch_template' in lookup for lookup, _ in q_lookups(filters)))

    def test_confirmed_invoices_with_returned_payments_are_claimable_without_sepa_return(self):
        ConfigProject.objects.update_or_create(
            token='invoice_status_confirmed_token', defaults={'value': 'CONFIRMED'}
        )
        _, _, annotation_filters, *_ = _build_claim_request_filters({})
        lookups = q_lookups(annotation_filters)
        self.assertIn(('invoices__status__token', 'EXPIRED'), lookups)
        self.assertIn(('invoices__status__token', 'CONFIRMED'), lookups)
        self.assertIn(('invoices__payments__status__token', 'PAYMENT_STATUS_RETURNED_TOKEN'), lookups)

    def test_closed_termination_invoices_stay_eligible_by_positive_id(self):
        ConfigProject.objects.update_or_create(
            token='contract_termination_cancelled_token', defaults={'value': 'cancelled'}
        )
        ConfigProject.objects.update_or_create(
            token='contract_termination_completed_token', defaults={'value': 'completed'}
        )
        filters, payment_filters, annotation_filters, *_ = _build_claim_request_filters({})
        self.assertIn('invoices__id__in', [lookup for lookup, _ in q_lookups(filters)])
        self.assertIn('invoice_id__in', [lookup for lookup, _ in q_lookups(payment_filters)])
        self.assertIn('invoices__id__in', [lookup for lookup, _ in q_lookups(annotation_filters)])
        self.assertFalse(any('contract_termination' in lookup for lookup, _ in q_lookups(filters)))


class ContractFromFinishedRequestIdentityTests(TestCase):
    """El codi compartit no n'hi ha prou: el titular i el punt també han de coincidir."""

    def setUp(self):
        ConfigProject.objects.update_or_create(
            token='contract_request_finalize_token', defaults={'value': 'finalitzada'}
        )
        ConfigProject.objects.update_or_create(
            token='contract_terminated_status', defaults={'value': 'baixa'}
        )
        self.finalized = ContractRequestStatus.objects.create(token='finalitzada', name='Finalitzada')
        self.holder = Person.objects.create(token='H1', name='Titular')
        self.other_holder = Person.objects.create(token='H2', name='Altre')
        self.supply_point = SupplyPoint.objects.create(token='SP1')
        self.other_point = SupplyPoint.objects.create(token='SP2')

    def request(self, **kwargs):
        return ContractRequest.objects.create(
            status=self.finalized,
            holder=self.holder,
            supply_point_default=self.supply_point,
            **kwargs,
        )

    def test_accepts_token_when_holder_and_supply_point_match(self):
        request = self.request(token='C-1')
        contract = Contract.objects.create(
            token='C-1', holder=self.holder, supply_point_default=self.supply_point, is_active=True,
        )
        self.assertEqual(contract_from_finished_request(request).id, contract.id)

    def test_rejects_token_when_holder_differs_and_uses_the_matching_contract(self):
        request = self.request(token='C-1')
        Contract.objects.create(
            token='C-1', holder=self.other_holder, supply_point_default=self.supply_point, is_active=True,
        )
        matching = Contract.objects.create(
            token='C-ALT', holder=self.holder, supply_point_default=self.supply_point, is_active=True,
        )
        self.assertEqual(contract_from_finished_request(request).id, matching.id)

    def test_rejects_token_when_supply_point_differs(self):
        request = self.request(token='C-1')
        Contract.objects.create(
            token='C-1', holder=self.holder, supply_point_default=self.other_point, is_active=True,
        )
        self.assertIsNone(contract_from_finished_request(request))


class ResolveInvoiceContractTerminationTests(TestCase):
    """Una baixa tancada deixa la factura sense contracte reclamable, encara que
    la factura encara apunti al contracte. Sense baixa, o amb la baixa oberta,
    es conserva el contracte."""

    def setUp(self):
        ConfigProject.objects.update_or_create(
            token='contract_termination_cancelled_token', defaults={'value': 'cancelled'}
        )
        ConfigProject.objects.update_or_create(
            token='contract_termination_completed_token', defaults={'value': 'completed'}
        )
        self.contract = SimpleNamespace(id=1)

    def invoice(self, *, contract_id=1, termination_id=None, status_token=None, termination_active=True,
                change_of_name=False):
        termination = None
        if termination_id:
            termination = SimpleNamespace(
                is_active=termination_active,
                type=SimpleNamespace(is_change_of_name=change_of_name),
                status=SimpleNamespace(token=status_token) if status_token else None,
                contract=self.contract,
            )
        return SimpleNamespace(
            contract_id=contract_id,
            contract=self.contract if contract_id else None,
            contract_request_id=None,
            contract_termination_id=termination_id,
            contract_termination=termination,
        )

    def test_closed_termination_hides_the_invoice_contract(self):
        invoice = self.invoice(termination_id=5, status_token='completed')
        self.assertIsNone(resolve_invoice_contract(invoice))

    def test_invoice_without_termination_keeps_its_contract(self):
        invoice = self.invoice()
        self.assertIs(resolve_invoice_contract(invoice), self.contract)

    def test_open_termination_keeps_the_invoice_contract(self):
        invoice = self.invoice(termination_id=5, status_token='pending')
        self.assertIs(resolve_invoice_contract(invoice), self.contract)

    def test_open_termination_without_contract_uses_the_termination_contract(self):
        invoice = self.invoice(contract_id=None, termination_id=5, status_token='pending')
        self.assertIs(resolve_invoice_contract(invoice), self.contract)


    def test_completed_change_of_name_keeps_the_invoice_contract(self):
        invoice = self.invoice(termination_id=5, status_token='completed', change_of_name=True)
        self.assertIs(resolve_invoice_contract(invoice), self.contract)

    def test_completed_change_of_name_without_contract_uses_the_termination_contract(self):
        invoice = self.invoice(contract_id=None, termination_id=5, status_token='completed', change_of_name=True)
        self.assertIs(resolve_invoice_contract(invoice), self.contract)

    def test_cancelled_change_of_name_stays_hidden(self):
        invoice = self.invoice(termination_id=5, status_token='cancelled', change_of_name=True)
        self.assertIsNone(resolve_invoice_contract(invoice))

    def test_inactive_change_of_name_termination_stays_hidden(self):
        invoice = self.invoice(termination_id=5, status_token='completed', change_of_name=True,
                               termination_active=False)
        self.assertIsNone(resolve_invoice_contract(invoice))


class ChangeOfNameClaimableContractTests(TestCase):
    """Un contracte de baixa només es reclama si la baixa és un canvi de nom finalitzat."""

    def setUp(self):
        ConfigProject.objects.update_or_create(
            token='contract_termination_cancelled_token', defaults={'value': 'cancelled'}
        )
        ConfigProject.objects.update_or_create(
            token='contract_termination_completed_token', defaults={'value': 'completed'}
        )
        # El senyal de Contract exigeix aquesta configuració; un valor que no coincideix amb
        # l'estat de baixa evita generar la devolució de fiances
        ConfigProject.objects.update_or_create(
            token='contract_terminated_status', defaults={'value': 'not-used'})
        self.completed = ContractTerminationStatus.objects.create(token='completed', name='Finalitzada')
        self.cancelled = ContractTerminationStatus.objects.create(token='cancelled', name='Cancel·lada')
        self.name_change = ContractTerminationType.objects.create(
            token='holder-change', name='Canvi de nom', is_change_of_name=True)
        self.definitive = ContractTerminationType.objects.create(token='definitive', name='Baixa')
        self.holder = Person.objects.create(token='P-OLD', name='Titular antic')
        self.terminated_status = SimpleNamespace(token='terminated')
        self.active_status = SimpleNamespace(token='active')

    def termination(self, contract_token, *, type_, status, is_active=True):
        contract = Contract.objects.create(token=contract_token, holder=self.holder, is_active=True)
        termination = ContractTerminationRequest.objects.create(
            contract=contract, type=type_, status=status, is_active=is_active)
        return contract, termination

    def test_ids_only_include_completed_change_of_name(self):
        name_change, _ = self.termination('C-NC', type_=self.name_change, status=self.completed)
        definitive, _ = self.termination('C-DEF', type_=self.definitive, status=self.completed)
        cancelled, _ = self.termination('C-CAN', type_=self.name_change, status=self.cancelled)
        inactive, _ = self.termination('C-OFF', type_=self.name_change, status=self.completed, is_active=False)
        ids = change_of_name_contract_ids([name_change.id, definitive.id, cancelled.id, inactive.id, None])
        self.assertEqual(ids, {name_change.id})

    def test_ids_empty_without_contracts(self):
        self.assertEqual(change_of_name_contract_ids([]), set())
        self.assertEqual(change_of_name_contract_ids([None]), set())

    def test_active_contract_is_claimable(self):
        contract = SimpleNamespace(id=1, is_active=True, status=self.active_status)
        self.assertTrue(is_claimable_contract(contract, 'active', set()))

    def test_terminated_contract_needs_a_change_of_name(self):
        contract = SimpleNamespace(id=1, is_active=True, status=self.terminated_status)
        self.assertFalse(is_claimable_contract(contract, 'active', set()))
        self.assertTrue(is_claimable_contract(contract, 'active', {1}))

    def test_deleted_contract_is_never_claimable(self):
        contract = SimpleNamespace(id=1, is_active=False, status=self.terminated_status)
        self.assertFalse(is_claimable_contract(contract, 'active', {1}))

    def test_missing_contract_is_not_claimable(self):
        self.assertFalse(is_claimable_contract(None, 'active', {1}))

    def test_claimable_contract_queries_when_ids_not_given(self):
        name_change, _ = self.termination('C-NC', type_=self.name_change, status=self.completed)
        definitive, _ = self.termination('C-DEF', type_=self.definitive, status=self.completed)
        for contract in (name_change, definitive):
            contract.status = ContractStatus.objects.create(token='terminated', name='Baixa')
        self.assertTrue(is_claimable_contract(name_change, 'active'))
        self.assertFalse(is_claimable_contract(definitive, 'active'))

    def test_closed_termination_filter_keeps_completed_change_of_name_invoices(self):
        _, name_change = self.termination('C-NC', type_=self.name_change, status=self.completed)
        _, definitive = self.termination('C-DEF', type_=self.definitive, status=self.completed)
        _, cancelled = self.termination('C-CAN', type_=self.name_change, status=self.cancelled)
        _, inactive = self.termination('C-OFF', type_=self.name_change, status=self.completed, is_active=False)
        # bulk_create: els senyals de factura exigeixen molta configuració que aquí no importa
        created = Invoice.objects.bulk_create([
            Invoice(contract_termination=termination)
            for termination in (name_change, definitive, cancelled, inactive, None)
        ])
        invoices = dict(zip(('name_change', 'definitive', 'cancelled', 'inactive'), created))
        loose = created[4]
        eligible = set(Invoice.objects.exclude(closed_termination_not_claimable_q()).values_list('id', flat=True))
        self.assertIn(invoices['name_change'].id, eligible)
        self.assertIn(loose.id, eligible)
        self.assertNotIn(invoices['definitive'].id, eligible)
        self.assertNotIn(invoices['cancelled'].id, eligible)
        self.assertNotIn(invoices['inactive'].id, eligible)

    def test_contract_invoices_include_the_ones_hanging_only_from_its_termination(self):
        contract, termination = self.termination('C-NC', type_=self.name_change, status=self.completed)
        other, other_termination = self.termination('C-OTH', type_=self.name_change, status=self.completed)
        own, from_termination, from_other = Invoice.objects.bulk_create([
            Invoice(contract=contract), Invoice(contract_termination=termination),
            Invoice(contract_termination=other_termination),
        ])
        found = set(Invoice.objects.filter(claim_contract_invoices_q(contract)).values_list('id', flat=True))
        self.assertEqual(found, {own.id, from_termination.id})


class ReadingBatchTemplateSelectorFilterTests(TestCase):
    """Filtres `route_zone` i `has_routes` del llistat de plantilles de lot de lectura."""

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_superuser('admin-test', 'admin@test.local', 'x'))

        self.zone_a = RouteZone.objects.create(name='Zona A')
        self.zone_b = RouteZone.objects.create(name='Zona B')
        self.template_a1 = ReadingBatchTemplate.objects.create(name='A/1')
        self.template_a2 = ReadingBatchTemplate.objects.create(name='A/2')
        self.template_b1 = ReadingBatchTemplate.objects.create(name='B/1')
        self.template_empty = ReadingBatchTemplate.objects.create(name='Sense rutes')

        Route.objects.create(name='R1', route_zone=self.zone_a, reading_batch_template=self.template_a1)
        Route.objects.create(name='R2', route_zone=self.zone_a, reading_batch_template=self.template_a1)
        Route.objects.create(name='R3', route_zone=self.zone_a, reading_batch_template=self.template_a2)
        Route.objects.create(name='R4', route_zone=self.zone_b, reading_batch_template=self.template_b1)

    def get_ids(self, query=''):
        response = self.client.get(f'/billing/reading-batch-template/?{query}')
        self.assertEqual(response.status_code, 200)
        return [item['id'] for item in response.json()['results']]

    def test_has_routes_excludes_templates_without_routes(self):
        ids = self.get_ids('has_routes=true')
        self.assertCountEqual(ids, [self.template_a1.id, self.template_a2.id, self.template_b1.id])

    def test_route_zone_filter_without_duplicates(self):
        ids = self.get_ids(f'has_routes=true&route_zone={self.zone_a.id}')
        self.assertCountEqual(ids, [self.template_a1.id, self.template_a2.id])

    def test_without_params_returns_all(self):
        self.assertEqual(len(self.get_ids()), 4)


class ClaimContractsExportTests(TestCase):
    """Columnes calculades de l'exportació de contractes dels llistats de reclamació."""

    def setUp(self):
        from billing.models import Invoice, InvoiceLineItem, Payment, PaymentStatus
        from contract.models import Contract
        from pricing.models import PriceRate
        from service.models import SupplyPoint

        # Els signals de contracte, factura i pagament llegeixen aquests valors en desar.
        for token, value in (
            ('contract_terminated_status', '99'),
            ('payment_status_paid_token', '0'),
            ('payment_status_expired_token', '-1'),
            ('payment_status_returned_token', '-2'),
            ('payment_status_cancelled_token', '-4'),
            ('invoice_status_paid_token', 'PAID'),
            ('invoice_status_cancelled_token', 'CANCELLED'),
        ):
            ConfigProject.objects.get_or_create(token=token, defaults={'value': value})

        self.supply_point = SupplyPoint.objects.create(token='SP-TEST')
        self.contract = Contract.objects.create(token='C-TEST', supply_point_default=self.supply_point)
        expired = PaymentStatus.objects.get_or_create(token='-1', defaults={'name': 'Vençut'})[0]
        paid = PaymentStatus.objects.get_or_create(token='0', defaults={'name': 'Pagat'})[0]

        return_fee_rate = PriceRate.objects.create(token='RETURN-FEE')
        ConfigProject.objects.update_or_create(
            token='invoice_return_price_rate_token', defaults={'value': return_fee_rate.token}
        )

        def invoice_with_payments(*payments, return_fee=False):
            invoice = Invoice.objects.create(contract=self.contract)
            for payment_status, amount in payments:
                Payment.objects.create(invoice=invoice, status=payment_status, amount=amount)
            if return_fee:
                InvoiceLineItem.objects.create(invoice=invoice, price_rate=return_fee_rate)
            return invoice

        # Dues factures impagades (una amb dos pagaments), una de pagada i una de recàrrec per devolució.
        invoice_with_payments((expired, 10), (expired, 5))
        invoice_with_payments((expired, 20))
        invoice_with_payments((paid, 30))
        invoice_with_payments((expired, 3), return_fee=True)

    def test_unpaid_invoices_exclude_paid_and_return_fee_invoices(self):
        from claimrequest.utils.claim_contract_export_service import unpaid_invoices_count_by_contract_id

        self.assertEqual(unpaid_invoices_count_by_contract_id([self.contract.id]), {self.contract.id: 2})

    def test_unpaid_invoice_with_expired_and_paid_payments_is_counted_once(self):
        from billing.models import Invoice, Payment, PaymentStatus
        from claimrequest.utils.claim_contract_export_service import unpaid_invoices_count_by_contract_id

        invoice = Invoice.objects.create(contract=self.contract)
        for token, amount in (('-1', 10), ('-1', 5), ('0', 20)):
            Payment.objects.create(
                invoice=invoice, status=PaymentStatus.objects.get(token=token), amount=amount,
            )

        self.assertEqual(unpaid_invoices_count_by_contract_id([self.contract.id]), {self.contract.id: 3})

    def test_exports_in_the_same_second_keep_separate_files_and_contents(self):
        from io import BytesIO
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from django.utils import timezone
        from openpyxl import load_workbook

        from claimrequest.tasks import export_claim_contracts_task
        from documentmanager.models import Document

        now = timezone.now()
        with TemporaryDirectory() as storage_path, self.settings(
            DOCUMENT_STORAGE_PATH=storage_path, DOCUMENT_MANAGER_SERVICES={'claimrequest': 'hdd'},
        ), patch('claimrequest.tasks.timezone.now', return_value=now), patch(
            # Dues tasques poden llegir la mateixa versió abans de desar cap document.
            'documentmanager.utils.main_utils.get_next_version', return_value=1,
        ):
            first = export_claim_contracts_task([self.contract.id])
            second = export_claim_contracts_task([])
            self.assertEqual(first['status'], 'success', first)
            self.assertEqual(second['status'], 'success', second)

            first_document = Document.objects.get(pk=first['document_id'])
            second_document = Document.objects.get(pk=second['document_id'])
            self.assertNotEqual(first['document_name'], second['document_name'])
            self.assertNotEqual(first_document.location, second_document.location)
            first_rows = list(load_workbook(BytesIO(Path(first_document.location).read_bytes())).active.values)
            second_rows = list(load_workbook(BytesIO(Path(second_document.location).read_bytes())).active.values)
            self.assertEqual(first_rows[1][0], self.contract.token)
            self.assertEqual(len(first_rows), 2)
            self.assertEqual(len(second_rows), 1)

    def test_supply_cut_date_only_for_open_cuts(self):
        import datetime
        from django.utils import timezone
        from claimrequest.utils.claim_contract_export_service import claim_contracts_export_queryset, _supply_cut_date
        from service.models import SupplyCut, SupplyCutStatus

        # Catàlegs sembrats per migracions: reutilitzar, no duplicar.
        finished = SupplyCutStatus.objects.get_or_create(token='2', defaults={'name': 'Acabat'})[0]
        planned = SupplyCutStatus.objects.get_or_create(token='0', defaults={'name': 'Planificat'})[0]
        closed_cut = SupplyCut.objects.create(
            status=finished, date_start=timezone.make_aware(datetime.datetime(2026, 1, 10, 9)),
        )
        closed_cut.supply_points.add(self.supply_point)

        contract = claim_contracts_export_queryset().get(id=self.contract.id)
        self.assertEqual(_supply_cut_date(contract), '')

        planned_cut = SupplyCut.objects.create(
            status=planned, date_start=timezone.make_aware(datetime.datetime(2026, 11, 5, 9)),
        )
        planned_cut.supply_points.add(self.supply_point)

        contract = claim_contracts_export_queryset().get(id=self.contract.id)
        self.assertEqual(_supply_cut_date(contract), '05/11/2026')

    def test_export_endpoint_queues_download_job(self):
        from documentmanager.models import ExportJob
        from claimrequest.models import ClaimRequest, ClaimRequestPayment

        claim_request = ClaimRequest.objects.create(token='CR-TEST')
        ClaimRequestPayment.objects.create(claim_request=claim_request, contract=self.contract)
        scope = {'claim_request_id': claim_request.id}

        client = APIClient()
        client.force_authenticate(User.objects.create_user('no-perms', 'no-perms@test.local', 'x'))
        url = '/claimrequest/claim-request-manage/contracts-export/'
        self.assertEqual(client.post(url, {'contract_ids': [self.contract.id], **scope}, format='json').status_code, 403)

        client.force_authenticate(User.objects.create_superuser('admin-export', 'admin-export@test.local', 'x'))
        self.assertEqual(client.post(url, {'contract_ids': [], **scope}, format='json').status_code, 400)
        response = client.post(url, {'contract_ids': [self.contract.id, self.contract.id], **scope}, format='json')
        self.assertEqual(response.status_code, 202)
        job = ExportJob.objects.get(id=response.data['export_job_id'])
        self.assertEqual(job.kind, 'claim_contracts')
        self.assertEqual(job.params, {'total': 1})

    def test_export_endpoint_rejects_contracts_outside_scope(self):
        import json
        from django_celery_results.models import TaskResult
        from claimrequest.models import ClaimRequest
        from contract.models import Contract

        other_contract = Contract.objects.create(token='C-OTHER')
        client = APIClient()
        client.force_authenticate(User.objects.create_superuser('admin-scope', 'admin-scope@test.local', 'x'))
        url = '/claimrequest/claim-request-manage/contracts-export/'

        # Sense abast, o amb tots dos alhora, no s'accepta.
        self.assertEqual(client.post(url, {'contract_ids': [self.contract.id]}, format='json').status_code, 400)

        # Gestió creada: només els seus contractes.
        claim_request = ClaimRequest.objects.create(token='CR-SCOPE')
        response = client.post(url, {'contract_ids': [other_contract.id], 'claim_request_id': claim_request.id}, format='json')
        self.assertEqual(response.status_code, 403)

        # En crear la gestió: només els contractes que ha retornat la tasca de filtratge.
        TaskResult.objects.create(
            task_id='filter-task-test', status='SUCCESS', content_type='application/json', content_encoding='utf-8',
            result=json.dumps({'contracts': [{'id': self.contract.id}]}),
        )
        scope = {'filter_task_id': 'filter-task-test'}
        self.assertEqual(client.post(url, {'contract_ids': [self.contract.id, other_contract.id], **scope}, format='json').status_code, 403)
        self.assertEqual(client.post(url, {'contract_ids': [self.contract.id], **scope}, format='json').status_code, 202)
        self.assertEqual(client.post(url, {'contract_ids': [self.contract.id], 'filter_task_id': 'unknown'}, format='json').status_code, 400)

    # Full de factures: abast calculat al servidor i contingut.

    def expired_payments(self):
        from billing.models import Payment

        return list(Payment.objects.filter(invoice__contract=self.contract, status__token='-1').order_by('id'))

    def test_invoice_pending_amount_uses_current_payment_status(self):
        from decimal import Decimal

        from billing.models import Payment, PaymentStatus
        from claimrequest.utils.claim_contract_export_service import (
            claim_invoices_export_columns, claim_invoices_export_rows,
        )

        payment = self.expired_payments()[0]
        selected_payments = [[self.contract.id, payment.id, False]]
        columns = {key: value for key, _, value in claim_invoices_export_columns()}
        for token in ('0', '5', '-4', '-6', '-7', '-99', None, '1', '2', '-1', '-2', '-3', '-5'):
            with self.subTest(status=token):
                status = PaymentStatus.objects.get_or_create(token=token, defaults={'name': token})[0] if token else None
                # L'estat pot canviar després de seleccionar el pagament per reclamar-lo.
                Payment.objects.filter(pk=payment.pk).update(status=status)
                row, = claim_invoices_export_rows(selected_payments)
                expected = Decimal('0') if token in ('0', '5', '-4', '-6', '-7', '-99', None) else payment.amount
                self.assertEqual(columns['pending_amount'](row), expected)
                self.assertEqual(row[1].amount, payment.amount)
                self.assertEqual(row[2], False)

    def test_task_writes_invoice_sheet_ordered_by_invoice_date(self):
        import datetime
        from io import BytesIO
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from openpyxl import load_workbook

        from claimrequest.tasks import export_claim_contracts_task
        from documentmanager.models import Document

        self.contract.holder = Person.objects.create(token='00000000T', name='Titular', surname='Prova')
        self.contract.save()
        # El primer i el tercer pagament vençuts són de factures diferents (10 i 20).
        payments = self.expired_payments()
        first, second = payments[0], payments[2]
        first.invoice.issue_date = datetime.date(2026, 3, 1)
        first.invoice.serie_final = 'F-2'
        first.invoice.save()
        second.invoice.issue_date = datetime.date(2026, 1, 1)
        second.invoice.serie_final = 'F-1'
        second.invoice.save()

        with TemporaryDirectory() as storage_path, self.settings(
            DOCUMENT_STORAGE_PATH=storage_path, DOCUMENT_MANAGER_SERVICES={'claimrequest': 'hdd'},
        ):
            result = export_claim_contracts_task(
                [self.contract.id], [[self.contract.id, first.id, False], [self.contract.id, second.id, True]],
            )
            self.assertEqual(result['status'], 'success', result)
            workbook = load_workbook(BytesIO(Path(Document.objects.get(pk=result['document_id']).location).read_bytes()))

        contract_rows = list(workbook.worksheets[0].values)
        self.assertEqual(contract_rows[1][:3], ('C-TEST', 'Titular Prova', '00000000T'))
        # El deute reclamat només compta el pagament no exclòs; el total, tot el deute del contracte.
        contract_header = contract_rows[0]
        self.assertEqual(contract_rows[1][contract_header.index('Factures reclamades')], 1)
        self.assertEqual(contract_rows[1][contract_header.index('Deute reclamat')], 10)
        self.assertEqual(contract_rows[1][contract_header.index('Factures impagades')], 2)

        invoice_rows = list(workbook.worksheets[1].values)
        header = invoice_rows[0]
        self.assertEqual(len(invoice_rows), 3)
        self.assertEqual([row[header.index('Factura')] for row in invoice_rows[1:]], ['F-1', 'F-2'])
        self.assertEqual(invoice_rows[1][header.index('NIF')], '00000000T')
        self.assertEqual(invoice_rows[1][header.index('Data factura')], '01/01/2026')
        self.assertEqual(invoice_rows[1][header.index('Import pendent')], 20)
        self.assertEqual([row[header.index('Exclosa')] for row in invoice_rows[1:]], ['Sí', 'No'])

    def test_claimed_debt_skips_excluded_and_no_longer_pending_payments(self):
        from decimal import Decimal

        from billing.models import Payment, PaymentStatus
        from claimrequest.utils.claim_contract_export_service import claimed_debt_by_contract_id

        # Dos pagaments de la mateixa factura (10 i 5) i un d'una altra factura (20).
        same_invoice_first, same_invoice_second, other_invoice = self.expired_payments()[:3]
        contract_payments = [
            [self.contract.id, same_invoice_first.id, False],
            [self.contract.id, same_invoice_second.id, False],
            [self.contract.id, other_invoice.id, True],
        ]
        self.assertEqual(
            claimed_debt_by_contract_id(contract_payments),
            ({self.contract.id: 1}, {self.contract.id: Decimal('15')}),
        )

        # Si un pagament es cobra després de reclamar-lo, deixa de comptar.
        Payment.objects.filter(pk=same_invoice_second.pk).update(status=PaymentStatus.objects.get(token='0'))
        self.assertEqual(
            claimed_debt_by_contract_id(contract_payments),
            ({self.contract.id: 1}, {self.contract.id: Decimal('10')}),
        )

        Payment.objects.filter(pk=same_invoice_first.pk).update(status=PaymentStatus.objects.get(token='0'))
        self.assertEqual(claimed_debt_by_contract_id(contract_payments), ({}, {}))

        # Un import negatiu no resta deute ni fa comptar la factura.
        Payment.objects.filter(pk=same_invoice_first.pk).update(
            status=PaymentStatus.objects.get(token='-1'), amount=-5,
        )
        self.assertEqual(claimed_debt_by_contract_id(contract_payments), ({}, {}))

    def test_task_error_does_not_expose_exception_details(self):
        from unittest.mock import patch

        from claimrequest.tasks import export_claim_contracts_task

        with patch(
            'claimrequest.utils.claim_contract_export_service.claim_contracts_export_queryset',
            side_effect=RuntimeError('detall intern'),
        ), self.assertLogs('claimrequest.tasks', level='ERROR'):
            result = export_claim_contracts_task([self.contract.id])

        self.assertEqual(result['status'], 'error')
        self.assertNotIn('detall intern', result['message'])

    def post_export(self, data):
        from unittest.mock import patch

        client = APIClient()
        client.force_authenticate(User.objects.create_superuser('admin-invoices', 'admin-invoices@test.local', 'x'))
        with patch('claimrequest.views.claim_contracts_export_view.enqueue_export') as enqueue:
            enqueue.return_value = SimpleNamespace(task_id='t', id=1, name='export')
            response = client.post('/claimrequest/claim-request-manage/contracts-export/', data, format='json')
        self.assertEqual(response.status_code, 202, response.data)
        return enqueue.call_args.kwargs['args']

    def test_claim_scope_marks_excluded_payments(self):
        from claimrequest.models import ClaimRequest, ClaimRequestPayment

        claim_request = ClaimRequest.objects.create(token='CR-INVOICES')
        included, excluded = self.expired_payments()[:2]
        ClaimRequestPayment.objects.create(claim_request=claim_request, contract=self.contract, payment=included)
        ClaimRequestPayment.objects.create(
            claim_request=claim_request, contract=self.contract, payment=excluded, is_excluded=True,
        )

        args = self.post_export({'contract_ids': [self.contract.id], 'claim_request_id': claim_request.id})
        self.assertEqual(args, [[self.contract.id], [
            [self.contract.id, included.id, False], [self.contract.id, excluded.id, True],
        ]])

    def test_filter_scope_uses_task_payments_and_marks_removed_ones(self):
        import json
        from django_celery_results.models import TaskResult

        kept, removed = self.expired_payments()[:2]
        TaskResult.objects.create(
            task_id='filter-task-invoices', status='SUCCESS', content_type='application/json',
            content_encoding='utf-8',
            result=json.dumps({'contracts': [{'id': self.contract.id, 'payments': [{'id': kept.id}, {'id': removed.id}]}]}),
        )

        args = self.post_export({
            'contract_ids': [self.contract.id], 'filter_task_id': 'filter-task-invoices',
            'exclude_payment_ids': [removed.id],
        })
        self.assertEqual(args, [[self.contract.id], [
            [self.contract.id, kept.id, False], [self.contract.id, removed.id, True],
        ]])


class ClaimLetterAddressTests(TestCase):
    """Adreça postal de les cartes de reclamació: mai la de subministrament."""

    def setUp(self):
        from coredata.models import Address, PersonAddress

        # El signal de contracte el llegeix en desar.
        ConfigProject.objects.get_or_create(token='contract_terminated_status', defaults={'value': '99'})
        self.holder = Person.objects.create(name='Titular')
        supply_address = Address.objects.create(city_name='Subministrament')
        self.supply_point = SupplyPoint.objects.create(token='SP-LETTER', address=supply_address)
        # L'adreça més antiga del titular és la de subministrament, com passa amb
        # les dades importades: abans era la que sortia a la carta.
        self.supply_person_address = PersonAddress.objects.create(person=self.holder, address=supply_address)
        self.contact_address = PersonAddress.objects.create(
            person=self.holder, address=Address.objects.create(city_name='Postal'), is_billing=False
        )
        self.billing_address = PersonAddress.objects.create(
            person=self.holder, address=Address.objects.create(city_name='Facturacio')
        )
        self.contract = Contract.objects.create(
            token='C-LETTER',
            holder=self.holder,
            supply_point_default=self.supply_point,
            address_contact=self.contact_address,
            address_billing=self.billing_address,
        )

    def test_uses_contract_contact_address(self):
        from claimrequest.utils.claim_request_service import claim_letter_address

        self.assertEqual(claim_letter_address(self.contract), self.contact_address.address)

    def test_falls_back_to_contract_billing_address(self):
        from claimrequest.utils.claim_request_service import claim_letter_address

        self.contract.address_contact = None
        self.assertEqual(claim_letter_address(self.contract), self.billing_address.address)

    def test_inactive_contact_address_is_skipped(self):
        from claimrequest.utils.claim_request_service import claim_letter_address

        self.contact_address.is_active = False
        self.contact_address.save()
        self.contract.refresh_from_db()
        self.assertEqual(claim_letter_address(self.contract), self.billing_address.address)

    def test_falls_back_to_active_holder_address(self):
        from claimrequest.utils.claim_request_service import claim_letter_address

        self.contract.address_contact = None
        self.contract.address_billing = None
        self.assertTrue(self.supply_person_address.is_active)
        self.assertEqual(claim_letter_address(self.contract), self.billing_address.address)

    def test_holder_fallback_skips_supply_address_without_billing_addresses(self):
        from claimrequest.utils.claim_request_service import claim_letter_address

        self.contract.address_contact = None
        self.contract.address_billing = None
        self.billing_address.is_active = False
        self.billing_address.save()
        self.supply_person_address.is_billing = False
        self.supply_person_address.save()
        self.assertEqual(claim_letter_address(self.contract), self.contact_address.address)

    def test_holder_fallback_returns_none_when_only_supply_address_remains(self):
        from claimrequest.utils.claim_request_service import claim_letter_address

        self.contract.address_contact = None
        self.contract.address_billing = None
        self.contact_address.is_active = False
        self.contact_address.save()
        self.billing_address.is_active = False
        self.billing_address.save()
        self.assertIsNone(claim_letter_address(self.contract))

    def test_holder_fallback_without_supply_address(self):
        from claimrequest.utils.claim_request_service import claim_letter_address

        self.contract.address_contact = None
        self.contract.address_billing = None
        for supply_point in (None, SupplyPoint.objects.create(token='SP-NO-ADDRESS')):
            with self.subTest(supply_point=supply_point):
                self.contract.supply_point_default = supply_point
                self.assertEqual(claim_letter_address(self.contract), self.supply_person_address.address)


class ClaimRequestTotalInvoicesTests(TestCase):
    """«Total factura» del detall: factures diferents dels pagaments no exclosos, com l'import."""

    def setUp(self):
        from billing.models import Invoice, Payment, PaymentStatus
        from claimrequest.models import ClaimRequest, ClaimRequestPayment

        # Els signals de contracte, factura i pagament llegeixen aquests valors en desar.
        for token, value in (
            ('contract_terminated_status', '99'),
            ('payment_status_paid_token', '0'),
            ('payment_status_expired_token', '-1'),
            ('payment_status_returned_token', '-2'),
            ('payment_status_cancelled_token', '-4'),
            ('invoice_status_paid_token', 'PAID'),
            ('invoice_status_cancelled_token', 'CANCELLED'),
            # Els llegeix el detall de la gestió
            ('order_type_remove_meter_token', 'remove_meter'),
            ('order_type_supply_cut_token', 'cut_supply'),
            ('vulnerability_request_status_pending_token', 'pending'),
            ('vulnerability_request_status_accepted_token', 'accepted'),
        ):
            ConfigProject.objects.get_or_create(token=token, defaults={'value': value})

        contract = Contract.objects.create(token='C-CLAIM', supply_point_default=SupplyPoint.objects.create(token='SP-CLAIM'))
        expired = PaymentStatus.objects.get_or_create(token='-1', defaults={'name': 'Vençut'})[0]
        self.claim = ClaimRequest.objects.create(token='CR-TEST')

        def add_payment(invoice, amount, is_excluded=False):
            payment = Payment.objects.create(invoice=invoice, status=expired, amount=amount)
            ClaimRequestPayment.objects.create(
                claim_request=self.claim, payment=payment, contract=contract, is_excluded=is_excluded,
            )

        # Una factura amb dos pagaments (compta un cop), una amb un pagament i una d'exclosa.
        two_payments = Invoice.objects.create(contract=contract)
        add_payment(two_payments, 10)
        add_payment(two_payments, 5)
        add_payment(Invoice.objects.create(contract=contract), 20)
        add_payment(Invoice.objects.create(contract=contract), 40, is_excluded=True)

        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_superuser('admin-claim', 'admin@test.local', 'x'))

    def test_detail_counts_invoices_of_not_excluded_payments(self):
        response = self.client.get(f'/claimrequest/claim-request/{self.claim.id}/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['total_invoices'], 2)
        self.assertEqual(response.data['amount'], 35)


class ClaimExcelAddressAndVariablesTests(TestCase):
    """Excel de la gestió d'impagats: adreça en columnes, sense el tipus de via,
    i les variables vigents del contracte."""

    def setUp(self):
        from coredata.models import Address, City, Street, StreetNumber, StreetType

        ConfigProject.objects.get_or_create(token='contract_terminated_status', defaults={'value': '99'})
        street_type = StreetType.objects.create(name='Carrer', abbreviation='C')
        self.city = City.objects.create(token='MUN-PROVA', name='Municipi Prova')
        street = Street.objects.create(type=street_type, name='Major', city=self.city)
        self.address = Address.objects.create(
            street=street,
            street_number=StreetNumber.objects.create(street=street, number=12),
            city=self.city,
            floor='2',
            door='1',
        )
        supply_point = SupplyPoint.objects.create(token='SP-EXCEL', address=self.address)
        self.contract = Contract.objects.create(token='C-EXCEL', supply_point_default=supply_point)

    def test_address_split_without_street_type(self):
        from claimrequest.views.claim_request_excel_generate_view import split_supply_address

        self.assertEqual(
            split_supply_address(self.address),
            {'street': 'Major', 'number': '12', 'floor_door': '2-1', 'city': 'Municipi Prova'},
        )

    def test_address_split_with_secondary_name_and_without_address(self):
        from claimrequest.views.claim_request_excel_generate_view import split_supply_address

        self.address.street.name_2 = 'Segon'
        self.assertEqual(split_supply_address(self.address)['street'], 'Major / Segon')
        self.assertEqual(
            split_supply_address(None), {'street': '', 'number': '', 'floor_door': '', 'city': ''}
        )

    def test_variables_only_active_current_and_meaningful(self):
        from datetime import date

        from claimrequest.views.claim_request_excel_generate_view import contract_variables_by_contract
        from contract.models import Variable, VariableType

        flag = VariableType.objects.create(token='FLAG', data_type='bool')
        text = VariableType.objects.create(token='TEXT', data_type='char')
        numeric = VariableType.objects.create(token='NUM', data_type='int')
        inactive_type = VariableType.objects.create(token='OLD', data_type='bool', is_active=False)
        inactive_text = VariableType.objects.create(token='CARD', data_type='char', is_active=False)
        today = date(2026, 6, 1)

        Variable.objects.create(contract=self.contract, type=flag, value='true')
        Variable.objects.create(contract=self.contract, type=text, value='SI', start_at=date(2026, 1, 1))
        Variable.objects.create(contract=self.contract, type=numeric, value='90')
        Variable.objects.create(contract=self.contract, type=inactive_type, value='true')
        Variable.objects.create(contract=self.contract, type=inactive_text, value='ABC 01/01/2026')
        Variable.objects.create(contract=self.contract, type=flag, value='true', is_active=False)
        Variable.objects.create(contract=self.contract, type=text, value='OLD', end_at=date(2026, 5, 31))
        Variable.objects.create(contract=self.contract, type=text, value='NEXT', start_at=date(2026, 6, 2))

        result = contract_variables_by_contract([self.contract.id], today=today)
        # Les variables actives d'un tipus desactivat també surten
        self.assertEqual(
            set(result[self.contract.id].split(', ')), {'FLAG', 'TEXT: SI', 'OLD', 'CARD: ABC 01/01/2026'}
        )

    def test_address_text_is_neutralized_for_spreadsheets(self):
        from claimrequest.views.claim_request_excel_generate_view import neutralize_formula

        self.assertEqual(neutralize_formula('=SUM(A1)'), "'=SUM(A1)")
        self.assertEqual(neutralize_formula('@cmd'), "'@cmd")
        self.assertEqual(neutralize_formula('-1'), '-1')
        self.assertEqual(neutralize_formula('Major'), 'Major')
        self.assertEqual(neutralize_formula(''), '')

    def test_false_flag_is_not_listed(self):
        from claimrequest.views.claim_request_excel_generate_view import contract_variables_by_contract
        from contract.models import Variable, VariableType

        flag = VariableType.objects.create(token='FLAG', data_type='bool')
        Variable.objects.create(contract=self.contract, type=flag, value='false')
        self.assertEqual(contract_variables_by_contract([self.contract.id]), {})


class ExcludeContractsFromClaimTests(TestCase):
    """Excloure d'una gestió d'impagats un contracte, una llista de contractes o titulars sencers."""

    URL = '/claimrequest/claim-request-manage/exclude-contract/'

    def setUp(self):
        from billing.models import Invoice, Payment, PaymentStatus
        from claimrequest.models import ClaimRequest, ClaimRequestPayment, ClaimRequestStatus

        for token, value in (
            ('contract_terminated_status', '99'),
            ('payment_status_paid_token', '0'),
            ('payment_status_expired_token', '-1'),
            ('payment_status_returned_token', '-2'),
            ('payment_status_cancelled_token', '-4'),
            ('invoice_status_paid_token', 'PAID'),
            ('invoice_status_cancelled_token', 'CANCELLED'),
            ('claim_request_status_finalized_token', 'finalized'),
            ('claim_request_status_cancelled_token', 'cancelled'),
        ):
            ConfigProject.objects.get_or_create(token=token, defaults={'value': value})

        self.status_open = ClaimRequestStatus.objects.create(token='open', name='Oberta')
        self.status_finalized = ClaimRequestStatus.objects.create(token='finalized', name='Finalitzada')
        self.claim = ClaimRequest.objects.create(token='CR-EXCL', status=self.status_open)
        expired = PaymentStatus.objects.get_or_create(token='-1', defaults={'name': 'Vençut'})[0]

        self.holder_a = Person.objects.create(token='P-A', name='A')
        self.holder_b = Person.objects.create(token='P-B', name='B')
        self.contracts = {}
        for token, holder in (('C-A1', self.holder_a), ('C-A2', self.holder_a), ('C-B1', self.holder_b)):
            contract = Contract.objects.create(
                token=token, holder=holder, supply_point_default=SupplyPoint.objects.create(token=f'SP-{token}'),
            )
            self.contracts[token] = contract
            for amount in (10, 20):
                payment = Payment.objects.create(
                    invoice=Invoice.objects.create(contract=contract), status=expired, amount=amount,
                )
                ClaimRequestPayment.objects.create(claim_request=self.claim, payment=payment, contract=contract)

        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_superuser('admin-excl', 'admin@test.local', 'x'))

    def excluded_tokens(self):
        from claimrequest.models import ClaimRequestPayment
        return set(ClaimRequestPayment.objects.filter(
            claim_request=self.claim, is_excluded=True,
        ).values_list('contract__token', flat=True))

    def logged_tokens(self):
        from logger.models import LogClaimRequestContractChange
        return sorted(LogClaimRequestContractChange.objects.filter(
            object=self.claim,
        ).values_list('deleted_contract__token', flat=True))

    def test_single_contract_still_works(self):
        response = self.client.post(self.URL, {
            'request_id': self.claim.id, 'contract_id': self.contracts['C-A1'].id,
        }, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['updated_count'], 2)
        self.assertEqual(self.excluded_tokens(), {'C-A1'})
        self.assertEqual(self.logged_tokens(), ['C-A1'])

    def test_holder_excludes_all_his_contracts(self):
        response = self.client.post(self.URL, {
            'request_id': self.claim.id, 'holder_ids': [self.holder_a.id],
        }, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['changed_contracts'], 2)
        self.assertEqual(self.excluded_tokens(), {'C-A1', 'C-A2'})
        self.assertEqual(self.logged_tokens(), ['C-A1', 'C-A2'])

    def test_contract_list_skips_already_excluded(self):
        self.client.post(self.URL, {'request_id': self.claim.id, 'contract_id': self.contracts['C-A1'].id}, format='json')

        response = self.client.post(self.URL, {
            'request_id': self.claim.id,
            'contract_ids': [self.contracts['C-A1'].id, self.contracts['C-B1'].id],
        }, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['changed_contracts'], 1)
        self.assertEqual(self.excluded_tokens(), {'C-A1', 'C-B1'})
        self.assertEqual(self.logged_tokens(), ['C-A1', 'C-B1'])

    def test_unknown_contract_or_holder_excludes_nothing(self):
        outside = Contract.objects.create(token='C-OUT', supply_point_default=SupplyPoint.objects.create(token='SP-OUT'))
        outside_holder = Person.objects.create(token='P-OUT', name='Out')
        for data in (
            {'contract_ids': [self.contracts['C-A1'].id, outside.id]},
            {'holder_ids': [self.holder_a.id, outside_holder.id]},
            {},
        ):
            with self.subTest(data=data):
                response = self.client.post(self.URL, {'request_id': self.claim.id, **data}, format='json')
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.excluded_tokens(), set())

    def test_excluding_everything_finalizes_the_claim(self):
        response = self.client.post(self.URL, {
            'request_id': self.claim.id, 'holder_ids': [self.holder_a.id, self.holder_b.id],
        }, format='json')

        self.assertEqual(response.status_code, 200)
        self.claim.refresh_from_db()
        self.assertEqual(self.claim.status, self.status_finalized)

    def test_excluding_everything_logs_the_status_change(self):
        from logger.models import LogClaimRequestContractChange
        self.client.post(self.URL, {
            'request_id': self.claim.id, 'holder_ids': [self.holder_a.id, self.holder_b.id],
        }, format='json')

        log = LogClaimRequestContractChange.objects.get(object=self.claim, current_status__isnull=False)
        self.assertEqual((log.previous_status, log.current_status), (self.status_open, self.status_finalized))

    def test_include_holder_again(self):
        from logger.models import LogClaimRequestContractChange
        self.client.post(self.URL, {'request_id': self.claim.id, 'holder_ids': [self.holder_a.id]}, format='json')

        response = self.client.post(self.URL, {
            'request_id': self.claim.id, 'holder_ids': [self.holder_a.id], 'include': True,
        }, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['changed_contracts'], 2)
        self.assertEqual(self.excluded_tokens(), set())
        self.assertEqual(sorted(LogClaimRequestContractChange.objects.filter(
            object=self.claim, included_contract__isnull=False,
        ).values_list('included_contract__token', flat=True)), ['C-A1', 'C-A2'])

    def test_include_keeps_paid_payments_excluded(self):
        from claimrequest.models import ClaimRequestPayment
        contract = self.contracts['C-B1']
        self.client.post(self.URL, {'request_id': self.claim.id, 'contract_id': contract.id}, format='json')
        paid = ClaimRequestPayment.objects.filter(claim_request=self.claim, contract=contract).first()
        ClaimRequestPayment.objects.filter(id=paid.id).update(is_paid=True)

        response = self.client.post(self.URL, {
            'request_id': self.claim.id, 'contract_ids': [contract.id], 'include': True,
        }, format='json')

        self.assertEqual(response.data['updated_count'], 1)
        self.assertEqual(set(ClaimRequestPayment.objects.filter(
            claim_request=self.claim, is_excluded=True,
        ).values_list('id', flat=True)), {paid.id})

    def test_exclude_refused_on_finalized_claim(self):
        self.claim.status = self.status_finalized
        self.claim.save()

        response = self.client.post(self.URL, {
            'request_id': self.claim.id, 'contract_id': self.contracts['C-A1'].id,
        }, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.excluded_tokens(), set())

    def test_include_refused_on_finalized_claim(self):
        self.client.post(self.URL, {
            'request_id': self.claim.id, 'holder_ids': [self.holder_a.id, self.holder_b.id],
        }, format='json')

        response = self.client.post(self.URL, {
            'request_id': self.claim.id, 'holder_ids': [self.holder_a.id], 'include': True,
        }, format='json')

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.excluded_tokens(), {'C-A1', 'C-A2', 'C-B1'})

    def test_requires_change_permission(self):
        client = APIClient()
        client.force_authenticate(User.objects.create_user('sense-permis', 'user@test.local', 'x'))

        response = client.post(self.URL, {
            'request_id': self.claim.id, 'contract_id': self.contracts['C-A1'].id,
        }, format='json')

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.excluded_tokens(), set())

    def test_contract_list_returns_holder_id(self):
        response = self.client.get(f'/claimrequest/claim-request-contracts/{self.claim.id}/')

        self.assertEqual(response.status_code, 200)
        holders = {row['token']: row['holder_id'] for row in response.data['results']}
        self.assertEqual(holders['C-A2'], self.holder_a.id)


class ReadContractTokensTests(SimpleTestCase):
  """ Lectura del fitxer de contractes de la sol·licitud de reclamació (CSV amb diversos separadors i xlsx). """

  TOKENS = ['CT-0001', 'CT-0002', 'CT-0003']

  def _csv(self, delimiter, encoding='utf-8-sig', name='contractes.csv', header='Contracte', extra='Titular'):
    lines = [f'{extra}{delimiter}{header}'] + [f'Joan Pèrez{delimiter}{token}' for token in self.TOKENS]
    lines.insert(2, '')
    return SimpleUploadedFile(name, '\n'.join(lines).encode(encoding))

  def _xlsx(self, name='contractes.xlsx'):
    import io
    from openpyxl import Workbook
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(['Titular', ' contracte '])
    for token in self.TOKENS:
      sheet.append(['Joan Pèrez', token])
    sheet.append(['Sense contracte', None])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return SimpleUploadedFile(name, buffer.getvalue())

  def test_csv_semicolon(self):
    self.assertEqual(_read_contract_tokens(self._csv(';')), self.TOKENS)

  def test_csv_comma(self):
    self.assertEqual(_read_contract_tokens(self._csv(',')), self.TOKENS)

  def test_csv_tab(self):
    self.assertEqual(_read_contract_tokens(self._csv('\t')), self.TOKENS)

  def test_csv_cp1252_with_accents(self):
    self.assertEqual(_read_contract_tokens(self._csv(';', encoding='cp1252')), self.TOKENS)

  def test_csv_single_column(self):
    file = SimpleUploadedFile('c.csv', ('Contracte\n' + '\n'.join(self.TOKENS)).encode())
    self.assertEqual(_read_contract_tokens(file), self.TOKENS)

  def test_xlsx(self):
    self.assertEqual(_read_contract_tokens(self._xlsx()), self.TOKENS)

  def test_xlsx_detected_by_content_without_extension(self):
    self.assertEqual(_read_contract_tokens(self._xlsx(name='contractes.dat')), self.TOKENS)

  def test_missing_header_raises_validation_error(self):
    with self.assertRaises(DRFValidationError):
      _read_contract_tokens(self._csv(';', header='Altre'))

  def test_xlsx_missing_header_raises_validation_error(self):
    import io
    from openpyxl import Workbook
    workbook = Workbook()
    workbook.active.append(['Altre'])
    buffer = io.BytesIO()
    workbook.save(buffer)
    with self.assertRaises(DRFValidationError):
      _read_contract_tokens(SimpleUploadedFile('c.xlsx', buffer.getvalue()))

  def test_corrupt_xlsx_raises_validation_error(self):
    with self.assertRaises(DRFValidationError):
      _read_contract_tokens(SimpleUploadedFile('c.xlsx', b'no es un xlsx'))


class ReadContractTokensEdgeCaseTests(SimpleTestCase):
  def _xlsx_with_uncached_formula(self):
    import io
    from openpyxl import Workbook
    workbook = Workbook()
    for value in ('Contracte', 'CT-0001', '=A2'):
      workbook.active.append([value])
    # El projecte desa com a text els valors que comencen per «=»: cal forçar el tipus fórmula
    workbook.active['A3'].data_type = 'f'
    buffer = io.BytesIO()
    workbook.save(buffer)
    return SimpleUploadedFile('c.xlsx', buffer.getvalue())

  def test_xlsx_formula_without_cached_value_raises(self):
    with self.assertRaises(DRFValidationError):
      _read_contract_tokens(self._xlsx_with_uncached_formula())

  def test_csv_oversized_field_raises(self):
    file = SimpleUploadedFile('c.csv', b'Contracte;Nota\nCT-0001;' + b'x' * 200000 + b'\n')
    with self.assertRaises(DRFValidationError):
      _read_contract_tokens(file)

  def test_header_in_other_interface_languages(self):
    for header in ('Contracte', 'Contrato', 'Contract'):
      file = SimpleUploadedFile('c.csv', f'{header}\nCT-0001\n'.encode())
      self.assertEqual(_read_contract_tokens(file), ['CT-0001'])

  def test_exact_header_has_priority(self):
    file = SimpleUploadedFile('c.csv', b'contracte;Contracte\nA;B\n')
    self.assertEqual(_read_contract_tokens(file), ['B'])


class GetContractsClaimRequestFileTests(TestCase):
  def setUp(self):
    self.user = User.objects.create_superuser('claim_file_user', 'claim_file@example.com', 'x')
    self.client = APIClient()
    self.client.force_authenticate(self.user)

  def test_file_without_contract_column_returns_400(self):
    file = SimpleUploadedFile('c.csv', b'Altre;Valor\n1;2\n')
    response = self.client.post(
      '/claimrequest/claim-request/get-contracts-claim-request/',
      {'claim_request_id': 1, 'file': file},
      format='multipart',
    )
    self.assertEqual(response.status_code, 400)
