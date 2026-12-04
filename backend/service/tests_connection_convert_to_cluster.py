from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from coredata.models import Address, ConfigProject
from service.models import (
    ClusterNozzleStatus, ClusterNozzleType, ClusterStatus, Connection, ConnectionInstallationType, SupplyPoint,
    SupplyPointPlacement,
)


class ConnectionConvertToClusterPlacementTests(TestCase):
    """En convertir una escomesa simple a bateria, el punt passa a la ubicació configurada."""

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_superuser('admin', 'a@a.test', 'x'))

        ConnectionInstallationType.objects.create(token='individual', name='Individual', is_default=True)
        ConnectionInstallationType.objects.create(token='cluster', name='Bateria')
        ClusterStatus.objects.create(token='OK', name='Activa', is_default=True)
        ClusterNozzleStatus.objects.create(token='OK', name='Activa', is_default=True)
        ClusterNozzleType.objects.create(token='STD', name='Estàndard', is_default=True)

        self.exterior = SupplyPointPlacement.objects.create(token='EXTERIOR', name='Exterior')
        self.bateria = SupplyPointPlacement.objects.create(token='BATERIA', name='Bateria')

        self.connection = Connection.objects.create(token='C1')
        self.sp = SupplyPoint.objects.create(
            token='SP1', connection=self.connection, placement=self.exterior,
            address=Address.objects.create(postal_code='00000'),
        )

    def _convert(self):
        response = self.client.put(f'/service/connection/{self.connection.id}/convert-to-cluster/', {}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.sp.refresh_from_db()
        self.assertIsNotNone(self.sp.cluster_nozzle_id)

    def test_posa_la_ubicacio_configurada(self):
        ConfigProject.objects.create(token='cluster_supply_point_placement_token', value='BATERIA')
        self._convert()
        self.assertEqual(self.sp.placement_id, self.bateria.id)

    def test_sense_configuracio_conserva_la_ubicacio(self):
        self._convert()
        self.assertEqual(self.sp.placement_id, self.exterior.id)

    def test_configuracio_buida_conserva_la_ubicacio(self):
        ConfigProject.objects.create(token='cluster_supply_point_placement_token', value='')
        self._convert()
        self.assertEqual(self.sp.placement_id, self.exterior.id)

    def test_ubicacio_inexistent_conserva_la_ubicacio(self):
        ConfigProject.objects.create(token='cluster_supply_point_placement_token', value='NO_EXISTEIX')
        self._convert()
        self.assertEqual(self.sp.placement_id, self.exterior.id)
