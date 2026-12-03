import shutil
import tempfile
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from billing.models import Reading, ReadingAlert, ReadingBatch, ReadingBatchStatus, ReadingDocument
from billing.tasks import _process_reading_document_file
from contract.models import Contract, ContractStatus
from coredata.models import ConfigProject
from service.models import (
    Company, Meter, MeterStatus, Property, Route, RoutePosition, SupplyPoint, SupplyPointStatus,
)
from service.services.meter_change_service import METER_CHANGE_ORIGIN, MeterChangeService

MEDIA_ROOT = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA_ROOT)
class PendingBatchFromOtherSourcesTests(TestCase):
    """
    Les lectures d'un fitxer i les del comptador nou d'un canvi de comptador es lliguen
    al lot obert de lectura manual, perquè a l'operari no li surtin pendents a l'app.
    """

    @classmethod
    def setUpTestData(cls):
        for config_token, value in (
            ('contract_active_token', 'ACTIVE'),
            ('contract_terminated_status', 'TERMINATED'),
            ('meter_status_active_token', '1'),
            ('meter_status_inactive_token', '-1'),
            ('invoice_type_invoice_token', 'F'),
            ('invoice_status_cancelled_token', 'CANCELLED'),
            ('invoice_status_pending_token', 'PENDING'),
            ('reading_alert_unusual_consumption', 'unusual_consumption'),
            ('reading_alert_negative', 'negative'),
            ('batch_status_finish_token', 'FINISH'),
            ('batch_status_cancel_token', 'CANCEL'),
            ('batch_status_billed_token', 'BILLED'),
            # Els demana el llistat de punts (permisos de la vista del canvi de comptador)
            ('fraud_status_pending_token', 'FRAUD_PENDING'),
            ('fraud_status_active_token', 'FRAUD_ACTIVE'),
            ('fraud_status_resolved_token', 'FRAUD_RESOLVED'),
            ('fraud_status_expired_token', 'FRAUD_EXPIRED'),
        ):
            ConfigProject.objects.update_or_create(token=config_token, defaults={'value': value})
        for token in ('unusual_consumption', 'negative'):
            ReadingAlert.objects.get_or_create(token=token, defaults={'name': token})
        cls.status_open = ReadingBatchStatus.objects.create(token='OPEN', name='Pendent')
        cls.contract_status, _ = ContractStatus.objects.get_or_create(token='ACTIVE', defaults={'name': 'Alta'})
        cls.sp_status, _ = SupplyPointStatus.objects.get_or_create(token='SP_ACTIVE', defaults={'name': 'Actiu'})
        cls.meter_status, _ = MeterStatus.objects.get_or_create(token='1', defaults={'name': 'Actiu'})
        MeterStatus.objects.get_or_create(token='-1', defaults={'name': 'Inactiu'})
        cls.company = Company.objects.create(name='Company lot pendent fonts')
        cls.user = get_user_model().objects.create_superuser(username='lot-pendent-fonts', password='x', email='')

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.today = timezone.now().date()
        self.route = Route.objects.create(name='R-fonts')
        position = RoutePosition.objects.create(route=self.route, position=1)
        prop = Property.objects.create(name='Finca')
        self.meter = Meter.objects.create(code='M-FONTS', status=self.meter_status)
        self.new_meter = Meter.objects.create(code='M-FONTS-NOU', status=self.meter_status)
        # El punt és de la ruta per la seva posició (la finca ja no hi intervé)
        self.supply_point = SupplyPoint.objects.create(
            token='SP-FONTS', meter=self.meter, property=prop, status=self.sp_status,
            route_position=position,
        )
        self.contract = self._contract('C-FONTS')
        Reading.objects.create(
            meter=self.meter, contract=self.contract, supply_point=self.supply_point,
            reading_date=self.today - timedelta(days=60), reading_value=100, calculated_value=0,
        )
        self.batch = ReadingBatch.objects.create(token='LOT', name='Lot', status=self.status_open)
        self.batch.routes.add(self.route)

    def _contract(self, token):
        contract = Contract.objects.create(
            company=self.company, token=token, status=self.contract_status,
            is_active=True, supply_point_default=self.supply_point,
        )
        contract.supply_points.add(self.supply_point)
        return contract

    # Fitxer de lectures

    def _import(self, value, is_control=''):
        lines = [
            "meter,reading_value,reading,reading_date,is_control",
            f"{self.meter.code},{value},{value},{self.today.isoformat()},{is_control}",
        ]
        document = ReadingDocument.objects.create(
            token='DOC-FONTS',
            file=SimpleUploadedFile('lectures.csv', ("\n".join(lines) + "\n").encode('utf-8'), 'text/csv'),
        )
        _process_reading_document_file(document, document.file, document.id)
        return Reading.objects.get(document=document)

    def test_file_reading_of_manual_meter_goes_to_pending_batch(self):
        self.assertEqual(self._import('150').batch, self.batch)

    def test_file_reading_of_telecontrol_meter_is_not_assigned(self):
        Meter.objects.filter(id=self.meter.id).update(has_remote_reading=True)
        self.assertIsNone(self._import('150').batch)

    def test_file_control_reading_is_not_assigned(self):
        self.assertIsNone(self._import('150', 'true').batch)

    # Canvi de comptador

    def _reading_data(self):
        return (
            {'reading_value': 160, 'calculated_value': 60, 'is_close': True, 'leak_value': 0},
            {'reading_value': 0, 'calculated_value': 0, 'is_close': False, 'leak_value': 0},
        )

    def _apply_service(self, change_date):
        previous_data, new_data = self._reading_data()
        MeterChangeService(user=self.user).apply(
            supply_point_id=self.supply_point.id,
            prev_meter_id=self.meter.id,
            new_meter_id=self.new_meter.id,
            origin=METER_CHANGE_ORIGIN,
            change_date=change_date,
            previous_reading_data=previous_data,
            new_reading_data=new_data,
        )

    def _assert_only_new_meter_assigned(self, num_contracts):
        close_readings = Reading.objects.filter(meter=self.meter, is_close=True)
        new_readings = Reading.objects.filter(meter=self.new_meter)
        self.assertEqual(close_readings.count(), num_contracts)
        self.assertEqual(new_readings.count(), num_contracts)
        self.assertFalse(close_readings.filter(batch__isnull=False).exists())
        self.assertEqual(set(new_readings.values_list('batch_id', flat=True)), {self.batch.id})

    def test_meter_change_service_assigns_new_meter_reading_of_every_contract(self):
        self._contract('C-FONTS-2')
        self._apply_service(self.today)
        self._assert_only_new_meter_assigned(2)

    def test_meter_change_before_batch_creation_is_not_assigned(self):
        self._apply_service(self.today - timedelta(days=1))
        self.assertFalse(Reading.objects.filter(batch__isnull=False).exists())

    def test_supply_point_meter_change_assigns_new_meter_reading(self):
        from service.views.supply_point_view import SupplyPointViewSet

        previous_data, new_data = self._reading_data()
        request = APIRequestFactory().post('/service/supply-point/save-meter-change/', {
            'supply_point': self.supply_point.id,
            'prev_meter': self.meter.id,
            'new_meter': self.new_meter.id,
            'origin': METER_CHANGE_ORIGIN,
            'change_date': self.today.isoformat(),
            'previous_reading': previous_data,
            'new_reading': new_data,
        }, format='json')
        force_authenticate(request, user=self.user)
        # La resposta (el punt sencer) no és el que es prova aquí
        with mock.patch('service.views.supply_point_view.SupplyPointSerializer') as serializer:
            serializer.return_value.data = {}
            response = SupplyPointViewSet.as_view({'post': 'save_meter_change'})(request)
        self.assertEqual(response.status_code, 200, getattr(response, 'data', None))
        self._assert_only_new_meter_assigned(1)
