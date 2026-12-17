from django.utils.translation import gettext
from django.utils.translation import gettext as _
import datetime
import traceback
from io import BytesIO
from collections import defaultdict

import openpyxl
from openpyxl.cell import WriteOnlyCell
from openpyxl.utils import get_column_letter
from django.http import HttpResponse
from rest_framework import status
from rest_framework.response import Response

from billing.models import InvoiceLineItem, JoinedPayment, PaymentMovement
from coredata.models import ConfigProject
from logger.models import LogJoinedPaymentStatusChange
from pricing.models import AccountingPricing
from pricing.utils.accounting_service import (
    accounting_period_querysets,
    accounting_trace,
    generate_general_accounting,
    get_accounting_lines,
    _contract_exploitation_id,
    describe_debt_have,
    _line_title,
    _pad_account_code,
    _payment_contract,
)
from service.models import Exploitation
from statistics.views.reports_views import add_row, adjust_column_widths, save_report, jump_row
import logging

logger = logging.getLogger(__name__)



def _parse_report_date(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if 'T' in text:
        # Accept both ...Z and ...+00:00 / naive ISO datetimes.
        normalized = text.replace('Z', '+00:00')
        try:
            return datetime.datetime.fromisoformat(normalized)
        except ValueError:
            pass
        for fmt in ('%Y-%m-%dT%H:%M:%S.%fZ', '%Y-%m-%dT%H:%M:%SZ', '%Y-%m-%dT%H:%M:%S.%f', '%Y-%m-%dT%H:%M:%S'):
            try:
                return datetime.datetime.strptime(text, fmt)
            except ValueError:
                continue
    return datetime.datetime.strptime(text[:10], '%Y-%m-%d')


def generate_general_accounting_report(request, black_fill=None, white_bold_font=None, task=None):
    try:
        date_range = request.data.get('date_range', None)
        name = request.data.get('name', '')
        type_id = request.data.get('type_id', None)
        start_date_raw = request.data.get('start_date')
        end_date_raw = request.data.get('end_date')

        if not date_range and not start_date_raw:
            return Response({"error": "date range is required."}, status=status.HTTP_400_BAD_REQUEST), None, None

        # generate_general_accounting expects start_date/end_date as YYYY-MM-DD and loads its own data
        if date_range:
            start_dt = _parse_report_date(date_range[0])
            end_dt = _parse_report_date(date_range[1])
        else:
            start_dt = _parse_report_date(start_date_raw)
            end_dt = _parse_report_date(end_date_raw) if end_date_raw else start_dt

        if start_dt is None or end_dt is None:
            return Response({"error": "date range is required."}, status=status.HTTP_400_BAD_REQUEST), None, None

        if end_dt < start_dt:
            start_dt, end_dt = end_dt, start_dt

        request.data['start_date'] = start_dt.strftime('%Y-%m-%d')
        request.data['end_date'] = end_dt.strftime('%Y-%m-%d')

        content_file, document_format = generate_general_accounting(request)
        if content_file is None:
            return None, None, None

        stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        if document_format == 'csv':
            filename = f"{stamp}.csv"
            content_type = "text/csv"
        else:
            # Existing fixed-width SGT/XML export (unchanged).
            filename = f"{stamp}.txt"
            content_type = "text/plain"

        response = HttpResponse(content_file.getvalue(), content_type=content_type)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'

        document_id = save_report(
            content=content_file.getvalue(), filename=filename, name=name, type_id=type_id,
            start_date=start_dt, end_date=end_dt,
        )

        return response, document_id, None

    except Exception as e:
        logger.exception("Error inesperat")
        import traceback
        print("Error in generate_general_accounting_report: ", e)
        traceback.print_exc()
        return Response({"error": gettext("An unexpected error has occurred.")}, status=status.HTTP_500_INTERNAL_SERVER_ERROR), None, None


# ---------------------------------------------------------------------------
# Accounting traceability report
# ---------------------------------------------------------------------------

# The report recomputes the whole accounting export, so very long periods are
# refused instead of exhausting the worker.
TRACEABILITY_MAX_DAYS = 93


def _invoice_category_label(category):
    return {
        'normal': _("Normal"),
        'endowment': _("Dotació"),
        'irrecoverable': _("Incobrable"),
    }.get(category, category)


def _num(value):
    return round(float(value), 2) if value is not None else 0.0


def _date(value):
    return value.strftime('%d/%m/%Y') if value else ''


def _new_sheet(workbook, title, headers, fill, font):
    """Write-only sheet with a styled header: rows are streamed, not held in memory."""
    sheet = workbook.create_sheet(title=title)
    for index in range(1, len(headers) + 1):
        sheet.column_dimensions[get_column_letter(index)].width = 22
    cells = []
    for header in headers:
        cell = WriteOnlyCell(sheet, value=header)
        cell.fill = fill
        cell.font = font
        cells.append(cell)
    sheet.append(cells)
    return sheet


def _pricing_info(accounting_pricings):
    """pricing id -> account code / titles shown on every sheet."""
    info = {}
    for pricing in AccountingPricing.objects.filter(
        id__in=[p.id for p in accounting_pricings],
    ).select_related('accounting_concept', 'exploitation'):
        concept = pricing.accounting_concept
        info[pricing.id] = {
            'obj': pricing,
            'code': _pad_account_code(concept.token if concept else '', pricing.token),
            'title': _line_title(pricing),
            'return_title': _line_title(pricing, is_return=True),
            'name': pricing.name or '',
            'category': concept.category if concept else '',
            'add_subtotals': bool(concept and concept.type and concept.type.add_subtotals),
            'add_taxes': bool(concept and concept.type and concept.type.add_taxes),
        }
    return info


def _pricing_cells(info_by_id, pricing_id, is_return=False):
    info = info_by_id.get(pricing_id)
    if not info:
        return ['', '', '']
    return [
        info['code'],
        info['return_title'] if is_return else info['title'],
        info['name'],
    ]


def _side_cells(info, amount, return_category, **kwargs):
    """[side, debt, have] for an amount on a pricing, as the export writes it."""
    if not info:
        return ['', 0.0, 0.0]
    debt, have = describe_debt_have(info['obj'], amount, return_category, **kwargs)
    debt, have = round(debt, 2), round(have, 2)
    side = _("DEURE") if debt != 0 else (_("HAVER") if have != 0 else '')
    return [side, debt, have]


def _account_amount(info, subtotal, tax, total):
    """What a pricing declares of an object, from its account type."""
    if not info:
        return total
    if info['add_subtotals'] and info['add_taxes']:
        return total
    if info['add_subtotals']:
        return subtotal
    if info['add_taxes']:
        return tax
    return 0.0


def _invoice_contract_token(invoice):
    if invoice.contract_id and invoice.contract is not None:
        return invoice.contract.token or ''
    termination = invoice.contract_termination if invoice.contract_termination_id else None
    if termination is not None and termination.contract_id and termination.contract is not None:
        return termination.contract.token or ''
    return ''


def _payment_relation(payment, has_contract):
    if payment.invoice_id:
        return _("Cobrament de factura")
    if payment.commitment_deposit_id:
        return _("Dipòsit de compromís")
    if has_contract:
        return _("Només contracte")
    if payment.person_id:
        return _("Només persona")
    return _("Sense relació")


# A payment movement is tied to a grouped payment when it was created while the
# grouped payment was pending, or right after it was paid (the status log is
# written just before the movements, so the gap is a few seconds at most).
GROUPED_PAYMENT_JUST_PAID_WINDOW = datetime.timedelta(minutes=10)


def _grouped_payment_index(payment_ids):
    """payment id -> [(joined payment, status history)] for the payments given.

    The history is [(timestamp, status token)] sorted by time, rebuilt from the
    status change log; a grouped payment without logs only has its current status.
    """
    payment_ids = list(payment_ids)
    if not payment_ids:
        return {}
    through = JoinedPayment.payments.through
    links = through.objects.filter(
        payment_id__in=payment_ids, joinedpayment__is_active=True,
    ).values_list('payment_id', 'joinedpayment_id')
    joined_ids = {joined_id for _payment_id, joined_id in links}
    joined_by_id = {
        joined.id: joined for joined in JoinedPayment.objects.filter(id__in=joined_ids).select_related('status')
    }
    history = defaultdict(list)
    logs = LogJoinedPaymentStatusChange.objects.filter(
        object_id__in=joined_ids,
    ).values_list('object_id', 'timestamp', 'current_status__token').order_by('timestamp', 'id')
    for joined_id, timestamp, status_token in logs:
        history[joined_id].append((timestamp, status_token))
    index = defaultdict(list)
    for payment_id, joined_id in links:
        joined = joined_by_id.get(joined_id)
        if joined is not None:
            index[payment_id].append((joined, history.get(joined_id, [])))
    return index


def _grouped_payment_token(movement, candidates, pending_token, paid_token):
    """Token of the grouped payment a movement belongs to, '' when none applies."""
    moved_at = movement.timestamp
    for joined, history in sorted(candidates, key=lambda item: item[0].id, reverse=True):
        if joined.created_at and moved_at and moved_at < joined.created_at:
            continue
        past = [entry for entry in history if moved_at is None or entry[0] <= moved_at]
        if history and not past:
            continue
        if past:
            status_changed_at, status_token = past[-1]
        else:
            status_changed_at = joined.created_at
            status_token = joined.status.token if joined.status else None
        if status_token == pending_token:
            return joined.token or ''
        if (
            status_token == paid_token and movement.is_positive
            and moved_at is not None and status_changed_at is not None
            and moved_at - status_changed_at <= GROUPED_PAYMENT_JUST_PAID_WINDOW
        ):
            return joined.token or ''
    return ''


def generate_accounting_traceability_report(request, black_fill, white_bold_font, task=None):
    """Excel with every object behind the general accounting export.

    One tab each for invoices, invoice line items and payment movements, with
    the accounting pricing (account code + title) that claimed it. Objects
    that no pricing claims are listed too, flagged as not accounted.
    """
    try:
        name = request.data.get('name', '')
        type_id = request.data.get('type_id', None)
        date_range = request.data.get('date_range', None)
        start_raw = request.data.get('start_date')
        end_raw = request.data.get('end_date')
        if not date_range and not start_raw:
            return None, None, None
        if date_range:
            start_dt = _parse_report_date(date_range[0])
            end_dt = _parse_report_date(date_range[1])
        else:
            start_dt = _parse_report_date(start_raw)
            end_dt = _parse_report_date(end_raw) if end_raw else start_dt
        if start_dt is None or end_dt is None:
            return None, None, None
        start_date, end_date = start_dt.date(), end_dt.date()
        if end_date < start_date:
            start_date, end_date = end_date, start_date
        if (end_date - start_date).days + 1 > TRACEABILITY_MAX_DAYS:
            return Response(
                {"error": gettext("The date range can't exceed %(days)s days.") % {'days': TRACEABILITY_MAX_DAYS}},
                status=status.HTTP_400_BAD_REQUEST,
            ), None, None

        (
            accounting_pricings,
            invoices,
            endowment_invoices,
            irrecoverable_invoices,
            movements,
        ) = accounting_period_querysets(start_date, end_date)

        # Same pipeline as the accounting file, only observed.
        with accounting_trace() as trace:
            get_accounting_lines(
                accounting_pricings, invoices, movements,
                endowment_invoices, irrecoverable_invoices,
            )

        pricing_info = _pricing_info(accounting_pricings)
        exploitation_names = dict(Exploitation.objects.values_list('id', 'name'))
        not_accounted = _("SENSE COMPTE COMPTABLE")
        summary = defaultdict(lambda: {'count': 0, 'debt': 0.0, 'have': 0.0})

        def _summarize(tab, label, debt=0.0, have=0.0):
            data = summary[(tab, label)]
            data['count'] += 1
            data['debt'] += debt
            data['have'] += have

        select = (
            'exploitation', 'contract', 'contract_termination__contract',
            'status', 'origin',
        )
        wb = openpyxl.Workbook(write_only=True)
        invoice_tab = _("Factures")
        lineitem_tab = _("Línies de factura")
        payment_tab = _("Moviments de cobrament")
        payment_counter_tab = _("Moviments de cobrament (contrapartida)")
        invoice_sheet = _new_sheet(wb, invoice_tab, [
            _("Token"), _("Sèrie final"), _("Data d'emissió"), _("Explotació"), _("Categoria"),
            _("Compte comptable"), _("Títol"), _("Pricing comptable"), _("Tractament"),
            _("Contracte"), _("Titular"), _("Token titular"), _("Subtotal"),
            _("Total factura"), _("Import al compte"), _("Costat"), _("Deure"), _("Haver"),
            _("Data de moviment"), _("Estat"),
        ], black_fill, white_bold_font)
        lineitem_sheet = _new_sheet(wb, lineitem_tab, [
            _("Sèrie factura"), _("Data d'emissió"), _("Nom"), _("Producte"), _("Tipus de línia"),
            _("Compte comptable"), _("Títol"), _("Pricing comptable"),
            _("Explotació"), _("Unitats"), _("Preu unitari"), _("Subtotal"),
            _("% IVA"), _("Total IVA"), _("Total final"), _("Import al compte"),
            _("Costat"), _("Deure"), _("Haver"),
        ], black_fill, white_bold_font)
        payment_sheet = _new_sheet(wb, payment_tab, [
            _("Data de moviment"), _("Data de registre"), _("Compte comptable"), _("Títol"),
            _("Compte contrapartida"), _("Import"), _("Costat"), _("Deure"), _("Haver"),
            _("Costat contrapartida"), _("Deure contrapartida"), _("Haver contrapartida"),
            _("Explotació"), _("Positiu/Negatiu"),
            _("Mètode de pagament"), _("Compte bancari"), _("Relació"), _("Sèrie factura"),
            _("Contracte"), _("Titular"), _("Token titular"),
            _("Remesa"), _("Data d'enviament de la remesa"), _("Estat de la remesa"), _("Observacions"),
            _("Pagament agrupat"),
        ], black_fill, white_bold_font)
        for category, queryset in (
            ('normal', invoices),
            ('endowment', endowment_invoices),
            ('irrecoverable', irrecoverable_invoices),
        ):
            for invoice in queryset.select_related(*select).order_by('issue_date', 'id').iterator(chunk_size=2000):
                entries = [
                    entry for entry in trace.get(('invoice', invoice.id), ())
                    if entry.get('category') == category
                ]
                base = [
                    invoice.token or '', invoice.serie_final or '', _date(invoice.issue_date),
                    getattr(invoice.exploitation, 'name', '') or '', _invoice_category_label(category),
                ]
                tail = [
                    _invoice_contract_token(invoice) or _("Sense contracte"),
                    invoice.customer_final or '', invoice.customer_token_final or '',
                    _num(invoice.subtotal_final),
                ]
                if not entries:
                    invoice_sheet.append(base + ['', not_accounted, ''] + [''] + tail + [
                        _num(invoice.total_final), '', 0.0, 0.0, '',
                        getattr(invoice.status, 'name', '') or '',
                    ])
                    _summarize(invoice_tab, not_accounted)
                    continue
                for entry in entries:
                    sign = entry.get('sign') or 1
                    subtotal_final = _num(invoice.subtotal_final)
                    total_final = _num(invoice.total_final)
                    total = round(_account_amount(
                        pricing_info.get(entry['pricing_id']),
                        subtotal_final, round(total_final - subtotal_final, 2), total_final,
                    ) * sign, 2)
                    cells = _pricing_cells(pricing_info, entry['pricing_id'], is_return=sign < 0)
                    role = _("Declarada") if sign > 0 else _("Revertida")
                    side = _side_cells(
                        pricing_info.get(entry['pricing_id']), abs(total), 'invoice',
                        undeclared=sign < 0,
                        undeclare_declare_as=entry.get('undeclare_declare_as'),
                        undeclare_sign=entry.get('undeclare_sign'),
                    ) if sign < 0 else _side_cells(
                        pricing_info.get(entry['pricing_id']), total, 'invoice',
                    )
                    invoice_sheet.append(base + cells + [role] + tail + [
                        total_final * sign, total, *side, _date(entry.get('movement_date')),
                        getattr(invoice.status, 'name', '') or '',
                    ])
                    _summarize(invoice_tab, f"{cells[0]} {cells[1]}", side[1], side[2])

        line_items = InvoiceLineItem.objects.filter(
            invoice__in=invoices, is_active=True,
        ).select_related(
            'invoice', 'invoice__exploitation', 'product', 'line_item_type',
        ).order_by('invoice__issue_date', 'invoice_id', 'custom_order', 'id')
        for line_item in line_items.iterator(chunk_size=2000):
            invoice = line_item.invoice
            entries = trace.get(('lineitem', line_item.id), ())
            price = _num(line_item.price)
            tax_price = _num(line_item.tax_price)
            total = _num(line_item.total)
            base = [
                invoice.serie_final or '', _date(invoice.issue_date),
                line_item.name or line_item.product_name or '',
                getattr(line_item.product, 'name', None) or line_item.product_name or '',
                getattr(line_item.line_item_type, 'name', '') or '',
            ]
            tail = [
                getattr(invoice.exploitation, 'name', '') or '',
                line_item.units if line_item.units is not None else '',
                line_item.price_unit if line_item.price_unit is not None else '',
                price, _num(line_item.tax_percent), tax_price, total,
            ]
            if not entries:
                lineitem_sheet.append(base + ['', not_accounted, ''] + tail + [0.0, '', 0.0, 0.0])
                _summarize(lineitem_tab, not_accounted)
                continue
            for entry in entries:
                account_amount = round(_account_amount(
                    pricing_info.get(entry['pricing_id']), price, tax_price, total,
                ), 2)
                cells = _pricing_cells(pricing_info, entry['pricing_id'], is_return=total < 0)
                side = _side_cells(
                    pricing_info.get(entry['pricing_id']), account_amount, 'lineitem',
                )
                lineitem_sheet.append(base + cells + tail + [account_amount, *side])
                _summarize(lineitem_tab, f"{cells[0]} {cells[1]}", side[1], side[2])

        movement_qs = movements.select_related(
            'payment', 'payment__invoice', 'payment__invoice__contract',
            'payment__invoice__contract_request', 'payment__invoice__contract_termination__contract',
            'payment__invoice__exploitation', 'payment__commitment_deposit',
            'payment__contract', 'payment__contract__supply_point_default__connection',
            'payment__person', 'payment_type',
            'payment_remittance', 'payment_remittance__status',
        ).order_by('movement_date', 'id')
        grouped_payments = _grouped_payment_index({
            payment_id for payment_id in movements.values_list('payment_id', flat=True) if payment_id
        })
        pending_token = ConfigProject.objects.filter(
            token='joined_payment_status_pending_token').values_list('value', flat=True).first()
        paid_token = ConfigProject.objects.filter(
            token='joined_payment_status_paid_token').values_list('value', flat=True).first()
        for movement in movement_qs.iterator(chunk_size=2000):
            payment = movement.payment
            if payment is None:
                continue
            invoice = payment.invoice if payment.invoice_id else None
            contract = _payment_contract(payment)
            contract_token = getattr(contract, 'token', '') if contract is not None else ''
            if invoice is not None and invoice.exploitation_id:
                exploitation_id = invoice.exploitation_id
            else:
                exploitation_id = _contract_exploitation_id(contract)
            holder = payment.customer_final or (invoice.customer_final if invoice else '') or ''
            holder_token = (
                payment.customer_token_final or (invoice.customer_token_final if invoice else '') or ''
            )
            remittance = movement.payment_remittance
            entries = trace.get(('payment', movement.id), ())
            grouped_payment = _grouped_payment_token(
                movement, grouped_payments.get(movement.payment_id, ()), pending_token, paid_token,
            )
            amount = _num(payment.amount) if movement.is_positive else -_num(payment.amount)
            base = [_date(movement.movement_date), _date(movement.timestamp)]
            tail = [
                exploitation_names.get(exploitation_id, ''),
                _("Positiu") if movement.is_positive else _("Negatiu"),
                getattr(movement.payment_type, 'name', '') or '',
                movement.payment_bank or payment.payment_bank or '',
                _payment_relation(payment, contract is not None),
                invoice.serie_final if invoice else '',
                contract_token or '', holder, holder_token,
                remittance.token or '' if remittance is not None else '',
                _date(remittance.sent_at) if remittance is not None else '',
                getattr(remittance.status, 'name', '') or '' if remittance is not None else '',
            ]
            if not entries:
                payment_sheet.append(
                    base + ['', not_accounted, '', '', amount, '', 0.0, 0.0, '', 0.0, 0.0] + tail + ['', grouped_payment]
                )
                _summarize(payment_tab, not_accounted)
                continue
            for entry in entries:
                signed = _num(entry.get('amount'))
                cells = _pricing_cells(pricing_info, entry['pricing_id'], is_return=signed < 0)
                note = _("Sense pricing de cobrament propi (compte per defecte de caiguda)") \
                    if entry.get('used_fallback') else ''
                side = _side_cells(
                    pricing_info.get(entry['pricing_id']), signed, 'payment',
                    declare_as=entry.get('declare_as'),
                )
                counter_id = entry.get('counterpart_pricing_id')
                counter_declare_as = 'have'
                if entry.get('is_piggybank'):
                    # Piggy-bank movements counter on the configured pricing.
                    counter_id = entry.get('counter_pricing_id')
                    counter_declare_as = entry.get('counter_declare_as')
                    if counter_declare_as in (None, '', 'none'):
                        counter_id = None
                counter = _pricing_cells(pricing_info, counter_id)
                counter_side = _side_cells(
                    pricing_info.get(counter_id), signed, 'payment', declare_as=counter_declare_as,
                ) if counter_id in pricing_info else ['', 0.0, 0.0]
                payment_sheet.append(
                    base + cells[:2] + [counter[0], signed, *side, counter_side[0],
                                        counter_side[1], counter_side[2]] + tail + [note, grouped_payment]
                )
                _summarize(payment_tab, f"{cells[0]} {cells[1]}", side[1], side[2])
                if counter_id in pricing_info:
                    _summarize(
                        payment_counter_tab,
                        f"{counter[0]} {pricing_info[counter_id]['title']}",
                        counter_side[1], counter_side[2],
                    )

        summary_sheet = _new_sheet(
            wb, _("Resum"),
            [_("Pestanya"), _("Compte i títol"), _("Objectes"), _("Deure"), _("Haver")],
            black_fill, white_bold_font,
        )
        for (tab, label), data in sorted(summary.items()):
            summary_sheet.append([
                tab, label, data['count'], round(data['debt'], 2), round(data['have'], 2),
            ])

        # A write-only workbook can be saved once: hand over the bytes.
        buffer = BytesIO()
        wb.save(buffer)

        filename = f"tracabilitat_comptable_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
        document_id = save_report(
            content=buffer.getvalue(), filename=filename, name=name, type_id=type_id,
            start_date=start_dt, end_date=end_dt,
        )
        return None, document_id, filename
    except Exception as e:
        logger.exception("Error in generate_accounting_traceability_report")
        traceback.print_exc()
        return None, None, None
