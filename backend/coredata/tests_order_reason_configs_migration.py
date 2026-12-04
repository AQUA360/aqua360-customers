"""Migració 0163: motius d'ordre per defecte de les configuracions (3108)."""
import importlib

from django.apps import apps
from django.test import TestCase

from coredata.models import ConfigProject
from order.models import OrderReason, OrderType

migration = importlib.import_module(
    'coredata.migrations.0163_fix_order_reason_config_defaults'
)

OLD_DEFAULTS = {
    'order_reason_contract_activation': 'contract_activation',
    'order_reason_new_connection_request': 'new_connection_request',
    'order_reason_customer_supply_cut': 'customer_supply_cut_request',
}


def config_value(token):
    return ConfigProject.objects.get(token=token).value


class OrderReasonConfigDefaultsMigrationTestCase(TestCase):
    def setUp(self):
        for token, value in OLD_DEFAULTS.items():
            ConfigProject.objects.update_or_create(
                token=token, defaults={'name': token, 'value': value}
            )
        self.land = OrderType.objects.create(token='Land_Inspection', name='land')
        self.install = OrderType.objects.create(token='install_connection', name='install')
        self.other = OrderType.objects.create(token='install_meter', name='meter')

    def _create_factory_reasons(self):
        contracting = OrderReason.objects.create(token='contracting', name='contracting')
        contracting.type.set([self.other])
        general = OrderReason.objects.create(token='general', name='general')
        return contracting, general

    def test_factory_state_is_fixed_and_types_linked(self):
        contracting, _ = self._create_factory_reasons()
        migration.fix_order_reason_config_defaults(apps, None)
        self.assertEqual(config_value('order_reason_contract_activation'), 'contracting')
        self.assertEqual(config_value('order_reason_new_connection_request'), 'contracting')
        self.assertEqual(config_value('order_reason_customer_supply_cut'), 'general')
        self.assertEqual(
            set(contracting.type.values_list('pk', flat=True)),
            {self.land.pk, self.install.pk, self.other.pk},
        )

    def test_is_idempotent_and_does_not_duplicate_types(self):
        contracting, _ = self._create_factory_reasons()
        migration.fix_order_reason_config_defaults(apps, None)
        migration.fix_order_reason_config_defaults(apps, None)
        self.assertEqual(contracting.type.count(), 3)
        self.assertEqual(config_value('order_reason_customer_supply_cut'), 'general')

    def test_customised_install_is_left_untouched(self):
        contracting, _ = self._create_factory_reasons()
        OrderReason.objects.create(token='custom_reason', name='custom')
        ConfigProject.objects.filter(
            token='order_reason_customer_supply_cut'
        ).update(value='custom_reason')
        migration.fix_order_reason_config_defaults(apps, None)
        self.assertEqual(config_value('order_reason_contract_activation'), 'contract_activation')
        self.assertEqual(
            config_value('order_reason_new_connection_request'), 'new_connection_request'
        )
        self.assertEqual(config_value('order_reason_customer_supply_cut'), 'custom_reason')
        self.assertEqual(contracting.type.count(), 1)

    def test_step_b_links_types_when_config_already_contracting(self):
        contracting, _ = self._create_factory_reasons()
        self.other.token = 'Install_Meter'
        self.other.save()
        ConfigProject.objects.filter(
            token='order_reason_new_connection_request'
        ).update(value='contracting')
        migration.fix_order_reason_config_defaults(apps, None)
        self.assertEqual(
            set(contracting.type.values_list('pk', flat=True)),
            {self.land.pk, self.install.pk, self.other.pk},
        )

    def test_step_b_leaves_customised_types_untouched(self):
        contracting, _ = self._create_factory_reasons()
        extra = OrderType.objects.create(token='read_meter', name='read')
        contracting.type.add(extra)
        ConfigProject.objects.filter(
            token='order_reason_new_connection_request'
        ).update(value='contracting')
        migration.fix_order_reason_config_defaults(apps, None)
        self.assertEqual(
            set(contracting.type.values_list('pk', flat=True)),
            {self.other.pk, extra.pk},
        )

    def test_customised_config_not_contracting_does_not_link_types(self):
        contracting, _ = self._create_factory_reasons()
        OrderReason.objects.create(token='custom_reason', name='custom')
        ConfigProject.objects.filter(
            token='order_reason_new_connection_request'
        ).update(value='custom_reason')
        migration.fix_order_reason_config_defaults(apps, None)
        self.assertEqual(config_value('order_reason_contract_activation'), 'contract_activation')
        self.assertEqual(set(contracting.type.values_list('pk', flat=True)), {self.other.pk})

    def test_without_target_reasons_nothing_changes(self):
        migration.fix_order_reason_config_defaults(apps, None)
        for token, value in OLD_DEFAULTS.items():
            self.assertEqual(config_value(token), value)

    def test_only_existing_target_reason_is_applied(self):
        OrderReason.objects.create(token='general', name='general')
        migration.fix_order_reason_config_defaults(apps, None)
        self.assertEqual(config_value('order_reason_customer_supply_cut'), 'general')
        self.assertEqual(config_value('order_reason_contract_activation'), 'contract_activation')
