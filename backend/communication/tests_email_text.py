from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from communication.utils.communication_service import _send_via_msgraph
from communication.utils.email_text import html_to_plain_text


class HtmlToPlainTextTests(SimpleTestCase):
    def test_empty_content(self):
        self.assertEqual(html_to_plain_text(''), '')
        self.assertEqual(html_to_plain_text(None), '')

    def test_drops_styles_and_head(self):
        html = '<html><head><title>T</title><style>p {color: red}</style></head><body><p>Hola</p></body></html>'
        self.assertEqual(html_to_plain_text(html), 'Hola')

    def test_line_breaks_and_blocks(self):
        html = '<div>Primera<br>Segona</div><p>Tercera</p>'
        self.assertEqual(html_to_plain_text(html), 'Primera\nSegona\n\nTercera')

    def test_entities_are_decoded(self):
        self.assertEqual(html_to_plain_text('<p>Tom &amp; Jerry &lt;3</p>'), 'Tom & Jerry <3')

    def test_link_keeps_its_address(self):
        html = '<p>Consulteu <a href="https://example.com/factura">la factura</a>.</p>'
        self.assertEqual(html_to_plain_text(html), 'Consulteu la factura (https://example.com/factura).')

    def test_link_whose_text_is_the_address_is_not_repeated(self):
        html = '<p><a href="https://example.com">https://example.com</a></p>'
        self.assertEqual(html_to_plain_text(html), 'https://example.com')

    def test_non_web_links_are_not_added(self):
        html = '<p><a href="mailto:info@example.com">Escriviu-nos</a></p>'
        self.assertEqual(html_to_plain_text(html), 'Escriviu-nos')

    def test_list_items(self):
        self.assertEqual(html_to_plain_text('<ul><li>Un</li><li>Dos</li></ul>'), '- Un\n- Dos')

    def test_table_cells_are_separated(self):
        html = '<table><tr><td>Telèfon:</td><td>900</td></tr></table>'
        self.assertEqual(html_to_plain_text(html), 'Telèfon: 900')

    def test_image_without_text_adds_nothing(self):
        self.assertEqual(html_to_plain_text('<p>Hola</p><img src="https://example.com/logo.png" alt="Logo">'), 'Hola')


class EmailTextPartTests(SimpleTestCase):
    def test_msgraph_message_has_text_and_html_parts(self):
        html = '<p>Hola</p>'
        with patch('communication.utils.communication_service._skip_send_in_test_env', return_value=False), \
                patch('communication.utils.communication_service.EmailMultiAlternatives') as message_class:
            message_class.return_value = MagicMock()
            _send_via_msgraph(['to@example.com'], 'Assumpte', html, 'from@example.com', [])
        self.assertEqual(message_class.call_args.kwargs['body'], 'Hola')
        message_class.return_value.attach_alternative.assert_called_once_with(html, 'text/html')


class EmailHeadersTests(SimpleTestCase):
    def setUp(self):
        from types import SimpleNamespace
        self.config_with_contact = SimpleNamespace(mail_send_contact_footer='contacte@example.com')
        self.config_without_contact = SimpleNamespace(mail_send_contact_footer=None)

    def test_message_id_uses_the_sender_domain(self):
        from communication.utils.communication_service import build_email_headers
        result = build_email_headers('Empresa <info@example.org>', self.config_without_contact)
        self.assertTrue(result['headers']['Message-ID'].endswith('@example.org>'))

    def test_without_contact_there_is_no_reply_to_nor_unsubscribe(self):
        from communication.utils.communication_service import build_email_headers
        result = build_email_headers('info@example.org', self.config_without_contact)
        self.assertNotIn('reply_to', result)
        self.assertNotIn('List-Unsubscribe', result['headers'])

    def test_contact_sets_reply_to_and_unsubscribe(self):
        from communication.utils.communication_service import build_email_headers
        result = build_email_headers('info@example.org', self.config_with_contact)
        self.assertEqual(result['reply_to'], ['contacte@example.com'])
        self.assertEqual(result['headers']['List-Unsubscribe'], '<mailto:contacte@example.com?subject=unsubscribe>')

    def test_without_config_or_sender_nothing_breaks(self):
        from communication.utils.communication_service import build_email_headers
        self.assertEqual(build_email_headers(None, None), {'headers': {}})
