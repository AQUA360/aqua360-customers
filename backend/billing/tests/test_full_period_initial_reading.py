from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from rest_framework.serializers import ValidationError
from rest_framework.test import APIRequestFactory, force_authenticate
from contract.serializers.contract_request_serializer import ContractRequestSaveSerializer
from service.serializers.supply_point_serializer import SupplyPointMinimalSerializer

from billing.models import Invoice, Reading
from billing.tests.test_termination_close_reading import TerminationCloseReadingTestBase
from billing.utils.invoice_service import (
    TerminationCloseReadingMissingError,
    TerminationNothingToBillError,
    invoice_contract_termination_generate,
)
from billing.serializers.reading_serializer import ReadingMinimalSerializer
from billing.utils.request_initial_reading_service import (
    FullPeriodError,
    apply_full_period_option,
    full_period_errors,
    termination_missing_option,
    get_full_period_options,
)
from billing.views.reading_view import ReadingViewSet
from contract.models import ContractRequest, ContractRequestStatus, ContractStatus
from contract.serializers.contract_request_serializer import ContractRequestSaveSerializer
from contract.utils.contract_service import ContractRequestFullPeriodError, contract_create
from coredata.models import ConfigProject

R0_DATE, R1_DATE = date(2025, 12, 16), date(2026, 3, 16)


