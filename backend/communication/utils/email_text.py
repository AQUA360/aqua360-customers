"""Versió en text pla d'un correu HTML.

Un correu només amb la part HTML puntua pitjor als filtres d'spam: els clients de correu
esperen un `multipart/alternative` amb `text/plain` i `text/html`. Aquí es genera la part
de text a partir de l'HTML que ja s'envia, perquè tots dos continguts diguin el mateix.
"""
import re
from html.parser import HTMLParser

# Etiquetes que no tenen contingut visible.
_IGNORED_TAGS = {'head', 'style', 'script', 'title'}
# Etiquetes que trenquen la línia abans i després del seu contingut.
_BLOCK_TAGS = {
    'p', 'div', 'table', 'tr', 'ul', 'ol', 'li', 'blockquote', 'section', 'article',
    'header', 'footer', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
}
_CELL_TAGS = {'td', 'th'}
_LINE_BREAK_TAGS = {'br'}
_SPACES_RE = re.compile(r'[ \t\r\f\v ]+')


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._ignored_depth = 0
        self._links = []

    def handle_starttag(self, tag, attrs):
        if tag in _IGNORED_TAGS:
            self._ignored_depth += 1
            return
        if self._ignored_depth:
            return
        if tag in _LINE_BREAK_TAGS or tag in _BLOCK_TAGS:
            self.parts.append('\n')
        elif tag in _CELL_TAGS:
            self.parts.append(' ')
        if tag == 'li':
            self.parts.append('- ')
        if tag == 'a':
            href = dict(attrs).get('href') or ''
            self._links.append(href if href.startswith(('http://', 'https://')) else '')

    def handle_endtag(self, tag):
        if tag in _IGNORED_TAGS:
            self._ignored_depth = max(0, self._ignored_depth - 1)
            return
        if self._ignored_depth:
            return
        # Un element de llista no tanca la línia: el següent ja n'obre una de nova.
        if tag in _BLOCK_TAGS and tag != 'li':
            self.parts.append('\n')
        if tag == 'a' and self._links:
            href = self._links.pop()
            if href and not self._link_text_is_url(href):
                self.parts.append(f' ({href})')

    def handle_data(self, data):
        if not self._ignored_depth:
            self.parts.append(data)

    def _link_text_is_url(self, href):
        """L'enllaç ja es veu en el text (p. ex. una adreça web): no es repeteix entre parèntesis."""
        recent = ''.join(self.parts[-3:]).strip()
        return recent.rstrip('/').endswith(href.rstrip('/'))


def html_to_plain_text(html_content):
    """Text pla d'un contingut HTML: sense estils, amb salts de línia als blocs i les adreces dels enllaços."""
    if not html_content:
        return ''
    extractor = _TextExtractor()
    extractor.feed(str(html_content))
    extractor.close()
    lines = [_SPACES_RE.sub(' ', line).strip() for line in ''.join(extractor.parts).split('\n')]
    text = '\n'.join(lines)
    # Com a màxim una línia en blanc seguida.
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()
