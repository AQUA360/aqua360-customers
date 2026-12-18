"""Informe (només lectura) de com estan configurades i com s'han fet servir les sèries de factura.

Serveix per migrar una instal·lació a la configuració nova (format del número + regles
de sèrie): llegeix les sèries i els comptadors que hi ha, dedueix el format del número a
partir de les factures ja emeses i quina sèrie s'ha fet servir per a cada origen, i diu si
hi ha còpies pròpies de la instal·lació que substitueixen la generació del número.

No escriu res a la base de dades. Per defecte no mostra cap número de factura real, només
màscares i recomptes; amb `--examples` n'afegeix un exemple per patró.

    python manage.py inspect_invoice_series > informe.json
    python manage.py inspect_invoice_series --since 2025-01-01 --format text
"""
import hashlib
import importlib.util
import json
import re
from collections import Counter, defaultdict

from django.core.management.base import BaseCommand

from billing.models import Invoice, InvoiceSequence, InvoiceSerie
from coredata.models import ConfigProject

CONFIG_TOKENS = [
    'token_ordinary_invoice_serie', 'token_returned_invoice_serie', 'token_refactored_invoice_serie',
    'token_simplified_invoice_serie', 'token_pre_invoice_serie', 'invoice_serie_by_origin_disabled',
    'invoice_type_invoice_token', 'invoice_return_price_rate_token',
    'origin_reading_token', 'origin_contract_token', 'origin_connection_token',
    'origin_supply_token', 'origin_other_token',
]
PERSONALIZED_MODULES = [
    'billing.utils.generate_serie_final_personalized',
    'billing.utils.generate_budget_serie_final_personalized',
    'billing.utils.invoice_range_utils_personalized',
]
SERIE_PLACEHOLDER = '\x00'


def infer_number_format(serie_final, serie_token, issue_date):
    """Format (amb les variables de `invoice_number_format`) que explica aquest número.

    L'últim grup de xifres és el número seqüencial; els grups que coincideixen amb la
    data d'emissió són variables de data; el token de la sèrie és `{SERIE}`; la resta es
    deixa com a text. Una sola factura pot ser ambigua (any «26» i mes «12»), per això
    després es tria el format més freqüent.
    """
    text = str(serie_final or '')
    if not text:
        return None
    if serie_token and serie_token in text:
        text = text.replace(serie_token, SERIE_PLACEHOLDER, 1)
    parts = re.findall(r'\d+|\D+', text)
    digit_indexes = [i for i, part in enumerate(parts) if part.isdigit()]
    if not digit_indexes:
        return None
    counter_index = digit_indexes[-1]
    date_values = []
    if issue_date:
        d = issue_date
        date_values = [
            (d.strftime('%Y%m%d'), '{ANY}{MES}{DIA}'), (d.strftime('%Y%m'), '{ANY}{MES}'),
            (d.strftime('%y%m'), '{ANY2}{MES}'), (d.strftime('%Y'), '{ANY}'),
            (d.strftime('%y'), '{ANY2}'), (d.strftime('%m'), '{MES}'), (d.strftime('%d'), '{DIA}'),
        ]
    out = []
    for i, part in enumerate(parts):
        if i == counter_index:
            out.append(f'{{NUM:{len(part)}}}')
        elif part.isdigit():
            out.append(next((var for value, var in date_values if value == part), part))
        else:
            out.append(part.replace(SERIE_PLACEHOLDER, '{SERIE}'))
    return ''.join(out)


def mask_of(serie_final):
    """Màscara sense dades: les xifres passen a «9» i es conserven lletres i separadors."""
    return re.sub(r'\d', '9', str(serie_final or ''))


def describe_sequence_prefix(prefix):
    parts = str(prefix).split('/')
    scope = 'altre'
    if len(parts) >= 2 and parts[1].isdigit():
        scope = {6: 'mensual (AAAAMM)', 4: 'anual (AAAA)', 8: 'diari (AAAAMMDD)'}.get(len(parts[1]), 'altre')
    return parts[0], scope, len(parts) >= 3


