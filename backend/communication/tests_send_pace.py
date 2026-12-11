from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from communication import tasks


def _config(**values):
    """Falsifica `ConfigProject.objects.filter(token=...).first()` amb els valors indicats per token."""
    def filter_(token):
        value = values.get(token)
        return SimpleNamespace(first=lambda: None if token not in values else SimpleNamespace(value=value))
    return patch.object(tasks.ConfigProject, 'objects', SimpleNamespace(filter=lambda token: filter_(token)))


class SendPaceTests(SimpleTestCase):
    def test_defaults_are_12_every_30_seconds(self):
        with _config():
            self.assertEqual(tasks.get_send_pace(), (12, 30))

    def test_configured_values(self):
        with _config(communication_send_batch_size='20', communication_send_batch_pause_seconds=' 45 '):
            self.assertEqual(tasks.get_send_pace(), (20, 45))

    def test_each_value_is_independent(self):
        with _config(communication_send_batch_size='5'):
            self.assertEqual(tasks.get_send_pace(), (5, 30))

    def test_invalid_values_fall_back_to_the_default(self):
        for bad in ('', 'abc', '0', '-3', '2.5', None):
            with self.subTest(value=bad), _config(
                communication_send_batch_size=bad, communication_send_batch_pause_seconds=bad,
            ):
                self.assertEqual(tasks.get_send_pace(), (12, 30))
