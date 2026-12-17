"""
Informes de factures i de deute pendent, tots en aquest fitxer.

- Pagaments pendents d'un contracte, històric de facturacions d'un contracte i resum de les
  factures filtrades al cercador (PDF i XLSX). Cada informe és un diccionari amb el mateix
  format (títol, dades de capçalera, columnes, files i totals), de manera que el PDF i
  l'XLSX surten de les mateixes dades.
- Excel «Deute pendent» de la pantalla d'Informes (`generate_pending_invoices_values_report`),
  de tots els contractes o només dels triats.

Comparteixen: l'escriptura de l'Excel (`write_xlsx_sheet`), el contracte d'una factura
(`invoice_contract_token`) i la limitació als contractes triats (`limit_to_selected_contracts`).
"""
import uuid
from collections import OrderedDict
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db.models import OuterRef, Prefetch, Q, Subquery
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.translation import gettext as _
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from xhtml2pdf import pisa

from billing.models import Invoice, InvoiceLineItem, Payment
from billing.utils.invoice_list_queryset import invoice_paid_date_subquery
from billing.utils.invoice_period import invoice_billing_cycles, invoice_payment_summaries
from billing.utils.joined_payment_service import get_contract_debt_payment_ids

TEXT, DATE, MONEY = 'text', 'date', 'money'
REPORT_FORMATS = ('pdf', 'xlsx')
# Conceptes que tenen columna pròpia a l'històric; la resta se sumen a «Altres»
MAX_CONCEPT_COLUMNS = 6


def _column(key, label, kind=TEXT):
    return {'key': key, 'label': label, 'kind': kind}


def _period_label(cycle):
    """Cicle facturat com a MM/AAAA o MM/AAAA - MM/AAAA."""
    if not cycle:
        return ''
    start = f"{cycle['start_month']:02d}/{cycle['start_year']}"
    end = f"{cycle['end_month']:02d}/{cycle['end_year']}"
    return start if start == end else f"{start} - {end}"


def _contract_header(contract):
    holder = contract.holder
    holder_name = ' '.join(part for part in [getattr(holder, 'name', None), getattr(holder, 'surname', None)] if part)
    address = ''
    supply_point = getattr(contract, 'supply_point_default', None)
    if supply_point and supply_point.address:
        address = str(supply_point.address)
    return [
        (_('Abonat'), f"{contract.token or contract.id} - {holder_name}".strip(' -')),
        (_('Adreça'), address),
    ]


def _invoice_reference(invoice):
    return invoice.serie_final or invoice.token or ''


def _sum_money(rows, key):
    return sum((row.get(key) or Decimal('0') for row in rows), Decimal('0'))


BLACK_FILL = PatternFill(start_color="FF000000", end_color="FF000000", fill_type="solid")
WHITE_BOLD_FONT = Font(color="FFFFFFFF", bold=True)


def write_xlsx_sheet(sheet, titles, rows, header_fill=None, header_font=None, start_row=0):
    """Escriu una taula (capçalera + files) amb el mateix format que la resta d'informes d'Excel.

    `start_row` és el nombre de files que es deixen buides a dalt. Retorna l'última fila escrita.
    """
    from statistics.views.reports_views import add_row, adjust_column_widths
    row = add_row(sheet, start_row, titles, fill=header_fill, font=header_font)
    first_data_row = row + 1
    for data in rows:
        row = add_row(sheet, row, data)
    # Els textos que comencen per = + - @ es desarien com a fórmula: es força el tipus text
    for sheet_row in sheet.iter_rows(min_row=first_data_row, max_row=row):
        for cell in sheet_row:
            if isinstance(cell.value, str) and cell.value[:1] in ('=', '+', '-', '@'):
                cell.data_type = 's'
    adjust_column_widths(sheet)
    return row


def invoice_contract_token(inv):
    """Token del contracte d'una factura (directe, de la sol·licitud de contracte o de la baixa); None si no en té."""
    if inv.contract:
        return inv.contract.token
    if inv.contract_request:
        return inv.contract_request.token
    if inv.contract_termination:
        return inv.contract_termination.contract.token
    return None


