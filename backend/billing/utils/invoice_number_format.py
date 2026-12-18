"""Format configurable del número de factura (`InvoiceSerie.number_format`).

El format és un text lliure amb variables entre claus; tot el que no és una variable
(separadors inclosos) es copia tal com l'ha escrit l'usuari. Exemple: `{SERIE}/{ANY}/{NUM:6}`.

Cada sèrie té el seu comptador (`InvoiceSequence`). La clau del comptador és el format
renderitzat amb el número substituït per `#`: només hi entren les variables que té el
format, així que el comptador es reinicia sol segons el que s'hi ha posat (amb `{ANY}`
cada any, amb `{MES}` cada mes, sense cap variable de data mai).
"""
import re
from datetime import date

from django.db import transaction
from django.utils import timezone

from billing.models import Invoice, InvoiceSequence

SERIE_FINAL_MAX_LENGTH = 100
NUMBER_FORMAT_MAX_LENGTH = 100
NUMBER_VARIABLE = 'NUM'
DEFAULT_NUMBER_WIDTH = 6
MAX_NUMBER_WIDTH = 12
SEQUENCE_KEY_PREFIX = 'F|'
MAX_SKIPPED_NUMBERS = 10000

_TOKEN_RE = re.compile(r'\{([A-Z0-9_]+)(?::(\d+))?\}')


class InvoiceNumberFormatError(ValueError):
    """Format de número de factura no vàlid o que no es pot renderitzar."""


# Codis d'error coneguts que veu el client: mai el text de l'excepció (CodeQL: information
# exposure through an exception). Si el codi no és aquí, es retorna `invalid`.
ERROR_CODES = (
    'empty', 'braces', 'unknown_variable', 'number_width', 'variable_width',
    'number_count', 'too_long', 'result_too_long', 'counter_out_of_sync',
)


def error_code(error):
    """Codi constant d'un `InvoiceNumberFormatError`, per mostrar-lo a l'usuari."""
    raw = str(error).split(':')[0]
    return next((code for code in ERROR_CODES if code == raw), 'invalid')


def _token_or_id(obj):
    if obj is None:
        return ''
    value = getattr(obj, 'token', None)
    if value in (None, ''):
        value = getattr(obj, 'pk', '')
    return str(value)


# Variable -> funció (serie, invoice, data d'emissió) -> text.
VARIABLES = {
    'SERIE': lambda serie, invoice, d: str(serie.token or ''),
    'ANY': lambda serie, invoice, d: d.strftime('%Y'),
    'ANY2': lambda serie, invoice, d: d.strftime('%y'),
    'MES': lambda serie, invoice, d: d.strftime('%m'),
    'DIA': lambda serie, invoice, d: d.strftime('%d'),
    'TIPUS': lambda serie, invoice, d: _token_or_id(getattr(invoice, 'type', None)),
    'ORIGEN': lambda serie, invoice, d: _token_or_id(getattr(invoice, 'origin', None)),
    'CATEGORIA': lambda serie, invoice, d: _token_or_id(getattr(invoice, 'category', None)),
    'EXPLOTACIO': lambda serie, invoice, d: _token_or_id(getattr(invoice, 'exploitation', None)),
    'EMPRESA': lambda serie, invoice, d: _token_or_id(getattr(invoice, 'company', None)),
}

# Variables per al selector del frontend (clau -> exemple), en l'ordre en què es mostren.
VARIABLE_EXAMPLES = {
    'SERIE': 'FC',
    'ANY': '2026',
    'ANY2': '26',
    'MES': '12',
    'DIA': '17',
    'TIPUS': '1',
    'ORIGEN': '1',
    'CATEGORIA': '1',
    'EXPLOTACIO': '1',
    'EMPRESA': '1',
    NUMBER_VARIABLE: '000123',
}


def parse_number_format(number_format):
    """Retorna la llista de parts: ('text', str) o ('var', nom, amplada)."""
    if number_format is None or number_format == '':
        raise InvoiceNumberFormatError('empty')
    parts = []
    pos = 0
    for match in _TOKEN_RE.finditer(number_format):
        literal = number_format[pos:match.start()]
        if '{' in literal or '}' in literal:
            raise InvoiceNumberFormatError('braces')
        if literal:
            parts.append(('text', literal))
        name, width = match.group(1), match.group(2)
        if name != NUMBER_VARIABLE and name not in VARIABLES:
            raise InvoiceNumberFormatError(f'unknown_variable:{name}')
        if name == NUMBER_VARIABLE:
            width = int(width) if width else DEFAULT_NUMBER_WIDTH
            if not 1 <= width <= MAX_NUMBER_WIDTH:
                raise InvoiceNumberFormatError('number_width')
        elif width is not None:
            raise InvoiceNumberFormatError(f'variable_width:{name}')
        parts.append(('var', name, width))
        pos = match.end()
    literal = number_format[pos:]
    if '{' in literal or '}' in literal:
        raise InvoiceNumberFormatError('braces')
    if literal:
        parts.append(('text', literal))
    return parts


