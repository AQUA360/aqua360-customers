"""Amb el GMAO actiu, una ordre sense adreça no es crea ni s'hi envia (#3024)."""
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework.exceptions import ValidationError

from coredata.models import Address, City, ConfigProject, Country, Province, Street
from order.models import Order, OrderStatus, OrderType
from order.serializers.order_serializer import OrderSaveSerializer
from order.services.rabbit import publish_order_created
from service.models import ConnectionRequest


class OrderAddressGmaoTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        country = Country.objects.create(name='Espanya', iso_code='ES')
        province = Province.objects.create(name='Barcelona', country=country)
        cls.city = City.objects.create(token='city-3024', name='Municipi', province=province)
        cls.street = Street.objects.create(name='Carrer', city=cls.city)
        cls.address = Address.objects.create(street=cls.street, city=cls.city)
        cls.order_type = OrderType.objects.create(token='T-3024', name='Tipus')
        OrderStatus.objects.create(token='3024-default', name='Per defecte', is_default=True)
        OrderStatus.objects.create(token='3024-sent', name='Enviada')
        ConfigProject.objects.update_or_create(
            token='sent_order_status_token', defaults={'value': '3024-sent'},
        )

    def _save(self, **fields):
        payload = {'token': 'DRAFT-3024', 'type': self.order_type.id}
        payload.update(fields)
        serializer = OrderSaveSerializer(data=payload)
        serializer.is_valid(raise_exception=True)
        return serializer.save()

    @override_settings(RABBITMQ_ENABLED=True)
    def test_without_address_is_rejected_with_gmao(self):
        request = ConnectionRequest.objects.create(token='SOL-3024')
        with self.assertRaises(ValidationError) as ctx:
            self._save(connection_request=request.id)
        self.assertIn('address', ctx.exception.detail)
        self.assertFalse(Order.objects.filter(connection_request=request).exists())

    @override_settings(RABBITMQ_ENABLED=True)
    def test_connection_request_street_is_enough(self):
        request = ConnectionRequest.objects.create(token='SOL-3024', address_street=self.street)
        order = self._save(connection_request=request.id)
        self.assertEqual(order.connection_request_id, request.id)

    @override_settings(RABBITMQ_ENABLED=True)
    def test_with_address_is_created(self):
        order = self._save(address=self.address.id)
        self.assertEqual(order.address_id, self.address.id)

    @override_settings(RABBITMQ_ENABLED=True)
    def test_empty_address_is_rejected(self):
        empty = Address.objects.create()
        with self.assertRaises(ValidationError):
            self._save(address=empty.id)

    @override_settings(RABBITMQ_ENABLED=False)
    def test_without_gmao_address_is_optional(self):
        order = self._save()
        self.assertIsNone(order.address_id)

    def test_publish_skips_order_without_address(self):
        order = Order.objects.create(token='ORD-3024-1', type=self.order_type)
        with patch('order.services.rabbit.publish_event') as publish_event:
            publish_order_created(order)
        publish_event.assert_not_called()

    def test_publish_sends_order_with_address(self):
        order = Order.objects.create(token='ORD-3024-2', type=self.order_type, address=self.address)
        with patch('order.services.rabbit.publish_event') as publish_event:
            publish_order_created(order)
        publish_event.assert_called_once()
        self.assertEqual(publish_event.call_args.args[0], 'order.created')