def limit_to_selected_contracts(contracts, invoices, data):
    """Limita contractes i factures als contractes i/o abonats triats (`contract_ids` / `person_ids`).

    Sense selecció torna els dos tal com són. Amb selecció, les factures sense contracte queden fora.
    """
    from contract.models import Contract
    from statistics.utils.report_filters import contract_multi_filter_q, get_multi_ids
    multi_ids = get_multi_ids(data)
    selection_q = contract_multi_filter_q(person_ids=multi_ids['person_ids'], contract_ids=multi_ids['contract_ids'])
    if not selection_q:
        return contracts, invoices
    contracts = contracts.filter(selection_q).distinct()
    selected_ids = list(contracts.values_list("id", flat=True))
    invoices = invoices.filter(
        Q(contract_id__in=selected_ids)
        | Q(contract_termination__contract_id__in=selected_ids)
        | Q(contract_request_id__in=Contract.objects.filter(
            id__in=selected_ids, contract_request__isnull=False,
        ).values("contract_request_id"))
    ).distinct()
    return contracts, invoices


def _contract_iban(contract):
    """IBAN del compte actual del contracte (si en té)."""
    payment = getattr(contract, 'payment', None)
    bank = getattr(payment, 'IBAN', None) if payment else None
    return (bank.iban if bank and bank.iban else '') or ''


def _invoice_iban(invoice, contract_iban=''):
    """IBAN de la factura: el compte amb què es va fer; si no en té, el del contracte."""
    if invoice:
        if invoice.payment_bank_id and invoice.payment_bank.iban:
            return invoice.payment_bank.iban
        if invoice.payment_iban_final:
            return invoice.payment_iban_final
    return contract_iban


def unpaid_report(contract):
    """Pagaments pendents del contracte, dels més antics als més nous.

    Són els mateixos que mostra el «Detall del deute», inclosos els terminis dels compromisos de pagament.
    """
    debt_ids, settleable_ids = get_contract_debt_payment_ids(contract)
    payments = list(
        Payment.objects.filter(id__in=debt_ids | settleable_ids)
        .select_related('status', 'invoice', 'invoice__payment_bank', 'commitment_deposit')
        .order_by('invoice__issue_date', 'commitment_deposit__start_date', 'due_date', 'id')
    )
    cycles = invoice_billing_cycles(
        Invoice.objects.filter(id__in={p.invoice_id for p in payments if p.invoice_id}))
    contract_iban = _contract_iban(contract)
    rows = []
    for payment in payments:
        invoice = payment.invoice
        commitment = payment.commitment_deposit
        rows.append({
            'issue_date': invoice.issue_date if invoice else (commitment.start_date if commitment else None),
            # Els terminis d'un compromís de pagament no tenen factura: surt el compromís
            'reference': _invoice_reference(invoice) if invoice else (
                f"{_('Compromís')} {commitment.token}" if commitment else ''),
            'period': _period_label(cycles.get(invoice.id)) if invoice else '',
            # Un termini de compromís no té factura: surt el compte del propi pagament, si en té
            'iban': _invoice_iban(invoice, payment.payment_bank or contract_iban),
            'due_date': payment.due_date,
            'amount': payment.amount,
            'status': payment.status.name if payment.status else '',
        })
    return {
        'title': _('Pagaments pendents'),
        'file_name': 'pending_payments',
        'header': _contract_header(contract),
        'columns': [
            _column('issue_date', _('Data fact.'), DATE), _column('reference', _('Factura')),
            _column('period', _('Període')), _column('iban', _('IBAN')),
            _column('due_date', _('Venciment'), DATE), _column('amount', _('Import'), MONEY),
            _column('status', _('Estat')),
        ],
        'rows': rows,
        'totals': {'amount': _sum_money(rows, 'amount')},
    }


def _concept_name(line):
    return (line.line_item_type.name if line.line_item_type_id and line.line_item_type else None) \
        or line.name or line.product_name or _('Altres')


