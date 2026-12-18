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
        with patch('communication.utils.communication_service._recipients_for_env', side_effect=lambda emails: emails), \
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

    def test_without_contact_there_is_no_reply_to(self):
        from communication.utils.communication_service import build_email_headers
        result = build_email_headers('info@example.org', self.config_without_contact)
        self.assertNotIn('reply_to', result)

    def test_contact_sets_reply_to_and_never_unsubscribe(self):
        from communication.utils.communication_service import build_email_headers
        result = build_email_headers('info@example.org', self.config_with_contact)
        self.assertEqual(result['reply_to'], ['contacte@example.com'])
        self.assertNotIn('List-Unsubscribe', result['headers'])

    def test_without_config_or_sender_nothing_breaks(self):
        from communication.utils.communication_service import build_email_headers
        self.assertEqual(build_email_headers(None, None), {'headers': {}})



class SmtpConnectionReuseTests(SimpleTestCase):
    """Una connexió SMTP per tanda (`reuse_smtp_connections`) en lloc d'una per correu."""

    def _send(self, user='info@example.com'):
        from types import SimpleNamespace
        from communication.utils.communication_service import _send_via_smtp
        config = SimpleNamespace(
            mail_send_smtp_server='smtp.example.com', mail_send_smtp_port=587, use_TLS=True, use_SSL=False,
            mail_send_contact_footer=None,
        )
        config_email = SimpleNamespace(mail_send_mail=user)
        _send_via_smtp(['to@example.com'], 'Assumpte', '<p>Hola</p>', 'from@example.com', [], config, config_email)

    def _patches(self):
        """Es manté el backend SMTP de Django i els missatges reals: només se substitueix el transport."""
        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(patch('communication.utils.communication_service._recipients_for_env', side_effect=lambda emails: emails))
        stack.enter_context(patch('communication.utils.communication_service.get_smtp_config_email', side_effect=lambda config, email: email))
        stack.enter_context(patch('communication.utils.communication_service.resolve_smtp_password', return_value='secret'))
        self.smtp_class = stack.enter_context(patch('smtplib.SMTP'))
        self.smtp = self.smtp_class.return_value
        self.smtp.noop.return_value = (250, b'OK')
        self.addCleanup(stack.close)

    def test_without_scope_each_email_opens_its_own_connection(self):
        self._patches()
        self._send()
        self._send()
        self.assertEqual(self.smtp_class.call_count, 2)
        self.assertEqual(self.smtp.login.call_count, 2)

    def test_scope_shares_the_connection_and_closes_it_once(self):
        from communication.utils.communication_service import reuse_smtp_connections
        self._patches()
        with reuse_smtp_connections():
            self._send()
            self._send()
            self._send()
        self.assertEqual(self.smtp_class.call_count, 1)
        self.assertEqual(self.smtp.login.call_count, 1)
        self.assertEqual(self.smtp.sendmail.call_count, 3)
        self.smtp.quit.assert_called_once()

    def test_scope_keeps_one_connection_per_account(self):
        from communication.utils.communication_service import reuse_smtp_connections
        self._patches()
        self.smtp_class.side_effect = lambda *args, **kwargs: MagicMock(**{'noop.return_value': (250, b'OK')})
        with reuse_smtp_connections():
            self._send('a@example.com')
            self._send('b@example.com')
            self._send('a@example.com')
        self.assertEqual(self.smtp_class.call_count, 2)

    def test_scope_closes_connections_when_the_block_fails(self):
        from communication.utils.communication_service import reuse_smtp_connections
        self._patches()
        with self.assertRaises(RuntimeError):
            with reuse_smtp_connections():
                self._send()
                raise RuntimeError('boom')
        self.smtp.quit.assert_called_once()
        self._send()  # fora del bloc, torna a obrir-ne una de nova
        self.assertEqual(self.smtp_class.call_count, 2)

    def test_dropped_shared_connection_is_reopened_before_sending(self):
        import smtplib
        from communication.utils.communication_service import reuse_smtp_connections
        self._patches()
        self.smtp.noop.side_effect = [smtplib.SMTPServerDisconnected('timeout')]
        with reuse_smtp_connections():
            self._send()
            self._send()
        self.assertEqual(self.smtp.sendmail.call_count, 2)
        self.assertEqual(self.smtp_class.call_count, 2)  # la inicial i la reoberta
        self.assertEqual(self.smtp.login.call_count, 2)

    def test_disconnect_while_sending_is_not_retried(self):
        import smtplib
        from communication.utils.communication_service import reuse_smtp_connections
        self._patches()
        self.smtp.sendmail.side_effect = [None, smtplib.SMTPServerDisconnected('closed after DATA')]
        with reuse_smtp_connections():
            self._send()
            with self.assertRaises(smtplib.SMTPServerDisconnected):
                self._send()
        self.assertEqual(self.smtp.sendmail.call_count, 2)  # cap reenviament: podria duplicar el correu

    def test_failed_send_discards_the_shared_connection(self):
        import smtplib
        from communication.utils.communication_service import reuse_smtp_connections
        self._patches()
        self.smtp.sendmail.side_effect = [
            smtplib.SMTPRecipientsRefused({'to@example.com': (550, b'User unknown')}), None,
        ]
        with reuse_smtp_connections():
            with self.assertRaises(smtplib.SMTPRecipientsRefused):
                self._send()
            self._send()
        self.assertEqual(self.smtp.sendmail.call_count, 2)  # el que falla no es repeteix
        self.assertEqual(self.smtp_class.call_count, 2)  # el següent obre una sessió neta
        self.smtp.noop.assert_not_called()  # la connexió descartada ni es comprova

    def test_dropped_fresh_connection_still_fails(self):
        import smtplib
        self._patches()
        self.smtp.sendmail.side_effect = smtplib.SMTPServerDisconnected('down')
        with self.assertRaises(smtplib.SMTPServerDisconnected):
            self._send()


