from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from service.models import Cluster, ClusterNozzle, Connection, SupplyPoint, SupplyPointPlacement


class ClusterSeparateSupplyPointsTests(TestCase):
    """Separar punts d'una bateria: surten de la sortida i passen a la ubicació per defecte."""

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_superuser('admin', 'a@a.test', 'x'))

        self.battery_placement = SupplyPointPlacement.objects.create(token='BATERIA', name='Bateria')
        self.default_placement = SupplyPointPlacement.objects.create(token='EXTERIOR', name='Exterior', is_default=True)

        connection = Connection.objects.create(token='C1')
        self.cluster = Cluster.objects.create(token='C1', connection=connection, nb_nozzles=2)
        self.nozzle_1 = ClusterNozzle.objects.create(cluster=self.cluster, token='C1/1', position=1)
        self.nozzle_2 = ClusterNozzle.objects.create(cluster=self.cluster, token='C1/2', position=2)
        self.sp_1 = SupplyPoint.objects.create(token='SP1', connection=connection, cluster_nozzle=self.nozzle_1,
                                               placement=self.battery_placement)
        self.sp_2 = SupplyPoint.objects.create(token='SP2', connection=connection, cluster_nozzle=self.nozzle_2,
                                               placement=self.battery_placement)

    def _separate(self, ids):
        return self.client.put(f'/service/cluster/{self.cluster.id}/separate-supply-points/',
                               {'supply_point_ids': ids}, format='json')

    def test_separa_nomes_els_punts_triats(self):
        response = self._separate([self.sp_1.id])
        self.assertEqual(response.status_code, 200, response.content)
        self.sp_1.refresh_from_db()
        self.sp_2.refresh_from_db()
        self.assertIsNone(self.sp_1.cluster_nozzle_id)
        self.assertEqual(self.sp_1.placement_id, self.default_placement.id)
        self.assertEqual(self.sp_2.cluster_nozzle_id, self.nozzle_2.id)
        self.assertEqual(self.sp_2.placement_id, self.battery_placement.id)

    def test_sense_ubicacio_per_defecte_conserva_la_ubicacio(self):
        self.default_placement.is_default = False
        self.default_placement.save()
        self._separate([self.sp_1.id])
        self.sp_1.refresh_from_db()
        self.assertIsNone(self.sp_1.cluster_nozzle_id)
        self.assertEqual(self.sp_1.placement_id, self.battery_placement.id)

    def test_punt_d_una_altra_bateria_no_se_separa_i_no_canvia_res(self):
        other = ClusterNozzle.objects.create(cluster=Cluster.objects.create(token='C2'), token='C2/1')
        foreign = SupplyPoint.objects.create(token='SP3', cluster_nozzle=other)
        response = self._separate([self.sp_1.id, foreign.id])
        self.assertEqual(response.status_code, 400)
        self.sp_1.refresh_from_db()
        foreign.refresh_from_db()
        self.assertEqual(self.sp_1.cluster_nozzle_id, self.nozzle_1.id)
        self.assertEqual(foreign.cluster_nozzle_id, other.id)

    def test_llista_buida_o_invalida_es_rebutja(self):
        self.assertEqual(self._separate([]).status_code, 400)
        self.assertEqual(self._separate(['x']).status_code, 400)

    def test_eliminar_la_bateria_separa_tots_els_seus_punts(self):
        response = self.client.delete(f'/service/cluster/{self.cluster.id}/')
        self.assertEqual(response.status_code, 204, response.content)
        self.cluster.refresh_from_db()
        self.assertFalse(self.cluster.is_active)
        for sp in (self.sp_1, self.sp_2):
            sp.refresh_from_db()
            self.assertIsNone(sp.cluster_nozzle_id)
            self.assertEqual(sp.placement_id, self.default_placement.id)