class FullPeriodInitialReadingTest(TerminationCloseReadingTestBase):
    """R0 (120, facturada) → R1 (130, pendent) és el darrer període del titular anterior."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for token, value in (
            ('supply_point_status_activate_token', 'SP_ACTIVE'),
            ('meter_status_active_token', '1'),
            ('contract_termination_pending_status', 'T_PENDING'),
            ('bail_status_unreturned_token', 'UNRETURNED'),
        ):
            ConfigProject.objects.update_or_create(token=token, defaults={'value': value})
        ContractStatus.objects.filter(pk=cls.active.pk).update(is_default=True)
        cls.user = get_user_model().objects.create_superuser('full-period', 'full-period@example.com', 'x')

    def setUp(self):
        super().setUp()
        self.last = self._reading(self.old, R1_DATE, 130, previous_reading=self.billed)
        Reading.objects.filter(id=self.last.id).update(calculated_value=10)
        status, _ = ContractRequestStatus.objects.get_or_create(token='3', defaults={'name': 'Finalitzada'})
        ContractRequest.objects.filter(id=self.request.id).update(
            status=status, bill_full_period=True, supply_point_default=self.sp, registration_date=date(2026, 4, 1),
        )
        self.request.refresh_from_db()

    def _options(self):
        return get_full_period_options(self.request)[0]['options']

    def _initials(self):
        return list(Reading.objects.filter(contract_request=self.request, is_initial=True))

    def _bill_last(self):
        Invoice.objects.create(contract=self.old, type_final='F').readings.add(self.last)

    def _create_contract(self):
        return contract_create(self.user, self.request.id)

    def _keep_same_code(self):
        ContractRequest.objects.filter(id=self.request.id).update(is_change_of_name=True, keep_same_code=True)

    def _assert_originals_untouched(self):
        self.last.refresh_from_db()
        self.assertEqual(self.last.contract_id, self.old.id)
        self.assertFalse(self.last.is_initial)

    def test_end_copies_the_last_reading_and_leaves_the_consumption_to_the_previous_holder(self):
        apply_full_period_option(self.request, 'end')

        initial, = self._initials()
        self.assertEqual((initial.reading_date, float(initial.reading_value)), (R1_DATE, 130))
        self.assertIsNone(initial.contract)
        self._assert_originals_untouched()

        contract = self._create_contract()

        self._assert_originals_untouched()
        self.assertEqual(list(Reading.objects.filter(contract=contract)), self._initials())

    def test_start_moves_the_period_to_the_new_holder(self):
        apply_full_period_option(self.request, 'start')

        initial, = self._initials()
        self.assertEqual((initial.reading_date, float(initial.reading_value)), (R0_DATE, 120))
        self._assert_originals_untouched()

        contract = self._create_contract()

        self.last.refresh_from_db()
        self.assertEqual(self.last.contract, contract)
        self.assertEqual(self.last.previous_reading_id, initial.id)
        self.assertEqual(float(self.last.calculated_value), 10)
        self.billed.refresh_from_db()
        self.assertEqual(self.billed.contract_id, self.old.id)

    def test_keeping_the_contract_number_does_not_merge_nor_delete_readings(self):
        for option, new_holds_last in (('end', False), ('start', True)):
            with self.subTest(option=option):
                self.setUp()
                self._keep_same_code()
                apply_full_period_option(self.request, option)

                contract = self._create_contract()

                self.last.refresh_from_db()
                self.assertEqual(self.last.contract_id == contract.id, new_holds_last)
                self.assertEqual(len(self._initials()), 1)
                Reading.objects.all().delete()
                self.sp.delete()

    def test_billed_last_reading_only_allows_the_end(self):
        self._bill_last()

        options = self._options()

        self.assertEqual(options['start']['reason'], 'already_billed')
        self.assertTrue(options['end']['available'])
        with self.assertRaises(FullPeriodError):
            apply_full_period_option(self.request, 'start')
        self.assertEqual(self._initials(), [])

    def test_cut_reading_blocks_both_options(self):
        cut = self._reading(self.old, date(2026, 3, 30), 133)
        self.termination.readings.add(cut)

        self.assertEqual({o['reason'] for o in self._options().values()}, {'cut_reading'})

    def test_contract_is_not_created_without_an_option(self):
        with self.assertRaises(ContractRequestFullPeriodError):
            self._create_contract()

        self.assertFalse(self.request.contract.exists())

    def test_contract_is_not_created_if_the_period_is_billed_meanwhile(self):
        apply_full_period_option(self.request, 'start')
        self._bill_last()

        with self.assertRaises(ContractRequestFullPeriodError):
            self._create_contract()

        self._assert_originals_untouched()

    def test_changing_the_option_replaces_the_initial_reading(self):
        apply_full_period_option(self.request, 'start')
        apply_full_period_option(self.request, 'end')

        initial, = self._initials()
        self.assertEqual(float(initial.reading_value), 130)

    def test_unchecking_removes_the_initial_reading_and_the_option(self):
        apply_full_period_option(self.request, 'start')
        self.request.refresh_from_db()
        serializer = ContractRequestSaveSerializer(self.request, data={'bill_full_period': False}, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()

        self.request.refresh_from_db()
        self.assertEqual(self.request.full_period_reading, '')
        self.assertEqual(self._initials(), [])
        self._assert_originals_untouched()

    def test_an_old_transferred_reading_goes_back_to_the_previous_contract(self):
        Reading.objects.filter(id=self.last.id).update(
            contract_request=self.request, is_initial=True, is_active=False,
        )

        apply_full_period_option(self.request, 'end')

        self._assert_originals_untouched()
        self.assertTrue(self.last.is_active)

    def test_the_response_identifies_the_supply_point_of_each_reading(self):
        request = APIRequestFactory().post(
            '/', {'contract_request_id': self.request.id, 'option': 'end', 'reading_ids': [self.last.id]},
            format='json',
        )
        force_authenticate(request, user=self.user)
        # El punt serialitzat mira els fraus, que aquí no estan configurats.
        with patch.object(SupplyPointMinimalSerializer, 'get_current_fraud', return_value=None):
            response = ReadingViewSet.as_view({'post': 'set_request_full_period'})(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item['supply_point_id'] for item in response.data['readings']], [self.sp.id],
        )

    def test_manual_initial_reading_is_rejected(self):
        request = APIRequestFactory().post(
            '/', {'contract_request_id': self.request.id, 'meter_id': self.meter.id, 'reading_value': 1},
            format='json',
        )
        force_authenticate(request, user=self.user)

        response = ReadingViewSet.as_view({'post': 'save_initial_reading'})(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._initials(), [])

    def _generate_termination_budget(self):
        return invoice_contract_termination_generate(None, self.termination.id, None, None, is_budget=True)

    def test_start_has_nothing_to_bill_to_the_previous_holder(self):
        apply_full_period_option(self.request, 'start')

        with self.assertRaises(TerminationNothingToBillError):
            self._generate_termination_budget()

    def test_start_from_the_registration_reading_has_nothing_to_bill_either(self):
        Invoice.objects.filter(readings=self.billed).delete()
        Reading.objects.filter(id=self.billed.id).update(is_initial=True)
        apply_full_period_option(self.request, 'start')

        with self.assertRaises(TerminationNothingToBillError):
            self._generate_termination_budget()

    def test_the_option_cannot_change_with_a_termination_budget(self):
        apply_full_period_option(self.request, 'start')
        Invoice.objects.create(contract=self.old, contract_termination=self.termination)

        with self.assertRaises(FullPeriodError):
            apply_full_period_option(self.request, 'end')

        self.request.refresh_from_db()
        self.assertEqual(self.request.full_period_reading, 'start')

    def test_readings_other_than_the_previewed_ones_are_rejected(self):
        with self.assertRaises(FullPeriodError):
            apply_full_period_option(self.request, 'end', [self.billed.id])

        self.assertEqual(self._initials(), [])

    def test_a_finalized_request_is_not_validated_again(self):
        apply_full_period_option(self.request, 'end')
        self._create_contract()

        self.assertEqual(full_period_errors(self.request), [])

    def test_last_reading_on_update_returns_a_validation_error(self):
        apply_full_period_option(self.request, 'end')
        self.request.refresh_from_db()

        with self.assertRaises(ValidationError):
            ContractRequestSaveSerializer(self.request, data={}).update(self.request, {'last_reading': 140})

    def test_a_budget_is_not_generated_before_choosing_the_option(self):
        self.assertTrue(termination_missing_option(self.termination))

        apply_full_period_option(self.request, 'end')

        self.assertFalse(termination_missing_option(self.termination))

    def test_termination_readings_identify_their_supply_point(self):
        with patch.object(SupplyPointMinimalSerializer, 'get_current_fraud', return_value=None):
            data = ReadingMinimalSerializer(self.last).data

        self.assertEqual(data['supply_point_id'], self.sp.id)
        self.assertEqual(data['meter'], self.meter.id)

    def test_an_ordinary_save_does_not_drop_the_chosen_option(self):
        stale = ContractRequest.objects.get(id=self.request.id)
        apply_full_period_option(self.request, 'end')

        ContractRequestSaveSerializer(stale, data={}).update(stale, {})

        self.request.refresh_from_db()
        self.assertEqual(self.request.full_period_reading, 'end')

    def _termination_readings(self):
        """Lectures que la factura de baixa agafaria per cobrar al titular anterior."""
        chosen = []
        with patch('billing.utils.invoice_service.get_pending_previous_readings',
                   side_effect=lambda reading: chosen.append(reading.id) or []):
            try:
                invoice_contract_termination_generate(None, self.termination.id, None, None, is_budget=True)
            except (TerminationCloseReadingMissingError, TerminationNothingToBillError):
                pass
            except Exception:
                # La resta de la generació necessita tarifes que aquí no hi són.
                pass
        return chosen

    def test_termination_invoice_charges_the_period_to_the_previous_holder_only_with_end(self):
        apply_full_period_option(self.request, 'end')

        self.assertEqual(self._termination_readings(), [self.last.id])

    def test_termination_invoice_does_not_charge_a_period_given_to_the_new_holder(self):
        for initial_r0 in (False, True):
            with self.subTest(initial_r0=initial_r0):
                self.setUp()
                Reading.objects.filter(id=self.billed.id).update(is_initial=initial_r0)
                apply_full_period_option(self.request, 'start')

                self.assertEqual(self._termination_readings(), [])
                self._create_contract()
                self.assertEqual(self._termination_readings(), [])
                Reading.objects.all().delete()
                self.sp.delete()

    def test_an_old_transferred_reading_still_counts_in_the_preview(self):
        Reading.objects.filter(id=self.last.id).update(
            contract_request=self.request, is_initial=True, is_active=False,
        )

        item, = get_full_period_options(self.request)

        self.assertEqual((item['start_reading'].id, item['end_reading'].id), (self.billed.id, self.last.id))