def history_report(contract):
    """Totes les factures del contracte amb l'import per concepte, l'IVA i el cobrament."""
    from coredata.models import ConfigProject
    # Les prefactures no són facturació emesa: queden fora de l'històric
    pre_invoice_token = ConfigProject.objects.filter(token='invoice_status_pending_token').values_list('value', flat=True).first()
    invoices = Invoice.objects.filter(contract_id=contract.id, is_active=True, is_excluded=False)
    if pre_invoice_token:
        invoices = invoices.exclude(status__token=pre_invoice_token)
    invoices = list(
        invoices
        .select_related('status').annotate(paid_date=invoice_paid_date_subquery())
        .prefetch_related(Prefetch(
            'line_items', queryset=InvoiceLineItem.objects.filter(is_active=True).select_related('line_item_type')))
        .order_by('issue_date', 'id')
    )
    cycles = invoice_billing_cycles(Invoice.objects.filter(id__in=[i.id for i in invoices]))
    summaries = invoice_payment_summaries(invoices)

    # Conceptes ordenats per import total: els més grossos tenen columna pròpia
    concept_totals = OrderedDict()
    for invoice in invoices:
        for line in invoice.line_items.all():
            concept_totals[_concept_name(line)] = concept_totals.get(_concept_name(line), Decimal('0')) \
                + abs(Decimal(str(line.price or 0)))
    ranked = sorted(concept_totals, key=lambda name: concept_totals[name], reverse=True)
    own_concepts = ranked[:MAX_CONCEPT_COLUMNS]
    has_others = len(ranked) > MAX_CONCEPT_COLUMNS

    rows = []
    for invoice in invoices:
        row = {
            'issue_date': invoice.issue_date,
            'reference': _invoice_reference(invoice),
            'year': (cycles.get(invoice.id) or {}).get('end_year') or (invoice.issue_date.year if invoice.issue_date else ''),
            'period': _period_label(cycles.get(invoice.id)),
        }
        others = Decimal('0')
        tax = Decimal('0')
        for line in invoice.line_items.all():
            amount = Decimal(str(line.price or 0))
            tax += Decimal(str(line.tax_price or 0))
            name = _concept_name(line)
            if name in own_concepts:
                row['concept:' + name] = row.get('concept:' + name, Decimal('0')) + amount
            else:
                others += amount
        if has_others:
            row['concept:__others__'] = others
        row['tax'] = tax
        row['total'] = invoice.total_final
        payment_state = summaries.get(invoice.id, {}).get('payment_status')
        row['paid_date'] = invoice.paid_date
        row['status'] = (payment_state or {}).get('name') or (invoice.status.name if invoice.status else '')
        rows.append(row)

    columns = [
        _column('issue_date', _('Data fact.'), DATE), _column('reference', _('Factura')),
        _column('year', _('Exerc.')), _column('period', _('Període')),
    ]
    columns += [_column('concept:' + name, name, MONEY) for name in own_concepts]
    if has_others:
        columns.append(_column('concept:__others__', _('Altres'), MONEY))
    columns += [
        _column('tax', _('IVA'), MONEY), _column('total', _('Import'), MONEY),
        _column('paid_date', _('Data pag.'), DATE), _column('status', _('Estat')),
    ]
    totals = {col['key']: _sum_money(rows, col['key']) for col in columns if col['kind'] == MONEY}
    return {
        'title': _('Històric de facturacions'),
        'file_name': 'billing_history',
        'header': _contract_header(contract),
        'columns': columns,
        'rows': rows,
        'totals': totals,
    }


def summary_report(invoice_ids):
    """Una línia per factura (les filtrades al cercador de la descàrrega en massa)."""
    invoices = list(
        Invoice.objects.filter(id__in=invoice_ids).select_related('status')
        .annotate(paid_date=invoice_paid_date_subquery()).order_by('issue_date', 'id')
    )
    rows = [{
        'issue_date': invoice.issue_date,
        'reference': _invoice_reference(invoice),
        'customer': invoice.customer_final or '',
        'address': invoice.address_final or '',
        'status': invoice.status.name if invoice.status else '',
        'subtotal': invoice.subtotal_final,
        'total': invoice.total_final,
        'left_to_pay': invoice.left_to_pay,
        'paid_date': invoice.paid_date,
    } for invoice in invoices]
    columns = [
        _column('issue_date', _('Data fact.'), DATE), _column('reference', _('Factura')),
        _column('customer', _('Titular')), _column('address', _('Adreça')), _column('status', _('Estat')),
        _column('subtotal', _('Base'), MONEY), _column('total', _('Total'), MONEY),
        _column('left_to_pay', _('Pendent'), MONEY), _column('paid_date', _('Data pag.'), DATE),
    ]
    return {
        'title': _('Resum de factures'),
        'file_name': 'invoices_summary',
        'header': [(_('Factures'), str(len(rows)))],
        'columns': columns,
        'rows': rows,
        'totals': {key: _sum_money(rows, key) for key in ('subtotal', 'total', 'left_to_pay')},
    }