def validate_number_format(number_format):
    """Valida el format; retorna les parts o aixeca `InvoiceNumberFormatError`."""
    if len(number_format) > NUMBER_FORMAT_MAX_LENGTH:
        raise InvoiceNumberFormatError('too_long')
    parts = parse_number_format(number_format)
    numbers = [p for p in parts if p[0] == 'var' and p[1] == NUMBER_VARIABLE]
    if len(numbers) != 1:
        raise InvoiceNumberFormatError('number_count')
    return parts


def _render_parts(parts, serie, invoice, issue_date):
    """Parts renderitzades: ('text', str) o ('num', amplada)."""
    rendered = []
    for part in parts:
        if part[0] == 'text':
            rendered.append(part)
        elif part[1] == NUMBER_VARIABLE:
            rendered.append(('num', part[2]))
        else:
            rendered.append(('text', VARIABLES[part[1]](serie, invoice, issue_date)))
    return rendered


def render_number_format(number_format, serie, invoice, issue_date, number):
    parts = _render_parts(validate_number_format(number_format), serie, invoice, issue_date)
    return ''.join(
        p[1] if p[0] == 'text' else f'{number:0{p[1]}d}' for p in parts
    )


def preview_number_format(number_format, number=123):
    """Exemple per a la vista prèvia (amb els valors d'exemple de cada variable)."""
    parts = validate_number_format(number_format)
    out = []
    for part in parts:
        if part[0] == 'text':
            out.append(part[1])
        elif part[1] == NUMBER_VARIABLE:
            out.append(f'{number:0{part[2]}d}')
        else:
            out.append(VARIABLE_EXAMPLES[part[1]])
    return ''.join(out)


def _issue_date(invoice):
    value = getattr(invoice, 'issue_date', None)
    if isinstance(value, date):
        return value
    return timezone.localdate()


def generate_formatted_serie_final(serie, invoice, exclude_status_token=None):
    """Número següent de la sèrie segons el seu `number_format`, amb comptador atòmic."""
    issue_date = _issue_date(invoice)
    parts = _render_parts(validate_number_format(serie.number_format), serie, invoice, issue_date)
    sequence_key = SEQUENCE_KEY_PREFIX + ''.join(p[1] if p[0] == 'text' else '#' for p in parts)

    with transaction.atomic():
        seq = InvoiceSequence.objects.select_for_update().filter(prefix=sequence_key).first()
        if seq is None:
            # Primer número d'aquest comptador: continua des del màxim ja emès amb el
            # mateix patró (sense comptar les pendents, que es poden anul·lar).
            pattern = '^' + ''.join(
                re.escape(p[1]) if p[0] == 'text' else r'(\d+)' for p in parts
            ) + '$'
            qs = Invoice.objects.filter(serie_final__regex=pattern)
            if exclude_status_token:
                qs = qs.exclude(status__token=exclude_status_token)
            compiled = re.compile(pattern)
            start_from = 0
            for value in qs.values_list('serie_final', flat=True).iterator():
                match = compiled.match(value or '')
                if match:
                    start_from = max(start_from, int(match.group(1)))
            seq = InvoiceSequence.objects.create(prefix=sequence_key, last_number=start_from)

        # El comptador pot anar per darrere de números ja emessos (p. ex. si la sèrie ha
        # canviat de format o s'ha esborrat el format): se salten els que ja existeixen,
        # perquè `Invoice.serie_final` és únic.
        for _ in range(MAX_SKIPPED_NUMBERS):
            seq.last_number += 1
            result = ''.join(p[1] if p[0] == 'text' else f'{seq.last_number:0{p[1]}d}' for p in parts)
            if not Invoice.objects.filter(serie_final=result).exists():
                break
        else:
            raise InvoiceNumberFormatError('counter_out_of_sync')
        seq.save(update_fields=['last_number'])

    if len(result) > SERIE_FINAL_MAX_LENGTH:
        raise InvoiceNumberFormatError('result_too_long')
    return result
