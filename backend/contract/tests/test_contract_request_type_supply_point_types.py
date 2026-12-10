from django.test import TestCase

from contract.models import ContractRequestType
from contract.serializers.contract_request_type_serializer import ContractRequestTypeSerializer
from service.models import MeterCaliber, SupplyPointType


class ContractRequestTypeSupplyPointTypesTest(TestCase):
    """Tipus de punt del paquet (OV)."""

    def setUp(self):
        self.type_a = SupplyPointType.objects.create(token="TYPE-A", name="A")
        self.type_b = SupplyPointType.objects.create(token="TYPE-B", name="B")

    def test_defaults_to_no_types(self):
        request_type = ContractRequestType.objects.create(token="paquet", name="Paquet")
        self.assertEqual(request_type.supply_point_types.count(), 0)

    def test_creation_accepts_type_ids_and_returns_them(self):
        serializer = ContractRequestTypeSerializer(data={
            "token": "nou",
            "name": "Nou",
            "supply_point_types_ids": [self.type_a.id, self.type_b.id],
        })
        serializer.is_valid(raise_exception=True)
        request_type = serializer.save()

        self.assertEqual(set(request_type.supply_point_types.all()), {self.type_a, self.type_b})
        data = ContractRequestTypeSerializer(request_type).data
        self.assertEqual({item["id"] for item in data["supply_point_types"]}, {self.type_a.id, self.type_b.id})

    def test_unknown_relation_ids_are_a_validation_error(self):
        serializer = ContractRequestTypeSerializer(data={
            "token": "nou",
            "name": "Nou",
            "supply_point_types_ids": [self.type_a.id, 999999],
            "meter_calibers_ids": [999998],
        })

        self.assertFalse(serializer.is_valid())
        self.assertIn("supply_point_types_ids", serializer.errors)
        self.assertIn("meter_calibers_ids", serializer.errors)

    def test_update_replaces_and_clears_the_types(self):
        request_type = ContractRequestType.objects.create(token="paquet", name="Paquet")
        request_type.supply_point_types.set([self.type_a])

        serializer = ContractRequestTypeSerializer(
            request_type, data={"supply_point_types_ids": [self.type_b.id]}, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        self.assertEqual(set(request_type.supply_point_types.all()), {self.type_b})

        serializer = ContractRequestTypeSerializer(request_type, data={"supply_point_types_ids": []}, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        self.assertEqual(request_type.supply_point_types.count(), 0)

    def test_update_without_the_field_keeps_the_types(self):
        request_type = ContractRequestType.objects.create(token="paquet", name="Paquet")
        request_type.supply_point_types.set([self.type_a])

        serializer = ContractRequestTypeSerializer(request_type, data={"has_persons": True}, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()

        self.assertEqual(set(request_type.supply_point_types.all()), {self.type_a})


class ContractRequestTypeMeterCalibersTest(TestCase):
    """Calibres de comptador del paquet (alta d'un punt de baixa a l'OV)."""

    def setUp(self):
        self.caliber_a = MeterCaliber.objects.create(token="CAL-A", name="A")
        self.caliber_b = MeterCaliber.objects.create(token="CAL-B", name="B")

    def _save(self, request_type, data):
        serializer = ContractRequestTypeSerializer(request_type, data=data, partial=True)
        serializer.is_valid(raise_exception=True)
        return serializer.save()

    def test_defaults_to_no_calibers(self):
        request_type = ContractRequestType.objects.create(token="paquet", name="Paquet")
        self.assertEqual(request_type.meter_calibers.count(), 0)

    def test_creation_accepts_caliber_ids_and_returns_them(self):
        serializer = ContractRequestTypeSerializer(data={
            "token": "nou",
            "name": "Nou",
            "meter_calibers_ids": [self.caliber_a.id, self.caliber_b.id],
        })
        serializer.is_valid(raise_exception=True)
        request_type = serializer.save()

        self.assertEqual(set(request_type.meter_calibers.all()), {self.caliber_a, self.caliber_b})
        data = ContractRequestTypeSerializer(request_type).data
        self.assertEqual({item["id"] for item in data["meter_calibers"]}, {self.caliber_a.id, self.caliber_b.id})

    def test_update_replaces_clears_and_keeps_the_calibers(self):
        request_type = ContractRequestType.objects.create(token="paquet", name="Paquet")
        request_type.meter_calibers.set([self.caliber_a])

        self._save(request_type, {"has_persons": True})
        self.assertEqual(set(request_type.meter_calibers.all()), {self.caliber_a})

        self._save(request_type, {"meter_calibers_ids": [self.caliber_b.id]})
        self.assertEqual(set(request_type.meter_calibers.all()), {self.caliber_b})

        self._save(request_type, {"meter_calibers_ids": []})
        self.assertEqual(request_type.meter_calibers.count(), 0)