class Command(BaseCommand):
    help = "Informe només de lectura de les sèries de factura (configuració, comptadors, formats i orígens)."

    def add_arguments(self, parser):
        parser.add_argument('--since', help='Només factures amb data d\'emissió des d\'aquesta data (AAAA-MM-DD).')
        parser.add_argument('--format', choices=['json', 'text'], default='json')
        parser.add_argument('--examples', action='store_true',
                            help='Afegeix un número de factura d\'exemple per patró (dades reals).')
        parser.add_argument('--include-source', action='store_true',
                            help='Inclou el codi de les còpies pròpies de la instal·lació.')

    def handle(self, *args, **options):
        report = {
            'series': self.series(),
            'config': self.config(),
            'counters': self.counters(),
            'personalized': self.personalized(options['include_source']),
        }
        usage = self.invoice_usage(options['since'], options['examples'])
        report.update(usage)
        report['suggestion'] = self.suggestion(report)
        if options['format'] == 'json':
            self.stdout.write(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        else:
            self.stdout.write(self.as_text(report))

    # --- Parts de l'informe -------------------------------------------------

    def series(self):
        fields = {f.name for f in InvoiceSerie._meta.fields}
        rows = []
        for serie in InvoiceSerie.objects.order_by('position', 'id'):
            row = {'id': serie.id, 'token': serie.token, 'name': serie.name, 'is_default': serie.is_default}
            if 'number_format' in fields:
                row['number_format'] = serie.number_format
            rows.append(row)
        return rows

    def config(self):
        values = dict(ConfigProject.objects.filter(token__in=CONFIG_TOKENS).values_list('token', 'value'))
        return {token: values.get(token) for token in CONFIG_TOKENS}

    def counters(self):
        by_serie = defaultdict(lambda: {'sequences': 0, 'scopes': Counter(), 'with_type_suffix': 0, 'max_last_number': 0})
        for prefix, last_number in InvoiceSequence.objects.values_list('prefix', 'last_number'):
            serie, scope, typed = describe_sequence_prefix(prefix)
            entry = by_serie[serie]
            entry['sequences'] += 1
            entry['scopes'][scope] += 1
            entry['with_type_suffix'] += int(typed)
            entry['max_last_number'] = max(entry['max_last_number'], last_number or 0)
        return {
            serie: {**entry, 'scopes': dict(entry['scopes'])} for serie, entry in sorted(by_serie.items())
        }

    def personalized(self, include_source):
        found = []
        for module in PERSONALIZED_MODULES:
            try:
                spec = importlib.util.find_spec(module)
            except (ImportError, ValueError):
                spec = None
            if not spec or not spec.origin:
                continue
            with open(spec.origin, 'rb') as handle:
                content = handle.read()
            entry = {
                'module': module, 'path': spec.origin, 'lines': content.count(b'\n') + 1,
                'sha256': hashlib.sha256(content).hexdigest(),
                'functions': re.findall(r'^def (\w+)', content.decode('utf-8', 'replace'), re.M),
            }
            if include_source:
                entry['source'] = content.decode('utf-8', 'replace')
            found.append(entry)
        return found

    def invoice_usage(self, since, examples):
        qs = Invoice.objects.exclude(serie_final__isnull=True).exclude(serie_final='')
        if since:
            qs = qs.filter(issue_date__gte=since)
        formats = defaultdict(Counter)
        masks = defaultdict(Counter)
        mask_example = {}
        origin_series = defaultdict(Counter)
        type_series = defaultdict(Counter)
        total = 0
        rows = qs.values_list(
            'serie_final', 'serie_token_final', 'issue_date', 'origin__token', 'type_final'
        ).iterator(chunk_size=5000)
        for serie_final, serie_token, issue_date, origin_token, type_final in rows:
            total += 1
            token = serie_token or ''
            formats[token][infer_number_format(serie_final, serie_token, issue_date)] += 1
            mask = mask_of(serie_final)
            masks[token][mask] += 1
            mask_example.setdefault((token, mask), serie_final)
            origin_series[origin_token or ''][token] += 1
            type_series[type_final or ''][token] += 1
        return {
            'invoices_with_number': total,
            'formats_by_serie': {
                token: [
                    {'format': fmt, 'invoices': count, 'share': round(count / sum(counter.values()), 3)}
                    for fmt, count in counter.most_common(5)
                ] for token, counter in sorted(formats.items())
            },
            'masks_by_serie': {
                token: [
                    dict({'mask': mask, 'invoices': count},
                         **({'example': mask_example[(token, mask)]} if examples else {}))
                    for mask, count in counter.most_common(5)
                ] for token, counter in sorted(masks.items())
            },
            'series_by_origin': {origin: dict(counter) for origin, counter in sorted(origin_series.items())},
            'series_by_invoice_type': {kind: dict(counter) for kind, counter in sorted(type_series.items())},
        }

    def suggestion(self, report):
        """Proposta per revisar a mà: res d'això s'aplica sol."""
        notes = []
        formats = {}
        for token, options in report['formats_by_serie'].items():
            best = options[0]
            formats[token] = best['format']
            if best['share'] < 0.9:
                notes.append(f"Sèrie {token or '(sense sèrie)'}: el format més freqüent només cobreix "
                             f"{int(best['share'] * 100)}% de les factures; hi ha més d'un format.")
        rules = []
        for origin, counter in report['series_by_origin'].items():
            if not origin:
                continue
            serie, count = max(counter.items(), key=lambda item: item[1])
            share = count / sum(counter.values())
            rules.append({'origin': origin, 'serie': serie, 'share': round(share, 3)})
            if share < 0.9:
                notes.append(f"Origen {origin}: s'han fet servir diverses sèries ({dict(counter)}); revisa la regla.")
        if report['personalized']:
            notes.append('Hi ha còpies pròpies que substitueixen la generació del número: el format configurat '
                         'no s\'hi aplicarà fins que es retirin. Cal interpretar-ne el codi (--include-source).')
        return {'number_format_by_serie': formats, 'rules_by_origin': rules, 'notes': notes}

    def as_text(self, report):
        lines = ['SÈRIES']
        for serie in report['series']:
            lines.append(f"  {serie['token']} · {serie['name']}"
                         f"{' (per defecte)' if serie['is_default'] else ''}"
                         f" · format configurat: {serie.get('number_format') or '—'}")
        lines.append('CONFIGURACIÓ')
        lines += [f"  {key} = {value}" for key, value in report['config'].items()]
        lines.append('COMPTADORS (per sèrie)')
        lines += [f"  {serie}: {data}" for serie, data in report['counters'].items()]
        lines.append(f"FACTURES AMB NÚMERO: {report['invoices_with_number']}")
        lines.append('FORMAT DEDUÏT PER SÈRIE')
        for token, options in report['formats_by_serie'].items():
            lines.append(f"  {token or '(sense sèrie)'}: " + ' | '.join(
                f"{o['format']} ({int(o['share'] * 100)}%)" for o in options))
        lines.append('SÈRIES PER ORIGEN')
        lines += [f"  {origin or '(sense origen)'}: {data}" for origin, data in report['series_by_origin'].items()]
        lines.append('CÒPIES PRÒPIES')
        lines += [f"  {p['module']} ({p['lines']} línies, funcions: {', '.join(p['functions'])})"
                  for p in report['personalized']] or ['  cap']
        lines.append('PROPOSTA (per revisar)')
        lines += [f"  {t or '(sense sèrie)'}: {f}" for t, f in report['suggestion']['number_format_by_serie'].items()]
        lines += [f"  origen {r['origin']} → {r['serie']} ({int(r['share'] * 100)}%)"
                  for r in report['suggestion']['rules_by_origin']]
        lines += [f"  ! {note}" for note in report['suggestion']['notes']]
        return '\n'.join(lines)
