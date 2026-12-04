"""Permisos de les vistes de comunicacions (#3116).

Abans, `DjangoModelPermissions` no exigia cap permís per GET: qualsevol usuari
autenticat llistava comunicacions, consultava l'estat de qualsevol tasca i, amb el
GET de `send-messages`, enviava les comunicacions digitals d'un procés.
"""
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import Permission, User
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from communication.models import Communication
from communication.views.communication_generate_files_view import CommunicationGenerateFilesViewSet
from communication.views.communication_view import CommunicationViewSet
from communication.views.manage_send_communications_view import ManageSendCommunicationsViewSet


def _user(username, *codenames):
    user = User.objects.create_user(username, f'{username}@example.com', 'x')
    if codenames:
        user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='communication', codename__in=codenames,
        ))
    return user


class CommunicationViewPermissionsTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.no_perms = _user('no-perms-3116')
        cls.viewer = _user('comm-viewer-3116', 'view_communication')
        cls.editor = _user('comm-editor-3116', 'view_communication', 'add_communication', 'change_communication')
        cls.process_editor = _user('process-editor-3116', 'change_communicationprocess')
        cls.factory = APIRequestFactory()

    def _call(self, view, method, path, user, data=None, **kwargs):
        request = getattr(self.factory, method)(path, data or {}, format='json')
        force_authenticate(request, user=User.objects.get(pk=user.pk))
        return view(request, **kwargs)

    def test_communication_list_requires_view(self):
        view = CommunicationViewSet.as_view({'get': 'list'})
        with patch.object(CommunicationViewSet, 'get_queryset', return_value=Communication.objects.none()):
            self.assertEqual(self._call(view, 'get', '/communication/communication/', self.no_perms).status_code, 403)
            self.assertEqual(self._call(view, 'get', '/communication/communication/', self.viewer).status_code, 200)

    def test_communication_client_info_requires_view(self):
        view = CommunicationViewSet.as_view({'get': 'get_client_info'})
        path = '/communication/communication/get-client-info/'
        self.assertEqual(self._call(view, 'get', path, self.no_perms).status_code, 403)
        # Sense contracte ni persona: passa el permís i respon 400
        self.assertEqual(self._call(view, 'get', path, self.viewer).status_code, 400)

    def test_communication_permissions_action_open(self):
        view = CommunicationViewSet.as_view({'get': 'permissions'})
        response = self._call(view, 'get', '/communication/communication/permissions/', self.no_perms)
        self.assertEqual(response.status_code, 200)

    def test_task_status_requires_view(self):
        view = CommunicationGenerateFilesViewSet.as_view(http_method_names=['get'])
        path = '/communication/communication-generate-files/status/abc/'
        failed = MagicMock(**{'ready.return_value': True, 'successful.return_value': False})
        failed.result = RuntimeError('detall intern')
        with patch('communication.views.communication_generate_files_view.AsyncResult', return_value=failed):
            self.assertEqual(self._call(view, 'get', path, self.no_perms, task_id='abc').status_code, 403)
            response = self._call(view, 'get', path, self.viewer, task_id='abc')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], 'FAILURE')
        # El detall de l'error de la tasca no surt a la resposta
        self.assertIsNone(response.data['result'])

    def test_generate_files_post_still_requires_add(self):
        view = CommunicationGenerateFilesViewSet.as_view(http_method_names=['post'])
        path = '/communication/communication-generate-files'
        self.assertEqual(self._call(view, 'post', path, self.viewer).status_code, 403)
        # Amb add_communication passa el permís (sense dades: 400)
        self.assertEqual(self._call(view, 'post', path, self.editor).status_code, 400)

    @patch('communication.views.manage_send_communications_view.send_communications_task')
    def test_send_messages_get_requires_change_process(self, task):
        view = ManageSendCommunicationsViewSet.as_view(http_method_names=['get'])
        path = '/communication/communication-process/0/send-messages/'
        self.assertEqual(self._call(view, 'get', path, self.no_perms, id=0).status_code, 403)
        # Els permisos de comunicacions no basten: l'enviament és del procés
        self.assertEqual(self._call(view, 'get', path, self.editor, id=0).status_code, 403)
        task.delay.assert_not_called()
        # Amb change_communicationprocess passa el permís (procés inexistent: 400)
        self.assertEqual(self._call(view, 'get', path, self.process_editor, id=0).status_code, 400)

    def test_send_communications_post_still_requires_add(self):
        view = ManageSendCommunicationsViewSet.as_view(http_method_names=['post'])
        path = '/communication/send-communications/'
        self.assertEqual(self._call(view, 'post', path, self.viewer).status_code, 403)
