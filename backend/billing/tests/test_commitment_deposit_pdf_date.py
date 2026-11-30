from datetime import date

from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.utils import translation

# Divendres. Els noms dels dies vénen de les traduccions de Django, que ja hi són
# compilades també a les proves de GitHub.
FRIDAY = date(2026, 11, 27)


class LocalizedLongDateFilterTests(SimpleTestCase):
    """La data llarga surt a l'idioma que fixa la plantilla, no al de l'usuari."""

    def render(self, source):
        return Template(source).render(Context({'d': FRIDAY})).lower()

    def test_follows_language_set_in_template(self):
        with translation.override('es'):
            self.assertIn('divendres', self.render(
                "{% load i18n %}{% language 'ca' %}{{ d|localized_long_date }}{% endlanguage %}"))
        with translation.override('ca'):
            self.assertIn('viernes', self.render(
                "{% load i18n %}{% language 'es' %}{{ d|localized_long_date }}{% endlanguage %}"))

    def test_without_language_uses_active_language(self):
        with translation.override('es'):
            self.assertIn('viernes', self.render('{{ d|localized_long_date }}'))

    def test_empty_value(self):
        self.assertEqual(self.render('{{ None|localized_long_date }}'), '')


class CommitmentDepositTemplateDateTests(SimpleTestCase):
    """La plantilla del reconeixement de deute és en català: la data també."""

    def test_catalan_date_with_spanish_user(self):
        with translation.override('es'):
            html = render_to_string('commitment_deposit_template.html', {
                'now_date': FRIDAY,
                'address_complete': '',
                'company': {'address': {'city': {'name': 'Poble'}}},
            }).lower()
        self.assertIn('a poble, divendres', html)
        self.assertNotIn('viernes', html)