class AttachmentMimetypeTests(SimpleTestCase):
    def test_pdf_and_xml(self):
        from communication.utils.communication_service import attachment_mimetype
        self.assertEqual(attachment_mimetype('factura.pdf'), 'application/pdf')
        self.assertEqual(attachment_mimetype('FACTURA.PDF'), 'application/pdf')
        self.assertEqual(attachment_mimetype('factura_12.xml'), 'application/xml')

    def test_versioned_names_keep_their_extension(self):
        from communication.utils.communication_service import attachment_mimetype
        self.assertEqual(attachment_mimetype('carta(2).pdf'), 'application/pdf')

    def test_other_known_types(self):
        from communication.utils.communication_service import attachment_mimetype
        self.assertEqual(attachment_mimetype('foto.png'), 'image/png')
        self.assertEqual(attachment_mimetype('dades.csv'), 'text/csv')

    def test_unknown_or_missing_extension_is_octet_stream(self):
        from communication.utils.communication_service import attachment_mimetype
        for name in ('document', 'arxiu.zzzz', '', None):
            with self.subTest(name=name):
                self.assertEqual(attachment_mimetype(name), 'application/octet-stream')

    def test_senders_use_the_detected_type(self):
        from communication.utils.communication_service import _send_via_msgraph
        with patch('communication.utils.communication_service._recipients_for_env', side_effect=lambda emails: emails), \
                patch('communication.utils.communication_service.EmailMultiAlternatives') as message_class:
            _send_via_msgraph(['to@example.com'], 'Assumpte', '<p>Hola</p>', 'from@example.com',
                              [('factura.pdf', b'%PDF'), ('factura.xml', b'<x/>')])
        attached = [call.args for call in message_class.return_value.attach.call_args_list]
        self.assertEqual(attached, [('factura.pdf', b'%PDF', 'application/pdf'), ('factura.xml', b'<x/>', 'application/xml')])