def _display(value, kind):
    """Valor tal com es mostra al PDF."""
    if value is None or value == '':
        return ''
    if kind == DATE and isinstance(value, (date, datetime)):
        return value.strftime('%d/%m/%Y')
    if kind == MONEY:
        text = f"{Decimal(value):,.2f}"
        return text.replace(',', '#').replace('.', ',').replace('#', '.')
    return str(value)


def _cell(value, kind):
    return {'text': _display(value, kind) or '\u00a0', 'right': kind == MONEY}


# Pes relatiu de cada tipus de columna; xhtml2pdf no reparteix bé l'ample si no s'indica
_WIDTH_WEIGHTS = {DATE: 9, MONEY: 8, TEXT: 12}
# Textos llargs: l'IBAN (24 caràcters) necessita ample propi perquè no se solapi amb la columna següent
_WIDE_TEXT_KEYS = {'customer': 22, 'address': 26, 'iban': 22, 'period': 15, 'reference': 14}


def _with_widths(columns):
    # Cada columna ha de cabre la paraula més llarga del títol (si no, se solapa amb la veïna)
    weights = [
        max(_WIDE_TEXT_KEYS.get(col['key'], _WIDTH_WEIGHTS[col['kind']]),
            1.3 * max((len(word) for word in str(col['label']).split()), default=0) + 1)
        for col in columns
    ]
    total = sum(weights)
    return [dict(col, width=max(1, round(weight * 100 / total))) for col, weight in zip(columns, weights)]


def render_report_pdf(report):
    columns = _with_widths(report['columns'])
    context = {
        'title': report['title'],
        'header': report['header'],
        'today': timezone.localdate().strftime('%d/%m/%Y'),
        'columns': columns,
        'rows': [[_cell(row.get(col['key']), col['kind']) for col in columns] for row in report['rows']],
        'totals': [_cell(report['totals'].get(col['key']), col['kind']) for col in columns],
        'has_totals': bool(report['totals']),
        'landscape': len(columns) > 7,
        'font_size': 8 if len(columns) <= 9 else 7,
    }
    buffer = BytesIO()
    result = pisa.CreatePDF(render_to_string('invoice_report_template.html', context), dest=buffer)
    if result.err:
        raise RuntimeError('PDF generation failed')
    return buffer.getvalue()


def render_report_xlsx(report):
    columns = report['columns']
    wb = Workbook()
    sheet = wb.active
    sheet.title = str(report['title'])[:31]
    rows = [[row.get(col['key']) for col in columns] for row in report['rows']]
    if report['totals']:
        rows.append([report['totals'].get(col['key']) if col['kind'] == MONEY else None for col in columns])
    # Primer la taula, perquè els títols de dalt no ampliïn la primera columna
    top_rows = len(report['header']) + 2
    last_row = write_xlsx_sheet(sheet, [col['label'] for col in columns], rows,
                                header_fill=BLACK_FILL, header_font=WHITE_BOLD_FONT, start_row=top_rows)
    sheet['A1'] = report['title']
    sheet['A1'].font = Font(bold=True, size=14)
    for offset, (label, value) in enumerate(report['header'], start=2):
        sheet[f'A{offset}'] = f"{label}: {value}"
    for index, col in enumerate(columns, start=1):
        for cell in sheet[get_column_letter(index)][top_rows + 1:last_row]:
            if col['kind'] == MONEY:
                cell.number_format = '#,##0.00'
                cell.alignment = Alignment(horizontal='right')
            elif col['kind'] == DATE:
                cell.number_format = 'DD/MM/YYYY'
    if report['totals']:
        for cell in sheet[last_row]:
            cell.font = Font(bold=True)
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def render_report(report, file_format):
    """Retorna (contingut, nom del fitxer) de l'informe en el format demanat."""
    if file_format not in REPORT_FORMATS:
        raise ValueError(f'Unsupported format: {file_format}')
    content = render_report_pdf(report) if file_format == 'pdf' else render_report_xlsx(report)
    name = f"{report['file_name']}_{timezone.localtime().strftime('%Y%m%d%H%M%S')}.{file_format}"
    return content, name


def save_temp_report(content, name, base_url, delay_seconds=2400):
    """Desa l'informe a un fitxer temporal i en torna l'URL (s'esborra al cap d'una estona)."""
    from statistics.utils.report_service import delete_file_later
    from urllib.parse import urljoin
    # Nom no endevinable: la ruta de media només exigeix un usuari actiu
    unique_name = f"{uuid.uuid4().hex}_{name}"
    saved_path = default_storage.save(f"tmp/invoice_reports/{unique_name}", ContentFile(content, name=unique_name))
    delete_file_later(saved_path, delay_seconds=delay_seconds)
    return urljoin(base_url, default_storage.url(saved_path))


def generate_pending_invoices_values_report(request, black_fill=None, white_bold_font=None, task=None):
    """Excel «Deute pendent»: deute per contracte i factures pendents, de tots els contractes o dels triats."""
    from coredata.models import ConfigProject
    from coredata.utils.workbook_utils import workbook_to_bytes
    from contract.models import Contract
    from statistics.utils.report_progress import report_progress
    from statistics.views.reports_views import save_report

    id = request.data.get('id', None)
    date_range = request.data.get('date_range', None)
    name = request.data.get('name', '')
    type_id = request.data.get('type_id', None)
    exploitation_id = request.data.get('exploitation_id', None)
    accounting_type = request.data.get('accounting_type', None)
    
    
    start_date = datetime.strptime(date_range[0], '%Y-%m-%dT%H:%M:%S.%fZ')
    end_date = datetime.strptime(date_range[1], '%Y-%m-%dT%H:%M:%S.%fZ')
    
    cutoff_date = end_date
    cancelled_issue_date_cutoff = end_date - timedelta(days=30)
    post_year_cutoff = end_date
    paid_status_token = ConfigProject.objects.get(token="payment_status_paid_token").value

    # Invoices issued on/before cutoff that were NOT paid during the period:
    # - include if no "paid" payments exist yet
    # - include if latest "paid" payment_date is AFTER the cutoff (paid later)
    # - exclude if latest "paid" payment_date is on/before cutoff (paid within period)
    payment_paid_token = ConfigProject.objects.get(token="payment_status_paid_token").value
    invoice_payoff_token = ConfigProject.objects.get(token="invoice_status_payoff_token").value
    invoice_pending_token = ConfigProject.objects.get(token="invoice_status_pending_token").value
    invoice_cancelled_token = ConfigProject.objects.get(token="invoice_status_cancelled_token").value
    payment_balance_token = ConfigProject.objects.get(token="payment_status_piggy_token").value
    payment_tokens = ConfigProject.objects.filter(
        token__in=[
            "payment_status_returned_token",
            "payment_status_pending_token",
            "payment_status_expired_token",
            "payment_status_endowment_token",
            "payment_status_irrecoverable_token"
            ]
    ).values_list("value", flat=True)
    invoices = (
        Invoice.objects.filter(
            type_final="F",
            issue_date__gte=start_date,
            issue_date__lte=cutoff_date,
        ).exclude(
            status__token__in=[invoice_payoff_token,invoice_pending_token]
        ).exclude(
            payments__status__token=payment_balance_token
        ).filter(
            Q(payments__payment_date__gt=cutoff_date, payments__status__token=payment_paid_token) | 
            Q(payments__status__token__in=payment_tokens)
        )
    )

    # Cancelled invoices handling (return invoices):
    # - Cancelled with issue_date < 2025-10-01 => ignore
    # - Cancelled with no return_token => ignore
    # - Cancelled with return_token => keep ONLY if the referenced invoice issue_date is post-2025 (>= 2026-01-01)
    print("invoices: ", invoices.count())
    invoices = invoices.annotate(
        return_invoice_issue_date=Subquery(
            Invoice.objects.filter(token=OuterRef("return_token"))
            .values("issue_date")[:1]
        )
    ).exclude(
        Q(status__token=invoice_cancelled_token)
        & (
            Q(issue_date__lt=cancelled_issue_date_cutoff)
            | Q(return_token__isnull=True)
            | Q(return_token__exact="")
            | Q(return_invoice_issue_date__isnull=True)
            | Q(return_invoice_issue_date__lte=post_year_cutoff)
        )
    )

    # Collect all related contract IDs from different invoice relationships.
    contract_ids = set(
        invoices.values_list("contract__id", flat=True).distinct()
    )
    contract_request_ids = set(
        Contract.objects.filter(
            contract_request__id__in=invoices.values_list(
                "contract_request__id", flat=True
            ).distinct()
        )
        .values_list("id", flat=True)
        .distinct()
    )
    contract_termination_ids = set(
        invoices.values_list(
            "contract_termination__contract__id", flat=True
        ).distinct()
    )

    all_contract_ids = (
        contract_ids | contract_request_ids | contract_termination_ids
    )

    contracts = Contract.objects.filter(id__in=all_contract_ids).distinct()

    # Contractes i/o abonats triats a la pantalla de l'informe (les factures sense contracte queden fora)
    contracts, invoices = limit_to_selected_contracts(contracts, invoices, request.data)

    # Deute acumulat per contracte (clau: token) i per abonat per a les factures sense contracte
    contract_debt = {}
    single_invoices = {}
    invoice_rows = []

    total_invoices = invoices.count()
    # El progrés cobreix els dos recorreguts: primer les factures i després els contractes.
    total_progress = total_invoices + contracts.count()
    for count, inv in enumerate(invoices, start=1):
        if count % 1000 == 0:
            print(f"processing invoice {count} out of {total_invoices}")
        report_progress(task, count, total_progress)
        contract_token = invoice_contract_token(inv)
        if contract_token is not None and not inv.contract and inv.contract_request:
            try:
                contract_token = Contract.objects.get(token=contract_token).token
            except Exception as e:
                print(f"error getting contract {contract_token}: {e}")
                continue
        if contract_token is not None:
            contract_debt[contract_token] = contract_debt.get(contract_token, 0) + inv.left_to_pay
        else:
            # Deute dels abonats les factures dels quals no van lligades a cap contracte
            customer_debt = single_invoices.get(inv.customer_token_final, {}).get("left_to_pay", 0) + inv.left_to_pay
            single_invoices[inv.customer_token_final] = {
                "exploitation": inv.exploitation.name if inv.exploitation else "",
                "customer_token_final": inv.customer_token_final,
                "customer_final": inv.customer_final,
                "left_to_pay": customer_debt,
            }
        payment = inv.payments.all().order_by('-payment_date').first()
        invoice_rows.append([
            contract_token or "",
            inv.customer_token_final,
            inv.serie_final,
            inv.issue_date.strftime('%d-%m-%Y') if inv.issue_date else "",
            inv.status.name,
            payment.payment_date.strftime('%d-%m-%Y') if payment and payment.payment_date and payment.status.token == payment_paid_token else "",
            inv.total_final,
            inv.left_to_pay,
        ])

    contract_rows = []
    for contract_count, contract in enumerate(contracts, start=1):
        if contract_count % 1000 == 0:
            print(f"processing contract {contract_count} out of {total_progress - total_invoices}")
        report_progress(task, total_invoices + contract_count, total_progress)
        contract_rows.append([
            contract.supply_point_default.connection.exploitation.name if contract.supply_point_default and contract.supply_point_default.connection and contract.supply_point_default.connection.exploitation else "",
            contract.token,
            str(contract.holder),
            contract.holder.token,
            contract_debt.get(contract.token, 0),
        ])
    # Abonats sense contracte, al mateix full de deute
    contract_rows += [
        [data["exploitation"], "", data["customer_final"], data["customer_token_final"], data["left_to_pay"]]
        for data in single_invoices.values()
    ]

    wb = Workbook()
    # La primera pestanya és la que crea el llibre: es reaprofita perquè no quedi una pàgina buida al davant
    contract_debt_sheet = wb.active
    contract_debt_sheet.title = _("Contractes amb deute")
    pending_invoices_sheet = wb.create_sheet(title=_("Factures pendents"))
    write_xlsx_sheet(
        pending_invoices_sheet,
        [_("Contracte"), _("NIF Abonat"), _("Núm Factura"), _("Data Factura"), _("Estat"), _("Data pagament"), _("Total Factura"), _("Total Pendent")],
        invoice_rows, header_fill=black_fill, header_font=white_bold_font)
    write_xlsx_sheet(
        contract_debt_sheet,
        [_("Explotació"), _("Contracte"), _("Abonat"), _("NIF Abonat"), _("Deute Pendent")],
        contract_rows, header_fill=black_fill, header_font=white_bold_font)

    filename = f"deute_pendent_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    response = HttpResponse(workbook_to_bytes(wb), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f"attachment; filename={filename}"
    document_id = save_report(content=wb, filename=filename, name=name, type_id=type_id)
    return response, document_id, None
