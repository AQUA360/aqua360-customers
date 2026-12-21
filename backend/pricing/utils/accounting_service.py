from collections import defaultdict, OrderedDict
from contextlib import contextmanager
import contextvars
from datetime import datetime
import json
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils.translation import gettext as _
from billing.models import Invoice, InvoiceLineItem, PaymentMovement
from contract.models import Contract, ContractUseType, PaymentType
from coredata.models import Bank, ConfigProject
from coredata.utils.other_utils import round_ceil
from pricing.utils.accounting_signals import SOURCE_DAILY_DOCUMENT, emit_accounting_lines
from pricing.models import (
    AccountingConcept,
    AccountingConfig,
    AccountingCostCenter,
    AccountingPricing,
    LineItemType,
    PriceInterval,
    PriceRate,
    PriceVariableInterval,
    Product,
    ProductOrigin,
)
from service.models import Company, Exploitation


_ACCOUNTING_TRACE = contextvars.ContextVar('accounting_trace', default=None)


class TraceEntry:
    """One pricing claim on an invoice / line / movement.

    Slotted instead of a dict: a period can hold millions of claims and a
    slotted object is several times smaller. Unset fields read as None.
    """

    __slots__ = (
        'pricing_id', 'role', 'sign', 'category', 'movement_date',
        'undeclare_declare_as', 'undeclare_sign', 'counterpart_pricing_id',
        'used_fallback', 'amount', 'register_key', 'declare_as',
        'is_piggybank', 'counter_pricing_id', 'counter_declare_as',
    )

    def __init__(self, **info):
        for name in self.__slots__:
            setattr(self, name, info.pop(name, None))
        if info:
            raise TypeError(f"Unknown trace fields: {sorted(info)}")

    def get(self, name, default=None):
        value = getattr(self, name, None)
        return default if value is None else value

    def __getitem__(self, name):
        return getattr(self, name)


@contextmanager
def accounting_trace():
    """Record which accounting pricings claim each invoice / line / movement.

    Inside this context the matching code appends one TraceEntry per claim to
    the yielded dict, keyed by (kind, object_id) with kind in 'invoice',
    'lineitem' and 'payment'. Outside it, tracing is a no-op and the
    generated lines are exactly the same.
    """
    store = defaultdict(list)
    token = _ACCOUNTING_TRACE.set(store)
    try:
        yield store
    finally:
        _ACCOUNTING_TRACE.reset(token)


def _trace(kind, object_id, **info):
    store = _ACCOUNTING_TRACE.get()
    if store is not None:
        store[(kind, object_id)].append(TraceEntry(**info))


IVA_VALUES_TEMPLATE = {
    '0.00': {'base': 0.00, 'tax': 0.00},
    '10.00': {'base': 0.00, 'tax': 0.00},
    '21.00': {'base': 0.00, 'tax': 0.00},
    '50.00': {'base': 0.00, 'tax': 0.00},
}


def _empty_iva_values():
    return {percent: dict(amounts) for percent, amounts in IVA_VALUES_TEMPLATE.items()}


def _sum_iva_values(iva_values, field):
    return round_ceil(sum(amounts[field] for amounts in iva_values.values()))


def _as_float(value, negative = False):
    flip = 1 if not negative else -1
    if value is None:
        return 0.00
    if isinstance(value, Decimal):
        result = round_ceil(float(value) * flip)
    else:
        result = round_ceil(float(value) * flip)
    # Keep plain 0.0 so formatting never emits "-0.000000".
    return 0.00 if result == 0 else result


def _iva_percent_key(percent):
    if percent is None:
        return '0.00'
    return f"{_as_float(round_ceil(percent)):.2f}"


def _empty_iva_accumulator():
    """Per-percent base/tax totals built from per-line rounded amounts."""
    return defaultdict(lambda: {'base': Decimal('0'), 'tax': Decimal('0')})


def _rounded_money(value):
    """Same 2-decimal rounding used when invoices store price/tax_price."""
    return Decimal(str(round_ceil(value)))


def _add_iva_amount(accumulator, percent_key, base=0, tax=0, sign=1):
    entry = accumulator[percent_key]
    signed = Decimal(sign)
    entry['base'] += signed * _rounded_money(base)
    entry['tax'] += signed * _rounded_money(tax)


def _merge_iva_amounts(dest, source, sign=1):
    signed = Decimal(sign)
    for percent_key, amounts in (source or {}).items():
        if isinstance(amounts, dict):
            base = amounts.get('base', 0)
            tax = amounts.get('tax', 0)
        else:
            # Legacy accumulator stored only the taxable base.
            base = amounts
            tax = 0
        entry = dest[percent_key]
        entry['base'] += signed * _decimal_amount(base)
        entry['tax'] += signed * _decimal_amount(tax)


def get_accounting_lines(accounting_pricings, invoices, movements, endowment_invoices=None, irrecoverable_invoices=None):
    #
    # CATEGORIES
    # 'invoice': HANDLES INVOICES AS A WHOLE
    #   normal: issue_date, split by origins and contract use types
    #   endowment: endowment_date, optionally subtracted from the normal line
    #   irrecoverable: irrecoverable_date, optionally subtracted from endowment
    #     (or from normal when no endowment pricing matches)
    #   separate_by_origin: invoices still share that pricing, but the
    #     generated line is split by invoice origin and the origin name
    #     is appended to the title
    # 'lineitems': HANDLES INVOICE LINES DEPENDING ON RELATIONS IN ACCOUNTING PRICING
    #   Specific pricings match by product + interval / line-item type /
    #   price rate (most specific wins). covers_undeclared is last resource
    #   for any line not claimed by a specific pricing (REST / catch-all),
    #   even with empty product relations. Scoped by exploitation.
    # 'payment': HANDLES PAYMENT MOVEMENTS AS A WHOLE
    #   match by payment_type, national/foreign IBAN, incoming/outgoing,
    #   invoice_category and, for a BANK_PAYMENT-only pricing, payment_origin.
    #   Empty payment_origin handles box office and post office. A single
    #   origin is more specific. A BANK_PAYMENT movement with no origin
    #   counts as box office. is_default or covers_undeclared is last resource.
    #   When separate_by_type, lines are split by payment type and the payment
    #   type name is appended to the title (same idea as invoice origin).
    #   is_default only claims leftover movements; it never forces that split.
    #   grouped_lines sums by movement_date (and payment_type when
    #   separate_by_type). When separate_by_payment_origin,
    #   BANK_PAYMENT lines are also summed by movement origin and that
    #   origin name is appended to the title. When separate_by_sign,
    #   positive cobraments and negative returns stay on separate summed
    #   lines (return title when negative) instead of netting. Otherwise
    #   one line per movement.
    #   That payment account is declared as debt. The same total is also
    #   declared as have on the original invoice/clients account, using the
    #   payment line's name and the same split (one have line per payment
    #   line). Commitment-deposit payments (no invoice) still get that have
    #   on the matched clients account via the commitment contract.
    #   counterpart_accounting_pricing on the payment pricing redirects that
    #   have to the selected pricing's account instead of the invoice match.
    #   cost_center_on_counterpart also puts the payment pricing cost center
    #   on that have/counterpart line (default: only the payment line has it).
    #   declared_as_on_counterpart reuses this pricing's declare-as title on
    #   the counterpart line and related additional lines (and, when set on
    #   the counterpart/clients pricing, also on the paired payment bank line).
    #   Piggy-bank payments follow AccountingConfig (movement debt/have +
    #   sign, optional counter on a selected pricing). When
    #   include_piggy_status_payments is on, status payment_status_piggy_token
    #   movements are treated as piggy-bank even with invoice/commitment/BALANCE.
    #   When payment lines are not grouped, debt stays one per movement
    #   while have is still summed by movement_date (and payment type when
    #   is_default) under the payment line's name.
    #   When an endowment/irrecoverable invoice is collected and there is no
    #   payment pricing for that invoice_category, the movement falls back to
    #   a normal payment pricing. The paid amount is also undeclared from the
    #   matching endowment/irrecoverable invoice pricing (with additional
    #   lines). If that pricing has undeclare_previous and
    #   restore_previous_on_payment, the previous tier (normal for endowment;
    #   endowment then normal for irrecoverable) is restored for the paid
    #   amount, and the payment have lands on that previous clients account.
    #   With restore_previous_on_payment=False, only the endowment/irrecoverable
    #   reversal (+ additional lines) and the bank payment line are emitted.
    #   Those reversal/restore lines share the payment register_key.
    #
    # OUTPUT ORDER: invoice registers (clients + taxes + lineitems /
    #   shared undeclares, contiguous by register_key) -> payment pairs
    #   (fallback undeclare/restore + have then payment, grouped by register_key).
    # Within a register, clients (taxes+subtotals) come before tax /
    #   lineitem lines. is_default pricings stay first inside that group.
    #
    if hasattr(accounting_pricings, 'select_related'):
        accounting_pricings = accounting_pricings.select_related(
            'accounting_concept',
            'accounting_concept__type',
            'accounting_cost_center',
            'exploitation',
        ).prefetch_related(
            'products',
            'price_rates',
            'line_item_types',
            'price_intervals',
            'price_variables',
            'origins',
            'contract_types',
            'payment_types',
            'aditional_lines',
            'aditional_lines__accounting_concept',
            'aditional_lines__accounting_concept__type',
        ).order_by(
            'accounting_concept__category',
            '-is_default',
            'id',
        )

    invoice_amounts, undeclare_amounts = _group_invoice_amounts(
        accounting_pricings,
        invoices,
        endowment_invoices,
        irrecoverable_invoices,
    )
    lineitem_amounts = _group_lineitem_amounts(accounting_pricings, invoices)
    (
        payment_amounts,
        payment_debt_amounts,
        payment_restore_amounts,
        payment_undeclare_amounts,
        payment_counter_amounts,
    ) = _group_payment_amounts(accounting_pricings, movements)
    _merge_invoice_amount_groups(undeclare_amounts, payment_undeclare_amounts)

    iva_accountings = AccountingPricing.objects.filter(
        is_active=True,
        accounting_concept__category='invoice',
        accounting_concept__type__add_taxes=True,
    )

    invoice_lines = []
    undeclare_lines = []
    payment_restore_lines = []
    lineitem_lines = []
    payment_debt_lines = []
    payment_lines = []
    for accounting_pricing in accounting_pricings:
        concept = accounting_pricing.accounting_concept
        iva_accounting = iva_accountings.filter(exploitation=accounting_pricing.exploitation, accounting_concept__type__add_subtotals=False).first()
        main_accounting = iva_accountings.filter(exploitation=accounting_pricing.exploitation, accounting_concept__type__add_subtotals=True, is_default=True).first()
        if not concept or not concept.is_active:
            continue

        category = concept.category
        if category == 'invoice':
            invoice_lines.extend(_expand_with_additional_lines(
                accounting_pricing,
                _get_invoice_category_lines(
                    accounting_pricing,
                    invoice_amounts.get(accounting_pricing.id),
                    iva_accounting,
                    main_accounting,
                ),
            ))
            undeclare_lines.extend(_expand_with_additional_lines(
                accounting_pricing,
                _get_invoice_category_lines(
                    accounting_pricing,
                    undeclare_amounts.get(accounting_pricing.id),
                    iva_accounting,
                    main_accounting,
                    require_values=True,
                    undeclared=True,
                ),
            ))
            payment_restore_lines.extend(_expand_with_additional_lines(
                accounting_pricing,
                _get_invoice_category_lines(
                    accounting_pricing,
                    payment_restore_amounts.get(accounting_pricing.id),
                    iva_accounting,
                    main_accounting,
                    require_values=True,
                    return_category='payment',
                ),
            ))
            for entry in payment_debt_amounts.get(accounting_pricing.id, ()):
                debt_line = _get_payment_debt_line(
                    accounting_pricing,
                    entry.get('total'),
                    main_accounting,
                    line_name=entry.get('line_name'),
                    movement_date=entry.get('movement_date'),
                    declare_as=entry.get('declare_as') or 'have',
                    register_key=entry.get('register_key'),
                    concept_override=_bucket_concept_override(entry),
                    cost_center_code=entry.get('cost_center_code'),
                    share_declared_as_title=entry.get('share_declared_as_title'),
                )
                if debt_line:
                    payment_debt_lines.extend(_expand_with_additional_lines(
                        accounting_pricing,
                        [debt_line],
                    ))
        elif category == 'lineitem':
            new_lines = _get_lineitem_category_lines(
                accounting_pricing,
                lineitem_amounts.get(accounting_pricing.id),
                iva_accounting,
                main_accounting,
            )
            if new_lines:
                lineitem_lines.extend(_expand_with_additional_lines(
                    accounting_pricing,
                    new_lines,
                ))
        elif category == 'payment':
            payment_lines.extend(_expand_with_additional_lines(
                accounting_pricing,
                _get_payment_category_lines(
                    accounting_pricing,
                    payment_amounts.get(accounting_pricing.id),
                    iva_accounting,
                    main_accounting,
                ),
            ))
            # Counterpart may target a payment pricing (e.g. bank 572), not only invoice.
            for entry in payment_debt_amounts.get(accounting_pricing.id, ()):
                debt_line = _get_payment_debt_line(
                    accounting_pricing,
                    entry.get('total'),
                    main_accounting,
                    line_name=entry.get('line_name'),
                    movement_date=entry.get('movement_date'),
                    declare_as=entry.get('declare_as') or 'have',
                    register_key=entry.get('register_key'),
                    concept_override=_bucket_concept_override(entry),
                    cost_center_code=entry.get('cost_center_code'),
                    share_declared_as_title=entry.get('share_declared_as_title'),
                )
                if debt_line:
                    payment_debt_lines.extend(_expand_with_additional_lines(
                        accounting_pricing,
                        [debt_line],
                    ))

    # Piggy-bank counters / explicit counterparts may point at any pricing.
    emitted_pricing_ids = {p.id for p in accounting_pricings}
    for pricing_id, entries in (payment_counter_amounts or {}).items():
        if pricing_id in emitted_pricing_ids:
            continue
        counter_pricing = AccountingPricing.objects.filter(
            id=pricing_id,
            is_active=True,
        ).select_related(
            'accounting_concept',
            'accounting_concept__type',
            'exploitation',
        ).first()
        if not counter_pricing or not counter_pricing.accounting_concept:
            continue
        main_accounting = iva_accountings.filter(
            exploitation=counter_pricing.exploitation,
            accounting_concept__type__add_subtotals=True,
            is_default=True,
        ).first()
        for entry in entries:
            counter_line = _get_payment_debt_line(
                counter_pricing,
                entry.get('total'),
                main_accounting,
                line_name=entry.get('line_name'),
                movement_date=entry.get('movement_date'),
                declare_as=entry.get('declare_as') or 'have',
                register_key=entry.get('register_key'),
                concept_override=_bucket_concept_override(entry),
                cost_center_code=entry.get('cost_center_code'),
                share_declared_as_title=entry.get('share_declared_as_title'),
            )
            if counter_line:
                payment_debt_lines.extend(_expand_with_additional_lines(
                    counter_pricing,
                    [counter_line],
                ))

    for accounting_pricing in accounting_pricings:
        for entry in (payment_counter_amounts or {}).get(accounting_pricing.id, ()):
            main_accounting = iva_accountings.filter(
                exploitation=accounting_pricing.exploitation,
                accounting_concept__type__add_subtotals=True,
                is_default=True,
            ).first()
            counter_line = _get_payment_debt_line(
                accounting_pricing,
                entry.get('total'),
                main_accounting,
                line_name=entry.get('line_name'),
                movement_date=entry.get('movement_date'),
                declare_as=entry.get('declare_as') or 'have',
                register_key=entry.get('register_key'),
                concept_override=_bucket_concept_override(entry),
                cost_center_code=entry.get('cost_center_code'),
                share_declared_as_title=entry.get('share_declared_as_title'),
            )
            if counter_line:
                payment_debt_lines.extend(_expand_with_additional_lines(
                    accounting_pricing,
                    [counter_line],
                ))

    # Counterpart targets not covered above (e.g. lineitem pricing selected as counterpart).
    for pricing_id, entries in (payment_debt_amounts or {}).items():
        if pricing_id in emitted_pricing_ids:
            continue
        counterpart_pricing = AccountingPricing.objects.filter(
            id=pricing_id,
            is_active=True,
        ).select_related(
            'accounting_concept',
            'accounting_concept__type',
            'exploitation',
        ).first()
        if not counterpart_pricing or not counterpart_pricing.accounting_concept:
            continue
        main_accounting = iva_accountings.filter(
            exploitation=counterpart_pricing.exploitation,
            accounting_concept__type__add_subtotals=True,
            is_default=True,
        ).first()
        for entry in entries:
            debt_line = _get_payment_debt_line(
                counterpart_pricing,
                entry.get('total'),
                main_accounting,
                line_name=entry.get('line_name'),
                movement_date=entry.get('movement_date'),
                declare_as=entry.get('declare_as') or 'have',
                register_key=entry.get('register_key'),
                concept_override=_bucket_concept_override(entry),
                cost_center_code=entry.get('cost_center_code'),
                share_declared_as_title=entry.get('share_declared_as_title'),
            )
            if debt_line:
                payment_debt_lines.extend(_expand_with_additional_lines(
                    counterpart_pricing,
                    [debt_line],
                ))

    invoice_lines.sort(key=lambda line: 0 if line.get('is_invoice') else 1)
    undeclare_lines.sort(key=lambda line: 0 if line.get('is_invoice') else 1)
    payment_restore_lines.sort(key=lambda line: 0 if line.get('is_invoice') else 1)

    # One register per invoice declaration (clients + taxes + lineitems),
    # including undeclare_previous reversals from endowment/irrecoverable.
    # Payments already carry register_key so each movement/counterpart pair is unique.
    for line in invoice_lines:
        line['register_key'] = (
            'invoice',
            line.get('invoice_category') or _INVOICE_CATEGORY_NORMAL,
        )
    for line in lineitem_lines:
        line['register_key'] = ('invoice', _INVOICE_CATEGORY_NORMAL)

    # Payment-fallback undeclare/restore lines already carry the payment
    # register_key; keep them with the payment pair. Date-based undeclares
    # share the new invoice declaration register.
    payment_linked_lines = []
    invoice_undeclare_lines = []
    for line in undeclare_lines:
        if _is_payment_register_key(line.get('register_key')):
            payment_linked_lines.append(line)
            continue
        share_category = line.get('register_share_category')
        if share_category:
            line['register_key'] = ('invoice', share_category)
        else:
            line['register_key'] = (
                'undeclare',
                line.get('invoice_category') or _INVOICE_CATEGORY_NORMAL,
            )
        invoice_undeclare_lines.append(line)

    invoice_restore_lines = []
    for line in payment_restore_lines:
        if _is_payment_register_key(line.get('register_key')):
            payment_linked_lines.append(line)
            continue
        line['register_key'] = (
            'restore',
            line.get('invoice_category') or _INVOICE_CATEGORY_NORMAL,
        )
        invoice_restore_lines.append(line)

    # Register numbers are assigned in file order. The is_invoice sort above
    # would otherwise emit every clients line (normal + endowment + …) before
    # any tax line, and lineitems are built in a later list — so the shared
    # ('invoice', category) key must be regrouped here to keep each register
    # contiguous (clients → taxes → lineitems / shared undeclares).
    invoice_block = _group_lines_by_register_key(
        invoice_lines
        + invoice_undeclare_lines
        + invoice_restore_lines
        + lineitem_lines
    )

    all_lines = (
        invoice_block
        + _interleave_payment_register_lines(
            payment_linked_lines + _merge_payment_counterpart_lines(payment_debt_lines),
            payment_lines,
        )
    )
    return _group_iva_lines_by_biggest_cost_center(all_lines)


def _is_iva_only_line(line):
    return bool(line.get('iva_accounting')) and _as_float(line.get('subtotal')) == 0


def _iva_line_size(line):
    return (
        abs(_sum_iva_values(line.get('iva') or _empty_iva_values(), 'base')),
        abs(_as_float(line.get('total'))),
    )


def _iva_group_key(line):
    return (
        line.get('register_key'),
        line.get('accounting_concept'),
        line.get('accounting_pricing'),
        line.get('accounting_pricing_name'),
        bool(line.get('undeclared')),
        line.get('return_category'),
        line.get('declare_as'),
        line.get('movement_date'),
        line.get('use_register_date'),
    )


def _iva_cost_center_signature(line):
    """What tells IVA lines of one account apart: the exploitation they belong
    to, its clients (main) account for the IR02 block and the cost center."""
    main_accounting = line.get('main_accounting')
    return (
        getattr(line.get('exploitation'), 'id', None),
        getattr(main_accounting, 'id', None),
        line.get('cost_center_code'),
    )


def _merge_iva_line_into(target, source):
    target_iva = target.get('iva') or _empty_iva_values()
    for percent, amounts in (source.get('iva') or {}).items():
        entry = target_iva.setdefault(percent, {'base': 0.00, 'tax': 0.00})
        entry['base'] = _as_float(_as_float(entry.get('base')) + _as_float(amounts.get('base')))
        entry['tax'] = _as_float(_as_float(entry.get('tax')) + _as_float(amounts.get('tax')))
    target['iva'] = target_iva
    target['subtotal'] = _as_float(_as_float(target.get('subtotal')) + _as_float(source.get('subtotal')))
    target['total'] = _as_float(_as_float(target.get('total')) + _as_float(source.get('total')))


def _group_iva_lines_by_biggest_cost_center(lines):
    """Optional (AccountingConfig.group_iva_by_biggest_cost_center).

    IVA-only lines that share register, account and title but come from
    different cost centers (exploitation / clients account) are summed into
    one line that keeps the cost center, exploitation and clients account of
    the biggest of them. The merged line stays at
    the position of the biggest one.
    """
    by_exploitation, default = _accounting_config_snapshots_by_exploitation()

    def _enabled(line):
        exploitation = line.get('exploitation')
        config = _config_for_exploitation(
            by_exploitation, default, getattr(exploitation, 'id', None),
        )
        return bool(config.get('group_iva_by_biggest_cost_center'))

    groups = OrderedDict()
    for line in lines:
        if _is_iva_only_line(line) and _enabled(line):
            groups.setdefault(_iva_group_key(line), []).append(line)

    replaced = {}
    dropped = set()
    for group in groups.values():
        if len({_iva_cost_center_signature(line) for line in group}) < 2:
            continue
        biggest = max(group, key=_iva_line_size)
        merged = dict(biggest)
        merged['iva'] = {
            percent: dict(amounts)
            for percent, amounts in (biggest.get('iva') or {}).items()
        }
        for line in group:
            if line is not biggest:
                _merge_iva_line_into(merged, line)
                dropped.add(id(line))
        replaced[id(biggest)] = merged

    if not dropped:
        return lines
    return [
        replaced.get(id(line), line)
        for line in lines
        if id(line) not in dropped
    ]


_INVOICE_CATEGORY_NORMAL = 'normal'
_INVOICE_CATEGORY_ENDOWMENT = 'endowment'
_INVOICE_CATEGORY_IRRECOVERABLE = 'irrecoverable'

_INVOICE_CATEGORY_ALIASES = {
    'normal': _INVOICE_CATEGORY_NORMAL,
    'endowment': _INVOICE_CATEGORY_ENDOWMENT,
    'endownment': _INVOICE_CATEGORY_ENDOWMENT,
    'irrecoverable': _INVOICE_CATEGORY_IRRECOVERABLE,
    'irrecuperable': _INVOICE_CATEGORY_IRRECOVERABLE,
}


def _normalize_invoice_category(value):
    if not value:
        return _INVOICE_CATEGORY_NORMAL
    key = str(value).strip().lower()
    return _INVOICE_CATEGORY_ALIASES.get(key, key)


def _empty_invoice_bucket():
    return {
        'subtotal': Decimal('0'),
        'total': Decimal('0'),
        'iva_bases': _empty_iva_accumulator(),
        'invoice_count': 0,
    }


def _invoice_spec(accounting_pricing, main_accounting=None):
    """Origins and contract types together are more specific than either one.

    A pricing with neither filter is the base line: invoices that match no
    specific line of the same category land here.
    """
    origin_ids = {origin.id for origin in accounting_pricing.origins.all()}
    contract_type_ids = {contract_type.id for contract_type in accounting_pricing.contract_types.all()}
    concept = accounting_pricing.accounting_concept
    accounting_type = concept.type if concept else None
    add_subtotals = bool(accounting_type and accounting_type.add_subtotals)
    add_taxes = bool(accounting_type and accounting_type.add_taxes)
    own_rules = _normalize_concept_token_rules(
        getattr(accounting_pricing, 'concept_token_rules', None)
    )
    main_rules = []
    if (
        main_accounting
        and main_accounting.id != accounting_pricing.id
        and not (add_taxes and add_subtotals)
    ):
        # IVA (and similar) lines inherit the clients-account split so counterpart stays paired.
        main_rules = _normalize_concept_token_rules(
            getattr(main_accounting, 'concept_token_rules', None)
        )
    return {
        'id': accounting_pricing.id,
        'level': int(bool(origin_ids)) + int(bool(contract_type_ids)),
        'exploitation_id': accounting_pricing.exploitation_id,
        'origin_ids': origin_ids,
        'contract_type_ids': contract_type_ids,
        'category': _normalize_invoice_category(accounting_pricing.invoice_category),
        'undeclare_previous': bool(accounting_pricing.undeclare_previous),
        'restore_previous_on_payment': bool(
            getattr(accounting_pricing, 'restore_previous_on_payment', True)
        ),
        'undeclare_declare_as': _normalize_declare_as(
            getattr(accounting_pricing, 'undeclare_declare_as', None),
            fallback=_DECLARE_DEBT,
        ),
        'undeclare_sign': _normalize_sign(
            getattr(accounting_pricing, 'undeclare_sign', None),
            fallback=_SIGN_NEGATIVE,
        ),
        'has_taxes_and_subtotals': add_taxes and add_subtotals,
        'separate_by_origin': bool(
            accounting_pricing.separate_by_origin and accounting_pricing.grouped_lines
        ),
        'concept_token_rules': own_rules,
        'main_concept_token_rules': main_rules,
        'name': _line_title(accounting_pricing),
        'return_name': _line_title(accounting_pricing, is_return=True),
        'declared_as_on_counterpart': bool(
            getattr(accounting_pricing, 'declared_as_on_counterpart', False)
        ),
    }


def _invoice_matches_spec(spec, row):
    if spec['exploitation_id'] and row['exploitation_id'] != spec['exploitation_id']:
        return False
    if spec['origin_ids'] and row['origin_id'] not in spec['origin_ids']:
        return False
    if spec['contract_type_ids'] and row['use_type_id'] not in spec['contract_type_ids']:
        return False
    return True


def _spec_filter_key(spec):
    return (
        spec['exploitation_id'],
        frozenset(spec['origin_ids']),
        frozenset(spec['contract_type_ids']),
    )


def _matching_specs(specs, row):
    """Pricings that should receive this invoice.

    The most specific origin/contract-type filter wins. Every pricing that
    shares that exact filter (for example a subtotal account and a tax
    account) receives the invoice. A less specific line, including the
    base line, does not.
    """
    matched = [spec for spec in specs or () if _invoice_matches_spec(spec, row)]
    if not matched:
        return []
    best_level = max(spec['level'] for spec in matched)
    best = [spec for spec in matched if spec['level'] == best_level]
    best.sort(key=lambda spec: (spec['exploitation_id'] is None, spec['id']))
    winner_key = _spec_filter_key(best[0])
    return [spec for spec in best if _spec_filter_key(spec) == winner_key]


def _load_invoice_rows(invoices):
    if not hasattr(invoices, 'annotate'):
        return []
    return list(
        invoices.annotate(
            use_type_id=Coalesce(
                'contract__use_type_id',
                'contract_request__use_type_id',
                'contract_termination__contract__use_type_id',
            ),
        ).values(
            'id',
            'exploitation_id',
            'origin_id',
            'use_type_id',
            'subtotal_final',
            'total_final',
            'customer_token_final',
            'payer_token_final',
            'payment_type_token_final',
            'issue_date',
            'endowment_date',
            'irrecoverable_date',
        ).distinct()
    )


def _invoice_declaration_movement_date(row):
    """Event date for the line: endowment/irrecoverable day, else None (file date).

    Normal grouped invoice lines intentionally omit movement_date so they share
    the export/file date. Endowment and irrecoverable keep their own event date
    even inside a multi-day period.
    """
    category = row.get('invoice_category')
    if category == _INVOICE_CATEGORY_ENDOWMENT:
        return row.get('endowment_date')
    if category == _INVOICE_CATEGORY_IRRECOVERABLE:
        return row.get('irrecoverable_date')
    return None


def _invoice_tax_amounts(invoice_ids, header_rows=None):
    """Accumulate per-line rounded base and tax_price, like get_totals().

    Recalculating tax from the summed base (base * percent) drifts from the
    invoice total at volume because each line's tax_price was already rounded.
    """
    amounts = defaultdict(_empty_iva_accumulator)
    if not invoice_ids:
        return amounts
    line_items = InvoiceLineItem.objects.filter(
        invoice_id__in=invoice_ids,
        is_active=True,
    ).only('invoice_id', 'tax_percent', 'price', 'tax_price')
    for line_item in line_items.iterator(chunk_size=2000):
        key = _iva_percent_key(line_item.tax_percent)
        _add_iva_amount(
            amounts[line_item.invoice_id],
            key,
            base=line_item.price,
            tax=line_item.tax_price,
        )
    _align_amounts_with_invoice_header(amounts, header_rows)
    return amounts


def _align_amounts_with_invoice_header(amounts, header_rows):
    """Use the header tax when line items drift from it by more than a cent.

    The line items' tax_price can disagree with the invoice header (e.g. a credit
    note whose header tax was recomputed on rounded prices while the lines kept the
    original tax). Booking the lines alone leaves the clients account (header
    total) unbalanced against revenue + IVA. For those invoices only, tax is
    recomputed per rate on the line base, like the header does, and is applied
    only when it reproduces the header tax exactly. Drifts of up to one cent keep
    the line-item amounts (see _total_aligned_with_lines).
    """
    cent = Decimal('0.01')
    for row in header_rows or ():
        invoice_amounts = amounts.get(row['id'])
        if not invoice_amounts:
            continue
        header_tax = _decimal_amount(row['total_final']) - _decimal_amount(row['subtotal_final'])
        lines_tax = sum((entry['tax'] for entry in invoice_amounts.values()), Decimal('0'))
        if abs(header_tax - lines_tax) <= cent:
            continue
        recomputed = {
            key: _rounded_money(float(entry['base']) * float(key) / 100)
            for key, entry in invoice_amounts.items()
        }
        if sum(recomputed.values(), Decimal('0')) != header_tax:
            continue
        for key, tax in recomputed.items():
            invoice_amounts[key]['tax'] = tax


def _add_invoice_to_bucket(bucket, row, tax_amounts, sign):
    signed = Decimal(sign)
    bucket['subtotal'] += signed * _decimal_amount(row['subtotal_final'])
    bucket['total'] += signed * _decimal_amount(row['total_final'])
    bucket['invoice_count'] += 1
    _merge_iva_amounts(bucket['iva_bases'], tax_amounts.get(row['id']), sign=sign)


def _invoice_group_key(spec, row):
    origin_part = row.get('origin_id') if spec.get('separate_by_origin') else None
    rule = _matched_concept_rule(spec, row)
    rule_part = None
    if rule:
        rule_part = (
            rule.get('position'),
            rule.get('concept_token'),
            bool(rule.get('apply_to_return')),
            rule.get('source'),
        )
    if origin_part is None and rule_part is None:
        return None
    if rule_part is None:
        # Plain origin id keeps origin_names lookup backward compatible.
        return origin_part
    return (origin_part, rule_part)


def _ensure_invoice_group(
    groups,
    group_key,
    origin_name=None,
    undeclare_settings=None,
    concept_override=None,
    register_share_category=None,
    register_key=None,
    movement_date=None,
    share_declared_as_title=None,
):
    bucket = groups.get(group_key)
    if bucket is None:
        bucket = _empty_invoice_bucket()
        bucket['origin_name'] = origin_name
        if undeclare_settings:
            bucket['undeclare_declare_as'] = undeclare_settings.get('declare_as')
            bucket['undeclare_sign'] = undeclare_settings.get('sign')
        if register_share_category:
            bucket['register_share_category'] = register_share_category
        if register_key is not None:
            bucket['register_key'] = register_key
        if movement_date is not None:
            bucket['movement_date'] = movement_date
        if share_declared_as_title:
            bucket['share_declared_as_title'] = share_declared_as_title
        if concept_override:
            bucket['concept_token_override'] = concept_override.get('concept_token')
            bucket['concept_token_override_apply_to_return'] = bool(
                concept_override.get('apply_to_return')
            )
            bucket['concept_token_override_source'] = concept_override.get('source') or 'own'
        groups[group_key] = bucket
    elif share_declared_as_title and not bucket.get('share_declared_as_title'):
        bucket['share_declared_as_title'] = share_declared_as_title
    return bucket


def _declare_invoice(buckets, specs, row, tax_amounts, sign, origin_names):
    matched = _matching_specs(specs, row)
    movement_date = row.get('movement_date')
    for spec in matched:
        _trace(
            'invoice', row['id'],
            pricing_id=spec['id'], role='declared', sign=1,
            category=row.get('invoice_category'), movement_date=movement_date,
        )
        base_key = _invoice_group_key(spec, row)
        # Split endowment/irrecoverable by event date so multi-day periods keep
        # each day's movement_date instead of collapsing onto the file date.
        group_key = (base_key, movement_date) if movement_date is not None else base_key
        origin_id = _origin_id_from_invoice_group_key(base_key) if spec.get('separate_by_origin') else None
        origin_name = origin_names.get(origin_id) if spec.get('separate_by_origin') else None
        override = _matched_concept_rule(spec, row)
        bucket = _ensure_invoice_group(
            buckets[spec['id']],
            group_key,
            origin_name,
            concept_override=override,
            movement_date=movement_date,
        )
        _add_invoice_to_bucket(bucket, row, tax_amounts, sign)
    return matched


def _undeclare_settings_from_sources(source_specs):
    """Declare/sign for previous-account reversal, from the pricing that undeclares."""
    for spec in source_specs or ():
        if not spec.get('undeclare_previous'):
            continue
        return {
            'declare_as': _normalize_declare_as(
                spec.get('undeclare_declare_as'), fallback=_DECLARE_DEBT,
            ),
            'sign': _normalize_sign(
                spec.get('undeclare_sign'), fallback=_SIGN_NEGATIVE,
            ),
        }
    return {
        'declare_as': _DECLARE_DEBT,
        'sign': _SIGN_NEGATIVE,
    }


def _share_declared_as_from_sources(source_specs):
    """Declare-as title to reuse on counterpart/related when a source opts in."""
    for spec in source_specs or ():
        if not spec.get('declared_as_on_counterpart'):
            continue
        title = _optional_text(spec.get('name'))
        if title:
            return title
    return None


def _undeclare_invoice(
    buckets,
    specs,
    row,
    tax_amounts,
    origin_names,
    undeclare_settings=None,
    register_share_category=None,
    share_declared_as_title=None,
):
    """Reverse the invoice only on original accounts that carry tax and subtotal.

    A matching account with only taxes or only the subtotal is left as it was.
    When that account separates by origin, the reversal is split the same way.
    undeclare_settings (from the endowment/irrecoverable pricing) override how
    the reversal is declared on the previous account.
    register_share_category ties the reversal to the new declaration's register
    (endowment undeclare shares with endowment; irrecoverable with irrecoverable).
    share_declared_as_title (from the pricing that undeclares, when it opts in)
    replaces the previous account's own declare-as title on the reversal line.
    """
    settings = undeclare_settings or {
        'declare_as': _DECLARE_DEBT,
        'sign': _SIGN_NEGATIVE,
    }
    matched = _matching_specs(specs, row)
    movement_date = row.get('movement_date')
    for spec in matched:
        if not spec['has_taxes_and_subtotals']:
            continue
        _trace(
            'invoice', row['id'],
            pricing_id=spec['id'], role='undeclared', sign=-1,
            category=row.get('invoice_category'), movement_date=movement_date,
            undeclare_declare_as=settings.get('declare_as'),
            undeclare_sign=settings.get('sign'),
        )
        base_key = _invoice_group_key(spec, row)
        # Split by undeclare style / trigger / event date so different source
        # settings and endowment/irrecoverable days stay separate.
        group_key = (
            base_key,
            settings.get('declare_as'),
            settings.get('sign'),
            register_share_category,
            movement_date,
        )
        origin_id = (
            _origin_id_from_invoice_group_key(base_key)
            if spec.get('separate_by_origin')
            else None
        )
        origin_name = origin_names.get(origin_id) if spec.get('separate_by_origin') else None
        override = _matched_concept_rule(spec, row)
        bucket = _ensure_invoice_group(
            buckets[spec['id']],
            group_key,
            origin_name,
            undeclare_settings=settings,
            concept_override=override,
            register_share_category=register_share_category,
            movement_date=movement_date,
            share_declared_as_title=share_declared_as_title,
        )
        _add_invoice_to_bucket(bucket, row, tax_amounts, -1)
    return matched


def _group_invoice_amounts(accounting_pricings, normal_invoices, endowment_invoices, irrecoverable_invoices):
    """Assign each invoice to the pricings of its category, then undeclare.

    Specific origin and contract-type lines claim their invoices first.
    Anything left goes to the base pricing of that category. Pricings that
    share the same filter all receive the invoice. Endowment with
    undeclare_previous is declared on its own line and the reversal of the
    original normal line is emitted beside it (same register). The reversal is
    written only on original accounts that have both taxes and subtotals.
    Irrecoverable with undeclare_previous does the same against endowment, or
    against normal when no endowment pricing matches.
    """
    mains_by_exploitation = _main_accounting_by_exploitation(accounting_pricings)
    specs_by_category = defaultdict(list)
    pricing_ids = []
    for accounting_pricing in accounting_pricings:
        concept = accounting_pricing.accounting_concept
        if not concept or not concept.is_active or concept.category != 'invoice':
            continue
        main_accounting = mains_by_exploitation.get(accounting_pricing.exploitation_id)
        spec = _invoice_spec(accounting_pricing, main_accounting=main_accounting)
        pricing_ids.append(spec['id'])
        specs_by_category[spec['category']].append(spec)

    buckets = {pricing_id: {} for pricing_id in pricing_ids}
    undeclare_buckets = {pricing_id: {} for pricing_id in pricing_ids}
    origin_names = {}
    if any(
        spec.get('separate_by_origin')
        for specs in specs_by_category.values()
        for spec in specs
    ):
        origin_names = {
            origin.id: origin.name
            for origin in ProductOrigin.objects.all().only('id', 'name')
        }
    normal_rows = _load_invoice_rows(normal_invoices)
    endowment_rows = _load_invoice_rows(endowment_invoices)
    irrecoverable_rows = _load_invoice_rows(irrecoverable_invoices)

    for row in normal_rows:
        row['invoice_category'] = _INVOICE_CATEGORY_NORMAL
        row['movement_date'] = _invoice_declaration_movement_date(row)
    for row in endowment_rows:
        row['invoice_category'] = _INVOICE_CATEGORY_ENDOWMENT
        row['movement_date'] = _invoice_declaration_movement_date(row)
    for row in irrecoverable_rows:
        row['invoice_category'] = _INVOICE_CATEGORY_IRRECOVERABLE
        row['movement_date'] = _invoice_declaration_movement_date(row)

    invoice_ids = {row['id'] for row in normal_rows}
    invoice_ids.update(row['id'] for row in endowment_rows)
    invoice_ids.update(row['id'] for row in irrecoverable_rows)
    tax_amounts = _invoice_tax_amounts(
        invoice_ids,
        header_rows={row['id']: row for row in (*normal_rows, *endowment_rows, *irrecoverable_rows)}.values(),
    )

    normal_specs = specs_by_category[_INVOICE_CATEGORY_NORMAL]
    endowment_specs = specs_by_category[_INVOICE_CATEGORY_ENDOWMENT]
    irrecoverable_specs = specs_by_category[_INVOICE_CATEGORY_IRRECOVERABLE]

    for row in normal_rows:
        _declare_invoice(buckets, normal_specs, row, tax_amounts, 1, origin_names)

    for row in endowment_rows:
        matched = _declare_invoice(buckets, endowment_specs, row, tax_amounts, 1, origin_names)
        if any(spec['undeclare_previous'] for spec in matched):
            _undeclare_invoice(
                undeclare_buckets,
                normal_specs,
                row,
                tax_amounts,
                origin_names,
                undeclare_settings=_undeclare_settings_from_sources(matched),
                register_share_category=_INVOICE_CATEGORY_ENDOWMENT,
                share_declared_as_title=_share_declared_as_from_sources(matched),
            )

    for row in irrecoverable_rows:
        matched = _declare_invoice(buckets, irrecoverable_specs, row, tax_amounts, 1, origin_names)
        if not any(spec['undeclare_previous'] for spec in matched):
            continue
        undeclare_settings = _undeclare_settings_from_sources(matched)
        share_title = _share_declared_as_from_sources(matched)
        if not _undeclare_invoice(
            undeclare_buckets,
            endowment_specs,
            row,
            tax_amounts,
            origin_names,
            undeclare_settings=undeclare_settings,
            register_share_category=_INVOICE_CATEGORY_IRRECOVERABLE,
            share_declared_as_title=share_title,
        ):
            _undeclare_invoice(
                undeclare_buckets,
                normal_specs,
                row,
                tax_amounts,
                origin_names,
                undeclare_settings=undeclare_settings,
                register_share_category=_INVOICE_CATEGORY_IRRECOVERABLE,
                share_declared_as_title=share_title,
            )

    return buckets, undeclare_buckets


def _optional_text(value):
    if value is None:
        return ''
    return str(value).strip()


_CONCEPT_RULE_FIELDS = frozenset({
    'customer_token_final',
    'payer_token_final',
    'payment_type_token_final',
    'origin_id',
    'use_type_id',
    'invoice_category',
})
_CONCEPT_RULE_OPS_STRING = frozenset({'eq', 'ne', 'startswith', 'contains'})
_CONCEPT_RULE_OPS_ID = frozenset({'eq', 'ne'})
_CONCEPT_RULE_ID_FIELDS = frozenset({'origin_id', 'use_type_id'})


def _normalize_concept_token_rules(raw):
    """Sanitize concept-token override rules; first match wins by position."""
    if not isinstance(raw, list):
        return []
    rules = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        field = _optional_text(item.get('field'))
        concept_token = _optional_text(item.get('concept_token'))
        if field not in _CONCEPT_RULE_FIELDS or not concept_token:
            continue
        op = _optional_text(item.get('op')) or 'eq'
        if field in _CONCEPT_RULE_ID_FIELDS or field == 'invoice_category':
            if op not in _CONCEPT_RULE_OPS_ID:
                op = 'eq'
        elif op not in _CONCEPT_RULE_OPS_STRING:
            op = 'eq'
        value = item.get('value')
        if value is None:
            value = ''
        try:
            position = int(item.get('position')) if item.get('position') is not None else index
        except (TypeError, ValueError):
            position = index
        rules.append({
            'field': field,
            'op': op,
            'value': value,
            'concept_token': concept_token,
            'apply_to_return': bool(item.get('apply_to_return')),
            'position': position,
        })
    rules.sort(key=lambda rule: rule['position'])
    for index, rule in enumerate(rules):
        rule['position'] = index
    return rules


def _concept_rule_matches(rule, row):
    field = rule.get('field')
    op = rule.get('op') or 'eq'
    expected = rule.get('value')
    actual = (row or {}).get(field)
    if field in _CONCEPT_RULE_ID_FIELDS:
        try:
            actual = int(actual) if actual is not None and actual != '' else None
            expected = int(expected) if expected is not None and expected != '' else None
        except (TypeError, ValueError):
            return False
        if op == 'eq':
            return actual == expected
        if op == 'ne':
            return actual != expected
        return False
    actual_s = '' if actual is None else str(actual)
    expected_s = '' if expected is None else str(expected)
    if field == 'invoice_category':
        actual_s = _normalize_invoice_category(actual_s)
        expected_s = _normalize_invoice_category(expected_s)
    if op == 'eq':
        return actual_s == expected_s
    if op == 'ne':
        return actual_s != expected_s
    if op == 'startswith':
        return actual_s.startswith(expected_s)
    if op == 'contains':
        return expected_s in actual_s
    return False


def _match_concept_token_rule(rules, row):
    for rule in _normalize_concept_token_rules(rules):
        if _concept_rule_matches(rule, row):
            return rule
    return None


def _matched_concept_rule(spec, row):
    """Own rules first; else main_accounting rules (IVA counterpart split)."""
    own = _match_concept_token_rule(spec.get('concept_token_rules') or [], row)
    if own:
        return {**own, 'source': 'own'}
    main = _match_concept_token_rule(spec.get('main_concept_token_rules') or [], row)
    if main:
        return {**main, 'source': 'main'}
    return None


def _bucket_concept_override(bucket):
    token = _optional_text((bucket or {}).get('concept_token_override'))
    if not token:
        return None
    return {
        'concept_token': token,
        'apply_to_return': bool((bucket or {}).get('concept_token_override_apply_to_return')),
        'source': (bucket or {}).get('concept_token_override_source') or 'own',
    }


def _origin_id_from_invoice_group_key(group_key):
    if group_key is None:
        return None
    if (
        isinstance(group_key, tuple)
        and len(group_key) == 2
        and isinstance(group_key[1], tuple)
    ):
        return group_key[0]
    return group_key


def _main_accounting_by_exploitation(accounting_pricings=None):
    """Default clients (add_taxes + add_subtotals) pricing per exploitation."""
    qs = AccountingPricing.objects.filter(
        is_active=True,
        is_default=True,
        accounting_concept__category='invoice',
        accounting_concept__type__add_taxes=True,
        accounting_concept__type__add_subtotals=True,
    )
    if accounting_pricings is not None:
        exploitation_ids = {
            pricing.exploitation_id
            for pricing in accounting_pricings
            if getattr(pricing, 'exploitation_id', None)
        }
        if exploitation_ids:
            qs = qs.filter(exploitation_id__in=exploitation_ids)
    qs = qs.select_related('accounting_concept', 'accounting_concept__type')
    by_exploitation = {}
    for pricing in qs:
        by_exploitation.setdefault(pricing.exploitation_id, pricing)
    return by_exploitation


_TOKEN_RETURN_CATEGORY_FIELDS = {
    'invoice': 'token_return_invoice',
    'payment': 'token_return_payment',
    'lineitem': 'token_return_lineitem',
}


def _resolve_token_return(accounting_pricing, return_category=None):
    """Category-specific return token, falling back to token_return."""
    field_name = _TOKEN_RETURN_CATEGORY_FIELDS.get(return_category)
    if field_name:
        specific = _optional_text(getattr(accounting_pricing, field_name, None))
        if specific:
            return specific
    return _optional_text(getattr(accounting_pricing, 'token_return', None))


def _line_concept_token(
    accounting_pricing,
    total,
    undeclared=False,
    return_category=None,
    concept_override=None,
):
    """Negative lines and undeclarations use token_return instead of the concept token.

    return_category selects token_return_<category> when set, else token_return.
    concept_override (own source only) may replace the resolved concept token;
    apply_to_return controls whether returns/undeclares are overridden too.
    """
    concept = accounting_pricing.accounting_concept
    concept_token = concept.token if concept else ''
    token_return = _resolve_token_return(accounting_pricing, return_category)
    is_return_path = bool(undeclared) or _as_float(total) < 0
    if token_return and is_return_path:
        resolved = token_return
    else:
        resolved = concept_token

    if not concept_override:
        return resolved
    override_token = _optional_text(concept_override.get('concept_token'))
    if not override_token:
        return resolved
    # 'main' overrides only affect counterpart accounts, not this line's concept.
    if (concept_override.get('source') or 'own') != 'own':
        return resolved
    if is_return_path and not concept_override.get('apply_to_return'):
        return resolved
    return override_token


def _pad_account_code(concept_token, pricing_token):
    concept_token = _optional_text(concept_token)
    pricing_token = _optional_text(pricing_token)
    pad = 12 - len(concept_token) - len(pricing_token)
    if pad < 0:
        pad = 0
    return f"{concept_token}{'0' * pad}{pricing_token}"


def _additional_line_concept_token(additional_line, total):
    """Use token_return when the extra line amount is negative (after is_negative flip).

    Unlike the parent pricing, undeclare status is ignored here: is_negative may
    flip an undeclare into a positive amount that must keep the concept token.
    """
    concept = additional_line.accounting_concept
    concept_token = concept.token if concept else ''
    token_return = _optional_text(additional_line.token_return)
    if token_return and _as_float(total) < 0:
        return token_return
    return concept_token


def _additional_line_title(additional_line, detail_name=None, is_return=False):
    if is_return:
        name = (
            _optional_text(getattr(additional_line, 'declared_as_return', None))
            or _optional_text(additional_line.declared_as)
            or _optional_text(additional_line.name)
        )
    else:
        name = _optional_text(additional_line.declared_as) or _optional_text(additional_line.name)
    detail_name = _optional_text(detail_name)
    if not detail_name:
        return name
    return f"{name} {detail_name}".strip()


def _flip_iva_values(iva_values, negative=False):
    source = iva_values or _empty_iva_values()
    return {
        percent: {
            'base': _as_float(amounts.get('base'), negative=negative),
            'tax': _as_float(amounts.get('tax'), negative=negative),
        }
        for percent, amounts in source.items()
    }


def _active_additional_lines(accounting_pricing):
    lines = getattr(accounting_pricing, 'aditional_lines', None)
    if lines is None:
        return []
    return [
        line
        for line in lines.all()
        if line.is_active and line.accounting_concept_id and line.accounting_concept and line.accounting_concept.is_active
    ]


def _build_additional_line_from_parent(parent_line, additional_line):
    """Clone parent amounts onto an extra line (concept/token/name from the extra).

    When is_negative is True, amounts are flipped so a positive parent declaration
    produces a negative extra line (and uses token_return), and the reverse on
    return/undeclare lines.
    """
    concept = additional_line.accounting_concept
    if not concept:
        return None

    flip = bool(additional_line.is_negative)
    total = _as_float(parent_line.get('total'), negative=flip)
    subtotal = _as_float(parent_line.get('subtotal'), negative=flip)
    if total == 0 and subtotal == 0:
        return None

    extra = dict(parent_line)
    # Extra line uses its own declare_as / return_* settings, not the parent's
    # column or undeclare_previous exception (those apply only to the main line).
    extra.pop('declare_as', None)
    extra.pop('undeclare_override_declare_as', None)
    extra.pop('undeclare_override_sign', None)
    is_return = bool(parent_line.get('undeclared')) or total < 0 or subtotal < 0
    # Prefer an explicit shared title from the parent (payment/main opt-in),
    # else the additional line's own declared_as / name.
    shared_title = _optional_text(parent_line.get('share_declared_as_title'))
    line_title = shared_title or _additional_line_title(
        additional_line,
        is_return=is_return,
    )
    extra.update({
        'accounting_concept': _additional_line_concept_token(additional_line, total),
        'accounting_pricing': additional_line.token,
        'accounting_pricing_name': line_title,
        'name': concept.name,
        'category': concept.category,
        'iva': _flip_iva_values(parent_line.get('iva'), negative=flip),
        'subtotal': subtotal,
        'total': total,
    })
    # Optional cost-center override; otherwise keep the parent line's value.
    cost_center = getattr(additional_line, 'accounting_cost_center', None)
    if cost_center is not None and _optional_text(cost_center.token):
        extra['cost_center_code'] = cost_center.token
    return extra


_DECLARE_DEBT = 'debt'
_DECLARE_HAVE = 'have'
_DECLARE_NONE = 'none'
_SIGN_POSITIVE = 'positive'
_SIGN_NEGATIVE = 'negative'

_RETURN_DECLARE_CATEGORY_FIELDS = {
    'invoice': 'return_declare_as_invoice',
    'payment': 'return_declare_as_payment',
    'lineitem': 'return_declare_as_lineitem',
}
_RETURN_SIGN_CATEGORY_FIELDS = {
    'invoice': 'return_sign_invoice',
    'payment': 'return_sign_payment',
    'lineitem': 'return_sign_lineitem',
}


def _normalize_declare_as(value, fallback=_DECLARE_DEBT):
    if value in (_DECLARE_DEBT, _DECLARE_HAVE):
        return value
    return fallback if fallback in (_DECLARE_DEBT, _DECLARE_HAVE) else _DECLARE_DEBT


def _normalize_sign(value, fallback=_SIGN_POSITIVE):
    if value in (_SIGN_POSITIVE, _SIGN_NEGATIVE):
        return value
    return fallback if fallback in (_SIGN_POSITIVE, _SIGN_NEGATIVE) else _SIGN_POSITIVE


def _optional_declare_as(value):
    if value in (None, ''):
        return None
    return _normalize_declare_as(value)


def _optional_sign(value):
    if value in (None, ''):
        return None
    return _normalize_sign(value)


def _line_has_negative_amount(line):
    """True when the line's net amounts are negative (return/credit).

    Grouped declarations can mix positive and negative VAT rates (e.g. 21%
    invoices with 10% credit notes). Treat that as a return only when the
    net total/subtotal (or net IVA if both are zero) is negative — not when
    a single rate bucket happens to be negative.
    """
    total = _as_float(line.get('total'))
    subtotal = _as_float(line.get('subtotal'))
    if total < 0 or subtotal < 0:
        return True
    if total != 0 or subtotal != 0:
        return False
    iva = line.get('iva') or {}
    if not iva:
        return False
    tax_net = sum(_as_float(amounts.get('tax')) for amounts in iva.values())
    base_net = sum(_as_float(amounts.get('base')) for amounts in iva.values())
    return tax_net < 0 or base_net < 0


def _default_declare_as_for_line(line):
    if line.get('declare_as') in (_DECLARE_DEBT, _DECLARE_HAVE):
        return line['declare_as']
    return _DECLARE_DEBT if line.get('is_invoice') else _DECLARE_HAVE


def _resolve_return_declare_as(settings_source, return_category=None):
    field_name = _RETURN_DECLARE_CATEGORY_FIELDS.get(return_category)
    if field_name:
        specific = getattr(settings_source, field_name, None)
        if specific in (_DECLARE_DEBT, _DECLARE_HAVE):
            return specific
    return _normalize_declare_as(
        getattr(settings_source, 'return_declare_as', None),
        fallback=_DECLARE_DEBT,
    )


def _resolve_return_sign(settings_source, return_category=None):
    field_name = _RETURN_SIGN_CATEGORY_FIELDS.get(return_category)
    if field_name:
        specific = getattr(settings_source, field_name, None)
        if specific in (_SIGN_POSITIVE, _SIGN_NEGATIVE):
            return specific
    return _normalize_sign(
        getattr(settings_source, 'return_sign', None),
        fallback=_SIGN_NEGATIVE,
    )


def _signed_amount(value, sign):
    amount = abs(_as_float(value))
    # Avoid -0.0 so empty slots format as "0.000000", not "-0.000000".
    if amount == 0:
        return 0.0
    return -amount if sign == _SIGN_NEGATIVE else amount


def _apply_declare_settings(line, settings_source=None):
    """Place the line on debt/have using normal or return declare/sign settings.

    token_return is resolved before this runs, so return codes still apply.
    Returns/undeclares (negative or undeclared) use return_* settings, with
    optional per-category overrides on AccountingPricing.
    """
    if not line:
        return line

    is_return = bool(line.get('undeclared')) or _line_has_negative_amount(line)
    return_category = line.get('return_category')

    if settings_source is None:
        declare_as = _default_declare_as_for_line(line)
        sign = _SIGN_NEGATIVE if is_return else _SIGN_POSITIVE
    elif is_return and line.get('undeclare_override_declare_as') in (_DECLARE_DEBT, _DECLARE_HAVE):
        # Exception from the pricing that triggered undeclare_previous.
        declare_as = line['undeclare_override_declare_as']
        sign = _normalize_sign(
            line.get('undeclare_override_sign'),
            fallback=_SIGN_NEGATIVE,
        )
    elif is_return:
        declare_as = _resolve_return_declare_as(settings_source, return_category)
        sign = _resolve_return_sign(settings_source, return_category)
    else:
        declare_as = _normalize_declare_as(
            getattr(settings_source, 'declare_as', None),
            fallback=_default_declare_as_for_line(line),
        )
        # Keep an explicit line declare_as (payment counterpart have, piggy rules).
        if line.get('declare_as') in (_DECLARE_DEBT, _DECLARE_HAVE):
            declare_as = line['declare_as']
        sign = _normalize_sign(
            getattr(settings_source, 'declare_sign', None),
            fallback=_SIGN_POSITIVE,
        )

    updated = dict(line)
    updated['declare_as'] = declare_as
    updated['total'] = _signed_amount(line.get('total'), sign)
    updated['subtotal'] = _signed_amount(line.get('subtotal'), sign)
    # Keep net per-rate IVA as accumulated (credit notes stay negative).
    # Abs-then-reapply sign would turn mixed/return bases into a positive
    # sum (e.g. 58.15) and break IR02, which must match the invoice total.
    updated['iva'] = {
        percent: {
            'base': _as_float(amounts.get('base')),
            'tax': _as_float(amounts.get('tax')),
        }
        for percent, amounts in (line.get('iva') or _empty_iva_values()).items()
    }
    return updated


def _is_payment_undeclare_parent(parent_line):
    """True for invoice undeclares triggered by a collection (carry payment register_key).

    Parent keeps return_category=invoice so its own token/declare settings stay
    unchanged; only additional lines use the payment selectors.
    """
    if not parent_line:
        return False
    if parent_line.get('return_category') == 'payment':
        return True
    return bool(parent_line.get('undeclared')) and parent_line.get('register_key') is not None


def _additional_line_should_emit(additional_line, parent_line):
    """False when the applicable declare selector is none for this parent path.

    Paths: normal → declare_as; payment return/undeclare → return_declare_as_payment;
    other returns (credit notes, category undeclare) → return_declare_as.
    """
    is_return = bool(parent_line.get('undeclared')) or _line_has_negative_amount(parent_line)
    if not is_return:
        return getattr(additional_line, 'declare_as', None) != _DECLARE_NONE
    if _is_payment_undeclare_parent(parent_line):
        return getattr(additional_line, 'return_declare_as_payment', None) != _DECLARE_NONE
    return getattr(additional_line, 'return_declare_as', None) != _DECLARE_NONE


def _expand_with_additional_lines(accounting_pricing, lines):
    """After each parent line, emit its active AccountingAdditionalLine clones.

    Extra lines use their own declare/return/payment settings. Selector none
    skips emission for that path. Payment undeclare is detected via the
    parent's register_key without retargeting the parent's return_category.
    """
    parent_lines = list(lines or [])
    if not parent_lines:
        return parent_lines

    extras = _active_additional_lines(accounting_pricing)
    share_own_title = bool(
        getattr(accounting_pricing, 'declared_as_on_counterpart', False)
    )
    expanded = []
    for parent_line in parent_lines:
        # When this pricing opts in, related lines reuse its declare-as title
        # (unless a parent already stamped a shared title, e.g. payment main).
        line_for_extras = parent_line
        if share_own_title and not _optional_text(parent_line.get('share_declared_as_title')):
            own_title = _optional_text(parent_line.get('accounting_pricing_name'))
            if not own_title:
                is_return = bool(parent_line.get('undeclared')) or (
                    _as_float(parent_line.get('total')) < 0
                    or _as_float(parent_line.get('subtotal')) < 0
                )
                own_title = _line_title(accounting_pricing, is_return=is_return)
            if own_title:
                line_for_extras = dict(parent_line)
                line_for_extras['share_declared_as_title'] = own_title
        # Build extras from the signed parent first, then apply settings so
        # is_negative still flips relative to the original signed amounts.
        built_extras = []
        for additional_line in extras:
            if not _additional_line_should_emit(additional_line, line_for_extras):
                continue
            extra = _build_additional_line_from_parent(line_for_extras, additional_line)
            if extra:
                # Route extras through payment return_* without changing the parent.
                if _is_payment_undeclare_parent(parent_line):
                    extra['return_category'] = 'payment'
                built_extras.append((additional_line, extra))
        expanded.append(_apply_declare_settings(parent_line, accounting_pricing))
        for additional_line, extra in built_extras:
            expanded.append(_apply_declare_settings(extra, additional_line))
    return expanded


def _line_title(accounting_pricing, detail_name=None, is_return=False):
    """declared_as is the line title. When empty, the line keeps name.

    On returns/undeclares, declared_as_return overrides when set.
    detail_name is appended for splits such as invoice origin or payment type.
    """
    if is_return:
        name = (
            _optional_text(getattr(accounting_pricing, 'declared_as_return', None))
            or _optional_text(accounting_pricing.declared_as)
            or _optional_text(accounting_pricing.name)
        )
    else:
        name = (
            _optional_text(accounting_pricing.declared_as)
            or _optional_text(accounting_pricing.name)
        )
    detail_name = _optional_text(detail_name)
    if not detail_name:
        return name
    return f"{name} {detail_name}".strip()


def _invoice_line_name(accounting_pricing, origin_name, is_return=False):
    return _line_title(accounting_pricing, origin_name, is_return=is_return)


def _payment_detail_name(payment_type_name=None, origin_name=None):
    parts = [_optional_text(payment_type_name), _optional_text(origin_name)]
    parts = [part for part in parts if part]
    if not parts:
        return None
    return ' '.join(parts)


def _payment_line_name(base_name, payment_type_name=None):
    base_name = _optional_text(base_name)
    payment_type_name = _optional_text(payment_type_name)
    if not payment_type_name:
        return base_name
    return f"{base_name} {payment_type_name}".strip()


def _sorted_invoice_groups(groups):
    if not groups:
        return [(None, _empty_invoice_bucket())]

    def _sort_key(item):
        group_key, bucket = item
        override = _optional_text(bucket.get('concept_token_override'))
        return (
            (bucket.get('origin_name') or '').lower(),
            group_key is None,
            override,
            str(group_key),
        )

    ordered = sorted(groups.items(), key=_sort_key)
    return [
        (bucket.get('origin_name') or None, bucket)
        for _group_key, bucket in ordered
    ]


def _get_invoice_category_lines(
    accounting_pricing,
    groups,
    iva_accounting=None,
    main_accounting=None,
    require_values=False,
    undeclared=False,
    return_category='invoice',
):
    lines = []
    for origin_name, bucket in _sorted_invoice_groups(groups):
        line = _get_invoice_category_line(
            accounting_pricing,
            bucket,
            iva_accounting,
            main_accounting,
            origin_name=origin_name,
            undeclared=undeclared,
            return_category=return_category,
        )
        if not line:
            continue
        if require_values and not _invoice_line_has_values(line):
            continue
        lines.append(line)
    return lines


def _total_aligned_with_lines(total, iva_values, invoice_count):
    """Main invoice line total, aligned with the line items when only cents differ.

    The invoice header (total_final) rounds tax once on the summed base while the
    line items round it per line, so the same invoices can differ by a cent. The
    other lines (revenue and IVA) come from the line items, so the main line follows
    them when the gap is within one cent per invoice; a larger gap is a real
    discrepancy and the header total is kept.
    """
    lines_total = sum(
        Decimal(str(amounts['base'])) + Decimal(str(amounts['tax']))
        for amounts in iva_values.values()
    )
    gap = lines_total - Decimal(str(total))
    if gap != 0 and abs(gap) <= Decimal('0.01') * invoice_count:
        return _as_float(lines_total)
    return total


def _get_invoice_category_line(
    accounting_pricing,
    bucket,
    iva_accounting=None,
    main_accounting=None,
    origin_name=None,
    undeclared=False,
    return_category='invoice',
):
    concept = accounting_pricing.accounting_concept
    accounting_type = concept.type
    add_subtotals = bool(accounting_type and accounting_type.add_subtotals)
    add_taxes = bool(accounting_type and accounting_type.add_taxes)

    bucket = bucket or _empty_invoice_bucket()
    subtotal = 0.00
    total = 0.00
    iva_values = _lineitem_iva_values(bucket['iva_bases']) if add_taxes else _empty_iva_values()

    if add_subtotals and add_taxes:
        subtotal = _as_float(bucket['subtotal'])
        total = _total_aligned_with_lines(
            _as_float(bucket['total']), iva_values, bucket.get('invoice_count', 0)
        )
    elif add_subtotals:
        subtotal = _as_float(bucket['subtotal'])
        total = subtotal
    elif add_taxes:
        total = _sum_iva_values(iva_values, 'tax')

    is_return = bool(undeclared) or _as_float(total) < 0 or _as_float(subtotal) < 0
    override = _bucket_concept_override(bucket)
    shared_title = _optional_text(bucket.get('share_declared_as_title'))
    line_title = shared_title or _invoice_line_name(
        accounting_pricing,
        origin_name,
        is_return=is_return,
    )
    line = {
        'accounting_concept': _line_concept_token(
            accounting_pricing,
            total,
            undeclared=undeclared,
            return_category=return_category,
            concept_override=override,
        ),
        'accounting_pricing': accounting_pricing.token,
        'use_register_date': bool(getattr(accounting_pricing, 'use_register_date', False)),
        'accounting_pricing_name': line_title,
        'name': concept.name,
        'exploitation': accounting_pricing.exploitation,
        'category': concept.category,
        'invoice_category': _normalize_invoice_category(accounting_pricing.invoice_category),
        'iva': iva_values,
        'subtotal': _as_float(subtotal),
        'total': _as_float(total),
        "is_invoice": concept.category == 'invoice' and add_taxes and add_subtotals,
        'undeclared': bool(undeclared),
        'return_category': return_category,
        'iva_accounting': iva_accounting if concept.category == 'invoice' and add_taxes and not add_subtotals else None,
        'main_accounting': main_accounting,
        'cost_center_code': (
            accounting_pricing.accounting_cost_center.token
            if accounting_pricing.accounting_cost_center
            else None
        ),
    }
    if shared_title:
        line['share_declared_as_title'] = shared_title
    # IVA lines inherit main clients-account override for the IR02 counterpart slot.
    if main_accounting and override and override.get('source') == 'main':
        line['main_concept_token_override'] = _line_concept_token(
            main_accounting,
            total,
            undeclared=undeclared,
            return_category=return_category,
            concept_override={**override, 'source': 'own'},
        )
    if undeclared and bucket.get('undeclare_declare_as') in (_DECLARE_DEBT, _DECLARE_HAVE):
        line['undeclare_override_declare_as'] = bucket['undeclare_declare_as']
        line['undeclare_override_sign'] = _normalize_sign(
            bucket.get('undeclare_sign'),
            fallback=_SIGN_NEGATIVE,
        )
    share_category = bucket.get('register_share_category')
    if share_category:
        line['register_share_category'] = share_category
    if bucket.get('register_key') is not None:
        line['register_key'] = bucket['register_key']
    if bucket.get('movement_date') is not None:
        line['movement_date'] = bucket['movement_date']
    if not _invoice_line_has_values(line):
        return None
    return line


def _invoice_line_has_values(line):
    if _as_float(line.get('subtotal')) != 0 or _as_float(line.get('total')) != 0:
        return True
    for amounts in (line.get('iva') or {}).values():
        if _as_float(amounts.get('base')) != 0 or _as_float(amounts.get('tax')) != 0:
            return True
    return False


_LEVEL_INTERVAL = 3
_LEVEL_LINE_ITEM = 2
_LEVEL_PRICE_RATE = 1
_LEVEL_PRODUCT = 0


def _decimal_amount(value):
    if value is None:
        return Decimal('0')
    return Decimal(str(value))


def _lineitem_spec(accounting_pricing):
    """Most specific relation present on the pricing decides its level.

    Non-catch-all pricings require at least one product. A child relation does
    not need its parent: a line-item type can be set without the price rate
    it belongs to. covers_undeclared pricings may have empty products and act
    as REST for lines not claimed by any specific pricing.
    """
    price_interval_ids = {interval.id for interval in accounting_pricing.price_intervals.all()}
    price_variable_ids = {variable.id for variable in accounting_pricing.price_variables.all()}
    line_item_type_ids = {line_item_type.id for line_item_type in accounting_pricing.line_item_types.all()}
    price_rate_ids = {price_rate.id for price_rate in accounting_pricing.price_rates.all()}

    if price_interval_ids or price_variable_ids:
        level = _LEVEL_INTERVAL
    elif line_item_type_ids:
        level = _LEVEL_LINE_ITEM
    elif price_rate_ids:
        level = _LEVEL_PRICE_RATE
    else:
        level = _LEVEL_PRODUCT

    return {
        'id': accounting_pricing.id,
        'level': level,
        'covers_undeclared': bool(
            getattr(accounting_pricing, 'covers_undeclared', False)
        ),
        'exploitation_id': accounting_pricing.exploitation_id,
        'product_ids': {product.id for product in accounting_pricing.products.all()},
        'price_rate_ids': price_rate_ids,
        'line_item_type_ids': line_item_type_ids,
        'price_interval_ids': price_interval_ids,
        'price_variable_ids': price_variable_ids,
        'concept_token_rules': _normalize_concept_token_rules(
            getattr(accounting_pricing, 'concept_token_rules', None)
        ),
    }


def _line_item_matches_spec(spec, line_item):
    if line_item.product_id not in spec['product_ids']:
        return False
    if spec['exploitation_id'] and line_item.invoice.exploitation_id != spec['exploitation_id']:
        return False

    level = spec['level']
    if level == _LEVEL_INTERVAL:
        line_item_type = line_item.line_item_type
        if line_item_type is None:
            return False
        interval_match = (
            line_item_type.price_interval_id in spec['price_interval_ids']
            if line_item_type.price_interval_id else False
        )
        variable_match = (
            line_item_type.price_variable_id in spec['price_variable_ids']
            if line_item_type.price_variable_id else False
        )
        return interval_match or variable_match
    if level == _LEVEL_LINE_ITEM:
        return line_item.line_item_type_id in spec['line_item_type_ids']
    if level == _LEVEL_PRICE_RATE:
        return line_item.price_rate_id in spec['price_rate_ids']
    return True


def _matching_lineitem_undeclared_spec(undeclared_specs, line_item):
    """Pick the best covers_undeclared lineitem pricing for an unmatched line.

    Prefer an exploitation-scoped catch-all that matches the invoice, then
    a global one. Stable tie-break by id.
    """
    if not undeclared_specs:
        return None
    invoice = line_item.invoice
    exploitation_id = getattr(invoice, 'exploitation_id', None) if invoice else None
    candidates = []
    for spec in undeclared_specs:
        spec_exploitation = spec.get('exploitation_id')
        if spec_exploitation and spec_exploitation != exploitation_id:
            continue
        candidates.append(spec)
    if not candidates:
        return None
    candidates.sort(key=lambda spec: (spec.get('exploitation_id') is None, spec['id']))
    return candidates[0]


def _empty_lineitem_bucket():
    return {
        'price': Decimal('0'),
        'total': Decimal('0'),
        'iva_bases': _empty_iva_accumulator(),
    }


def _add_lineitem_to_bucket(buckets, spec, line_item, row_ctx):
    """Accumulate one line item into the given pricing's concept-token group."""
    _trace('lineitem', line_item.id, pricing_id=spec['id'])
    rule = _match_concept_token_rule(spec.get('concept_token_rules') or [], row_ctx)
    group_key = None
    override = None
    if rule:
        group_key = (
            rule.get('position'),
            rule.get('concept_token'),
            bool(rule.get('apply_to_return')),
        )
        override = {**rule, 'source': 'own'}
    groups = buckets[spec['id']]
    bucket = groups.get(group_key)
    if bucket is None:
        bucket = _empty_lineitem_bucket()
        if override:
            bucket['concept_token_override'] = override.get('concept_token')
            bucket['concept_token_override_apply_to_return'] = bool(
                override.get('apply_to_return')
            )
            bucket['concept_token_override_source'] = 'own'
        groups[group_key] = bucket
    price = _rounded_money(line_item.price)
    bucket['price'] += price
    bucket['total'] += _rounded_money(line_item.total)
    percent_key = _iva_percent_key(line_item.tax_percent)
    _add_iva_amount(
        bucket['iva_bases'],
        percent_key,
        base=line_item.price,
        tax=line_item.tax_price,
    )


def _group_lineitem_amounts(accounting_pricings, invoices):
    """Assign each invoice line to one line-item accounting pricing.

    Walk from children up to the product. Intervals and variables claim
    their lines first, then line-item types, then price rates. Whatever
    is left on a product stays on the product pricing. Lines not claimed
    by any specific pricing fall through to covers_undeclared (REST).
    """
    by_product = defaultdict(list)
    undeclared_specs = []
    pricing_ids = []
    for accounting_pricing in accounting_pricings:
        concept = accounting_pricing.accounting_concept
        if not concept or not concept.is_active or concept.category != 'lineitem':
            continue
        spec = _lineitem_spec(accounting_pricing)
        if spec['covers_undeclared']:
            pricing_ids.append(spec['id'])
            undeclared_specs.append(spec)
            continue
        if not spec['product_ids']:
            continue
        pricing_ids.append(spec['id'])
        for product_id in spec['product_ids']:
            by_product[product_id].append(spec)

    for specs in by_product.values():
        specs.sort(key=lambda spec: (-spec['level'], spec['id']))
    undeclared_specs.sort(key=lambda spec: (spec.get('exploitation_id') is None, spec['id']))

    # Groups keyed like invoices so concept-token rules can split amounts.
    buckets = {pricing_id: {} for pricing_id in pricing_ids}
    if not by_product and not undeclared_specs:
        return buckets

    line_item_filter = {
        'invoice__in': invoices,
        'is_active': True,
    }
    if by_product and not undeclared_specs:
        line_item_filter['product_id__in'] = list(by_product.keys())

    line_items = InvoiceLineItem.objects.filter(
        **line_item_filter,
    ).select_related('line_item_type', 'invoice')

    for line_item in line_items.iterator(chunk_size=2000):
        invoice = line_item.invoice
        row_ctx = {
            'customer_token_final': getattr(invoice, 'customer_token_final', None) if invoice else None,
            'payer_token_final': getattr(invoice, 'payer_token_final', None) if invoice else None,
            'payment_type_token_final': (
                getattr(invoice, 'payment_type_token_final', None) if invoice else None
            ),
            'origin_id': getattr(invoice, 'origin_id', None) if invoice else None,
            'use_type_id': None,
            'invoice_category': (
                _normalize_invoice_category(getattr(invoice, 'invoice_category', None))
                if invoice else _INVOICE_CATEGORY_NORMAL
            ),
        }
        matched = False
        for spec in by_product.get(line_item.product_id, ()):
            if not _line_item_matches_spec(spec, line_item):
                continue
            _add_lineitem_to_bucket(buckets, spec, line_item, row_ctx)
            matched = True
            break
        if matched:
            continue
        undeclared_spec = _matching_lineitem_undeclared_spec(undeclared_specs, line_item)
        if undeclared_spec:
            _add_lineitem_to_bucket(buckets, undeclared_spec, line_item, row_ctx)

    return buckets


def _lineitem_iva_values(iva_amounts):
    """Map accumulated per-line IVA into the accounting line payload.

    Tax must come from summed round_ceil(tax_price) values (same as
    get_totals / register billing summary), never from recomputing
    percent on the aggregated base.
    """
    iva_values = _empty_iva_values()
    for percent_key, amounts in (iva_amounts or {}).items():
        if percent_key not in iva_values:
            iva_values[percent_key] = {'base': 0.00, 'tax': 0.00}
        if isinstance(amounts, dict):
            iva_values[percent_key]['base'] = _as_float(amounts.get('base'))
            iva_values[percent_key]['tax'] = _as_float(amounts.get('tax'))
        else:
            iva_values[percent_key]['base'] = _as_float(amounts)
            iva_values[percent_key]['tax'] = 0.00
    return iva_values


def _get_lineitem_category_line(accounting_pricing, bucket, iva_accounting = None, main_accounting = None):
    concept = accounting_pricing.accounting_concept
    accounting_type = concept.type
    add_subtotals = bool(accounting_type and accounting_type.add_subtotals)
    add_taxes = bool(accounting_type and accounting_type.add_taxes)

    bucket = bucket or _empty_lineitem_bucket()
    subtotal = 0.00
    total = 0.00
    iva_values = _lineitem_iva_values(bucket['iva_bases']) if add_taxes else _empty_iva_values()

    if add_subtotals and add_taxes:
        subtotal = _as_float(bucket['price'])
        total = _as_float(bucket['total'])
    elif add_subtotals:
        subtotal = _as_float(bucket['price'])
        total = subtotal
    elif add_taxes:
        total = _sum_iva_values(iva_values, 'tax')
    
    if _as_float(subtotal) == 0 and _as_float(total) == 0:
        return None

    is_return = _as_float(total) < 0 or _as_float(subtotal) < 0
    override = _bucket_concept_override(bucket)
    return {
        'accounting_concept': _line_concept_token(
            accounting_pricing,
            total,
            return_category='lineitem',
            concept_override=override,
        ),
        'accounting_pricing': accounting_pricing.token,
        'use_register_date': bool(getattr(accounting_pricing, 'use_register_date', False)),
        'accounting_pricing_name': _line_title(
            accounting_pricing,
            is_return=is_return,
        ),
        'name': concept.name,
        'return_category': 'lineitem',
        'exploitation': accounting_pricing.exploitation,
        'category': concept.category,
        'iva': iva_values,
        'subtotal': _as_float(subtotal),
        'total': _as_float(total),
        "is_invoice": False,
        'iva_accounting': iva_accounting if add_taxes and not add_subtotals else None,
        'main_accounting': main_accounting,
        'cost_center_code': accounting_pricing.accounting_cost_center.token if accounting_pricing.accounting_cost_center else None,
    }


def _get_lineitem_category_lines(accounting_pricing, groups, iva_accounting=None, main_accounting=None):
    """Emit one line per concept-token rule group (or a single default group)."""
    if not groups:
        line = _get_lineitem_category_line(
            accounting_pricing,
            _empty_lineitem_bucket(),
            iva_accounting,
            main_accounting,
        )
        return [line] if line else []
    lines = []
    for _group_key, bucket in sorted(
        groups.items(),
        key=lambda item: (
            _optional_text((item[1] or {}).get('concept_token_override')),
            str(item[0]),
        ),
    ):
        line = _get_lineitem_category_line(
            accounting_pricing,
            bucket,
            iva_accounting,
            main_accounting,
        )
        if line:
            lines.append(line)
    return lines


_BANK_PAYMENT_TOKEN = 'BANK_PAYMENT'
_PAYMENT_ORIGIN_VALUES = ('box_office', 'post_office')


def _payment_origin_label(origin):
    if origin == 'box_office':
        return _('Box Office')
    if origin == 'post_office':
        return _('Post Office')
    return None


def _movement_payment_origin(payment_type_token, payment_origin):
    """BANK_PAYMENT without an origin is box office."""
    if payment_origin in _PAYMENT_ORIGIN_VALUES:
        return payment_origin
    if payment_type_token == _BANK_PAYMENT_TOKEN:
        return 'box_office'
    return None


def _bank_payment_origin_flags(category, group_values, payment_type_ids, payment_origin, separate_by_payment_origin):
    """Origin filter only when BANK_PAYMENT is the sole payment type.

    Splitting grouped lines by origin applies when BANK_PAYMENT is one of
    the selected types and the pricing groups its lines.
    """
    if category != 'payment':
        return None, False
    tokens = set(
        PaymentType.objects.filter(id__in=list(payment_type_ids or [])).values_list('token', flat=True)
    )
    origin = payment_origin if payment_origin in _PAYMENT_ORIGIN_VALUES else None
    if tokens != {_BANK_PAYMENT_TOKEN}:
        origin = None
    separate = (
        bool(separate_by_payment_origin)
        and bool(group_values)
        and _BANK_PAYMENT_TOKEN in tokens
    )
    return origin, separate


def _payment_spec(accounting_pricing):
    payment_types = list(accounting_pricing.payment_types.all())
    payment_type_ids = {payment_type.id for payment_type in payment_types}
    payment_type_tokens = {
        payment_type.token for payment_type in payment_types if payment_type.token
    }
    national_iban = bool(accounting_pricing.national_iban)
    foreign_iban = bool(accounting_pricing.foreign_iban)
    outgoing_payments = bool(accounting_pricing.outgoing_payments)
    incoming_payments = bool(accounting_pricing.incoming_payments)
    payment_origin = accounting_pricing.payment_origin if accounting_pricing.payment_origin in _PAYMENT_ORIGIN_VALUES else None
    if payment_type_tokens != {_BANK_PAYMENT_TOKEN}:
        payment_origin = None
    level = 0
    if payment_type_ids:
        level += 1
    if national_iban != foreign_iban:
        level += 1
    if outgoing_payments != incoming_payments:
        level += 1
    if payment_origin:
        level += 1
    return {
        'id': accounting_pricing.id,
        'level': level,
        'is_default': bool(accounting_pricing.is_default),
        'covers_undeclared': bool(
            getattr(accounting_pricing, 'covers_undeclared', False)
        ),
        'exploitation_id': accounting_pricing.exploitation_id,
        'payment_type_ids': payment_type_ids,
        'payment_origin': payment_origin,
        'national_iban': national_iban,
        'foreign_iban': foreign_iban,
        'outgoing_payments': outgoing_payments,
        'incoming_payments': incoming_payments,
        'grouped_lines': bool(accounting_pricing.grouped_lines),
        'separate_by_type': bool(accounting_pricing.separate_by_type),
        'separate_by_payment_origin': (
            bool(accounting_pricing.separate_by_payment_origin)
            and bool(accounting_pricing.grouped_lines)
            and _BANK_PAYMENT_TOKEN in payment_type_tokens
        ),
        'separate_by_sign': (
            bool(getattr(accounting_pricing, 'separate_by_sign', False))
            and bool(accounting_pricing.grouped_lines)
        ),
        'category': _normalize_invoice_category(accounting_pricing.invoice_category),
        'name': _line_title(accounting_pricing),
        'return_name': _line_title(accounting_pricing, is_return=True),
        # Optional override: payment have lands on this pricing instead of invoice.
        'counterpart_pricing_id': (
            accounting_pricing.counterpart_accounting_pricing_id
            if getattr(accounting_pricing, 'counterpart_accounting_pricing_id', None)
            else None
        ),
        'declared_as_on_counterpart': bool(
            getattr(accounting_pricing, 'declared_as_on_counterpart', False)
        ),
        'cost_center_on_counterpart': bool(
            getattr(accounting_pricing, 'cost_center_on_counterpart', False)
        ),
        'cost_center_code': (
            accounting_pricing.accounting_cost_center.token
            if (
                accounting_pricing.accounting_cost_center_id
                and accounting_pricing.accounting_cost_center
            )
            else None
        ),
        'concept_token_rules': _normalize_concept_token_rules(
            getattr(accounting_pricing, 'concept_token_rules', None)
        ),
    }


def _is_spanish_iban(iban):
    return bool(iban) and str(iban).strip().upper().startswith('ES')


def _invoice_match_ids(invoice):
    if invoice is None:
        return None, None
    use_type_id = None
    if invoice.contract_id and invoice.contract is not None:
        use_type_id = invoice.contract.use_type_id
    elif invoice.contract_request_id and invoice.contract_request is not None:
        use_type_id = invoice.contract_request.use_type_id
    elif (
        invoice.contract_termination_id
        and invoice.contract_termination is not None
        and invoice.contract_termination.contract_id
        and invoice.contract_termination.contract is not None
    ):
        use_type_id = invoice.contract_termination.contract.use_type_id
    return invoice.origin_id, use_type_id


def _contract_exploitation_id(contract):
    if contract is None:
        return None
    supply_point = getattr(contract, 'supply_point_default', None)
    if supply_point is None:
        return None
    connection = getattr(supply_point, 'connection', None)
    if connection is None:
        return None
    return connection.exploitation_id


def _payment_contract(payment):
    if payment.contract_id and payment.contract is not None:
        return payment.contract
    invoice = payment.invoice if payment.invoice_id else None
    if invoice is not None: 
        if invoice.contract_id and invoice.contract is not None:
            return invoice.contract
        elif invoice.contract_request_id and invoice.contract_request is not None:
            try:
                contract = Contract.objects.get(contract_request__id=invoice.contract_request_id)
            except Contract.DoesNotExist:
                contract = invoice.contract_request
            return contract
        elif invoice.contract_termination_id and invoice.contract_termination is not None and invoice.contract_termination.contract_id and invoice.contract_termination.contract is not None:
            return invoice.contract_termination.contract
    commitment = payment.commitment_deposit if payment.commitment_deposit_id else None
    if commitment is not None and commitment.contract_id and commitment.contract is not None:
        return commitment.contract
    return None


def _movement_invoice_category(invoice):
    if not invoice:
        return _INVOICE_CATEGORY_NORMAL
    if invoice.endowment_date and invoice.irrecoverable_date:
        return _INVOICE_CATEGORY_IRRECOVERABLE
    if invoice.endowment_date:
        return _INVOICE_CATEGORY_ENDOWMENT
    return _INVOICE_CATEGORY_NORMAL


def _default_accounting_config_snapshot():
    return {
        'piggybank_as_negative': False,
        'include_piggy_status_payments': False,
        'document_format': 'xml',
        'iva_document_code': 'IR',
        'iva_series_code': '02',
        'iva_operation_code': 'SENSE',
        'group_iva_by_biggest_cost_center': False,
        'incoming_declare_as': 'debt',
        'incoming_sign': 'positive',
        'incoming_counter_declare_as': 'have',
        'incoming_counter_pricing_id': None,
        'return_declare_as': 'have',
        'return_sign': 'positive',
        'return_counter_declare_as': 'debt',
        'return_counter_pricing_id': None,
    }


def _snapshot_from_accounting_config(config):
    return {
        'piggybank_as_negative': bool(config.piggybank_as_negative),
        'include_piggy_status_payments': bool(config.include_piggy_status_payments),
        'document_format': (config.document_format or 'xml').lower(),
        'iva_document_code': (config.iva_document_code or 'IR')[:2].ljust(2),
        'iva_series_code': (config.iva_series_code or '02')[:2].ljust(2),
        'iva_operation_code': (config.iva_operation_code or 'SENSE')[:15].ljust(15),
        'group_iva_by_biggest_cost_center': bool(config.group_iva_by_biggest_cost_center),
        'incoming_declare_as': config.incoming_declare_as or 'debt',
        'incoming_sign': config.incoming_sign or 'positive',
        'incoming_counter_declare_as': config.incoming_counter_declare_as or 'have',
        'incoming_counter_pricing_id': config.incoming_counter_pricing_id,
        'return_declare_as': config.return_declare_as or 'have',
        'return_sign': config.return_sign or 'positive',
        'return_counter_declare_as': config.return_counter_declare_as or 'debt',
        'return_counter_pricing_id': config.return_counter_pricing_id,
    }


def _accounting_config_snapshot(exploitation_id=None):
    """Load AccountingConfig for one exploitation (or legacy/global fallback)."""
    try:
        config = AccountingConfig.get_for_exploitation(exploitation_id)
    except Exception:
        return _default_accounting_config_snapshot()
    return _snapshot_from_accounting_config(config)


def _accounting_config_snapshots_by_exploitation():
    """Map exploitation_id -> config snapshot, plus a legacy/global default."""
    by_exploitation = {}
    default = None
    try:
        configs = AccountingConfig.objects.filter(is_active=True).order_by('id')
        for config in configs:
            snap = _snapshot_from_accounting_config(config)
            if config.exploitation_id is None:
                if default is None:
                    default = snap
            else:
                by_exploitation.setdefault(config.exploitation_id, snap)
    except Exception:
        pass
    if default is None:
        if by_exploitation:
            default = next(iter(by_exploitation.values()))
        else:
            default = _default_accounting_config_snapshot()
    return by_exploitation, default


def _config_for_exploitation(by_exploitation, default, exploitation_id):
    if exploitation_id is not None and exploitation_id in by_exploitation:
        return by_exploitation[exploitation_id]
    return default


def _piggy_status_token():
    try:
        return ConfigProject.objects.get(token='payment_status_piggy_token').value
    except ConfigProject.DoesNotExist:
        return None


def _is_base_piggybank_payment(row):
    """Classic piggy-bank: no invoice, no commitment, contract or person."""
    return (
        not row.get('has_invoice')
        and not row.get('has_commitment')
        and (row.get('has_contract') or row.get('has_person'))
    )


def _is_piggybank_payment(row, config=None):
    if _is_base_piggybank_payment(row):
        return True
    if config and config.get('include_piggy_status_payments') and row.get('is_piggy_status'):
        return True
    return False


def _is_outgoing_payment(row):
    """Outgoing piggy-bank return (positive movement)."""
    return bool(row.get('is_piggybank')) and bool(row.get('is_positive'))


def _piggybank_direction_rules(row, config):
    """Incoming = deposit (is_positive False); return = refund (is_positive True)."""
    if row.get('is_positive'):
        return {
            'declare_as': config.get('return_declare_as') or 'have',
            'sign': config.get('return_sign') or 'positive',
            'counter_declare_as': config.get('return_counter_declare_as') or 'debt',
            'counter_pricing_id': config.get('return_counter_pricing_id'),
        }
    return {
        'declare_as': config.get('incoming_declare_as') or 'debt',
        'sign': config.get('incoming_sign') or 'positive',
        'counter_declare_as': config.get('incoming_counter_declare_as') or 'have',
        'counter_pricing_id': config.get('incoming_counter_pricing_id'),
    }


def _payment_signed_amount(row, config=None):
    amount = abs(_decimal_amount(row['amount']))
    if row.get('is_piggybank') and config:
        rules = _piggybank_direction_rules(row, config)
        if config.get('piggybank_as_negative'):
            return -amount
        if rules['sign'] == 'negative':
            return -amount
        return amount

    is_positive = bool(row['is_positive'])
    if row.get('is_outgoing'):
        is_positive = not is_positive
    if not is_positive:
        return -amount
    return amount


def _payment_spec_has_iban_direction_scope(spec):
    """True when the pricing opted into IBAN nationality / in-out direction.

    Cash / card / TPV pricings leave all four flags false (UI only shows them
    for DIRECT_DEBIT / BANK_TRANSFER). Those must not be rejected for lacking
    incoming_payments.
    """
    return bool(
        spec.get('national_iban')
        or spec.get('foreign_iban')
        or spec.get('incoming_payments')
        or spec.get('outgoing_payments')
    )


def _payment_matches_spec(spec, row):
    if spec['exploitation_id'] and row['exploitation_id'] != spec['exploitation_id']:
        return False
    if spec['category'] != row['invoice_category']:
        return False
    if spec['payment_type_ids'] and row['payment_type_id'] not in spec['payment_type_ids']:
        return False
    if spec['payment_origin'] and row.get('payment_origin') != spec['payment_origin']:
        return False
    # IBAN / direction only apply when the pricing claimed that scope.
    if _payment_spec_has_iban_direction_scope(spec):
        if row['payment_bank']:
            if _is_spanish_iban(row['payment_bank']):
                if not spec['national_iban']:
                    return False
            elif not spec['foreign_iban']:
                return False
        if row['is_outgoing']:
            if not spec['outgoing_payments']:
                return False
        elif not spec['incoming_payments']:
            return False
    return True


def _matching_payment_default_spec(defaults, row):
    """Pick catch-all payment pricing for an unmatched movement.

    Prefer same-exploitation is_default/covers_undeclared, then a global one
    (exploitation_id None). Never steal another exploitation's default — that
    was sending every Torelló/etc. payment to Balenyà (lowest id).
    """
    if not defaults:
        return None
    exploitation_id = row.get('exploitation_id')
    candidates = []
    for spec in defaults:
        spec_exploitation = spec.get('exploitation_id')
        if spec_exploitation and spec_exploitation != exploitation_id:
            continue
        candidates.append(spec)
    if not candidates:
        return None
    candidates.sort(key=lambda spec: (spec.get('exploitation_id') is None, spec['id']))
    return candidates[0]


def _matching_payment_spec_for_category(specs_by_category, row, category):
    """Most specific non-catch-all pricing wins; is_default/covers_undeclared last."""
    # Match as if the movement belonged to this invoice_category so fallback
    # from endowment/irrecoverable to normal can reuse the same filters.
    match_row = row
    if row.get('invoice_category') != category:
        match_row = dict(row)
        match_row['invoice_category'] = category

    category_specs = specs_by_category.get(category, {})
    specific = [
        spec for spec in category_specs.get('specific', ())
        if _payment_matches_spec(spec, match_row)
    ]
    if specific:
        best_level = max(spec['level'] for spec in specific)
        best = [spec for spec in specific if spec['level'] == best_level]
        best.sort(key=lambda spec: (spec['exploitation_id'] is None, spec['id']))
        return best[0]

    return _matching_payment_default_spec(category_specs.get('default', ()), match_row)


def _matching_payment_spec(specs_by_category, row):
    """Most specific non-default pricing wins; is_default is last resource.

    Endowment/irrecoverable movements without a payment pricing for that
    invoice_category fall back to a normal payment pricing.
    """
    category = row['invoice_category']
    spec = _matching_payment_spec_for_category(specs_by_category, row, category)
    if spec:
        return spec, False
    if category in (_INVOICE_CATEGORY_ENDOWMENT, _INVOICE_CATEGORY_IRRECOVERABLE):
        fallback = _matching_payment_spec_for_category(
            specs_by_category,
            row,
            _INVOICE_CATEGORY_NORMAL,
        )
        if fallback:
            return fallback, True
    return None, False


def _should_ignore_payment_movement(movement, commitment_status_token, include_piggy_status=False, piggy_status_token=None):
    if (
        commitment_status_token
        and movement.previous_status_id
        and movement.previous_status
        and movement.previous_status.token == commitment_status_token
    ):
        return True
    payment = movement.payment
    if not payment:
        return True
    is_piggy_status = bool(
        include_piggy_status
        and piggy_status_token
        and movement.current_status_id
        and movement.current_status
        and movement.current_status.token == piggy_status_token
    )
    if is_piggy_status:
        return False
    has_invoice_or_commitment = bool(payment.invoice_id or payment.commitment_deposit_id)
    payment_type_token = movement.payment_type.token if movement.payment_type_id and movement.payment_type else None
    if has_invoice_or_commitment and payment_type_token == 'BALANCE':
        return True
    return False


def _load_payment_rows(movements):
    if not hasattr(movements, 'select_related'):
        return []

    commitment_status_token = None
    try:
        commitment_status_token = ConfigProject.objects.get(token='invoice_status_commitment_token').value
    except ConfigProject.DoesNotExist:
        commitment_status_token = None

    configs_by_exploitation, default_config = _accounting_config_snapshots_by_exploitation()
    any_include_piggy_status = default_config.get('include_piggy_status_payments') or any(
        snap.get('include_piggy_status_payments') for snap in configs_by_exploitation.values()
    )
    piggy_status_token = _piggy_status_token() if any_include_piggy_status else None

    queryset = movements.filter(is_active=True).select_related(
        'payment',
        'payment__invoice',
        'payment__invoice__contract',
        'payment__invoice__contract_request',
        'payment__invoice__contract_termination__contract',
        'payment__commitment_deposit',
        'payment__commitment_deposit__contract',
        'payment__commitment_deposit__contract__supply_point_default__connection',
        'payment__contract',
        'payment__contract__supply_point_default__connection',
        'payment__person',
        'payment_type',
        'previous_status',
        'current_status',
    )

    rows = []
    for movement in queryset.iterator(chunk_size=2000):
        # if _should_ignore_payment_movement(
        #     movement, commitment_status_token,
        #     include_piggy_status=config.get('include_piggy_status_payments'),
        #     piggy_status_token=piggy_status_token,
        # ):
        #     continue
        payment = movement.payment
        if payment is None:
            continue
        invoice = payment.invoice
        contract = _payment_contract(payment)
        if invoice is not None:
            exploitation_id = invoice.exploitation_id
            origin_id, use_type_id = _invoice_match_ids(invoice)
            invoice_category = _movement_invoice_category(invoice)
        else:
            exploitation_id = _contract_exploitation_id(contract)
            origin_id = None
            use_type_id = contract.use_type_id if contract is not None else None
            invoice_category = _INVOICE_CATEGORY_NORMAL

        config = _config_for_exploitation(
            configs_by_exploitation, default_config, exploitation_id,
        )
        payment_type = movement.payment_type if movement.payment_type_id else None
        payment_type_token = payment_type.token if payment_type else None
        is_piggy_status = bool(
            piggy_status_token
            and movement.current_status_id
            and movement.current_status
            and movement.current_status.token == piggy_status_token
        )
        row = {
            'movement_id': movement.id,
            'movement_date': movement.movement_date,
            'payment_type_id': movement.payment_type_id,
            'payment_type_token': payment_type_token,
            'payment_type_name': _optional_text(payment_type.name) if payment_type else '',
            'payment_origin': _movement_payment_origin(payment_type_token, movement.payment_origin),
            'payment_bank': movement.payment_bank,
            'is_positive': bool(movement.is_positive),
            'amount': payment.amount,
            'has_invoice': bool(payment.invoice_id),
            'has_commitment': bool(payment.commitment_deposit_id),
            'has_contract': bool(contract),
            'has_person': bool(payment.person_id),
            'exploitation_id': exploitation_id,
            'origin_id': origin_id,
            'use_type_id': use_type_id,
            'invoice_category': invoice_category,
            'customer_token_final': (
                getattr(invoice, 'customer_token_final', None) if invoice is not None else None
            ),
            'payer_token_final': (
                getattr(invoice, 'payer_token_final', None) if invoice is not None else None
            ),
            'payment_type_token_final': (
                getattr(invoice, 'payment_type_token_final', None) if invoice is not None else None
            ),
            'is_piggy_status': is_piggy_status,
        }
        row['is_piggybank'] = _is_piggybank_payment(row, config)
        row['is_outgoing'] = _is_outgoing_payment(row)
        if row['is_piggybank']:
            rules = _piggybank_direction_rules(row, config)
            row['piggy_declare_as'] = rules['declare_as']
            row['piggy_counter_declare_as'] = rules['counter_declare_as']
            row['piggy_counter_pricing_id'] = rules['counter_pricing_id']
        else:
            row['piggy_declare_as'] = None
            row['piggy_counter_declare_as'] = None
            row['piggy_counter_pricing_id'] = None
        row['signed_amount'] = _payment_signed_amount(row, config)
        rows.append(row)
    return rows


def _select_invoice_debt_spec(matched):
    """Pick the clients account for a payment counterpart from matched specs."""
    mains = [spec for spec in matched if spec['has_taxes_and_subtotals']]
    if mains:
        best_level = max(spec['level'] for spec in mains)
        best = [spec for spec in mains if spec['level'] == best_level]
        best.sort(key=lambda spec: (spec['exploitation_id'] is None, spec['id']))
        return [best[0]]
    if len(matched) == 1:
        return matched
    return []


def _invoice_debt_specs(specs_by_category, row, category=None):
    """Original invoice accounts that take this payment as have.

    Invoice payments prefer the most specific origin/contract-type account
    that carries both taxes and the subtotal. Lower-level mains stay
    eligible, so a base clients account is still used when the specific
    match is only taxes or only the subtotal. Commitment-deposit payments
    (no invoice) use the same matching from the commitment contract and
    land on that clients account too. Piggy-bank payments use AccountingConfig
    counter pricing instead of invoice matching.

    Payment defaults can still match when no same-exploitation payment
    pricing exists, so if no clients account matches that exploitation,
    fall back to the best clients account of the same category ignoring
    exploitation. That keeps the bank line and its 430 counterpart paired.

    category overrides the row invoice_category (used when an
    endowment/irrecoverable collection falls back to a normal payment).
    """
    if row.get('is_piggybank'):
        return []
    if not row.get('has_invoice') and not row.get('has_commitment'):
        return []
    lookup_category = category if category is not None else row['invoice_category']
    specs = specs_by_category.get(lookup_category, ())
    matched = [spec for spec in specs if _invoice_matches_spec(spec, row)]
    selected = _select_invoice_debt_spec(matched)
    if selected:
        return selected

    # Same filters as _invoice_matches_spec, but allow another exploitation's
    # clients account when payment default already accepted this movement.
    matched = [
        spec for spec in specs
        if _invoice_matches_spec({**spec, 'exploitation_id': None}, row)
    ]
    return _select_invoice_debt_spec(matched)


def _merge_invoice_amount_groups(target, source):
    """Merge payment-triggered invoice group buckets into existing amounts."""
    if not source:
        return target
    for pricing_id, groups in source.items():
        target_groups = target.setdefault(pricing_id, {})
        for group_key, bucket in (groups or {}).items():
            override = _bucket_concept_override(bucket)
            dest = _ensure_invoice_group(
                target_groups,
                group_key,
                origin_name=bucket.get('origin_name'),
                concept_override=override,
                register_share_category=bucket.get('register_share_category'),
                register_key=bucket.get('register_key'),
                movement_date=bucket.get('movement_date'),
            )
            dest['subtotal'] += _decimal_amount(bucket.get('subtotal'))
            dest['total'] += _decimal_amount(bucket.get('total'))
            _merge_iva_amounts(dest['iva_bases'], bucket.get('iva_bases'))
    return target


def _add_payment_amount_to_invoice_groups(
    groups_by_pricing,
    specs,
    row,
    amount,
    sign,
    origin_names,
    mains_only=False,
    register_key=None,
):
    """Add a flat payment amount to invoice declare/undeclare groups."""
    matched = _matching_specs(specs, row)
    written = []
    signed = Decimal(sign) * _decimal_amount(amount)
    if signed == 0:
        return written
    movement_date = row.get('movement_date')
    for spec in matched:
        if mains_only and not spec['has_taxes_and_subtotals']:
            continue
        base_key = _invoice_group_key(spec, row)
        # Split by payment register so each movement/group keeps its asiento.
        group_key = (base_key, register_key) if register_key is not None else base_key
        origin_id = (
            _origin_id_from_invoice_group_key(base_key)
            if spec.get('separate_by_origin')
            else None
        )
        origin_name = origin_names.get(origin_id) if spec.get('separate_by_origin') else None
        override = _matched_concept_rule(spec, row)
        bucket = _ensure_invoice_group(
            groups_by_pricing.setdefault(spec['id'], {}),
            group_key,
            origin_name,
            concept_override=override,
            register_key=register_key,
            movement_date=movement_date,
        )
        bucket['subtotal'] += signed
        bucket['total'] += signed
        written.append(spec)
    return written


def _previous_invoice_restore_specs(invoice_specs_by_category, row, current_category):
    """Accounts that were undeclared_previous when current_category was declared."""
    if current_category == _INVOICE_CATEGORY_ENDOWMENT:
        return _matching_specs(
            invoice_specs_by_category.get(_INVOICE_CATEGORY_NORMAL, ()),
            row,
        )
    if current_category == _INVOICE_CATEGORY_IRRECOVERABLE:
        endowment_matched = _matching_specs(
            invoice_specs_by_category.get(_INVOICE_CATEGORY_ENDOWMENT, ()),
            row,
        )
        if endowment_matched:
            return endowment_matched
        return _matching_specs(
            invoice_specs_by_category.get(_INVOICE_CATEGORY_NORMAL, ()),
            row,
        )
    return []


def _payment_fallback_suppresses_counterpart(row, amount, invoice_specs_by_category):
    """True when fallback collection only needs bank + endowment/irrecoverable reversal."""
    current_category = row.get('invoice_category')
    if current_category not in (_INVOICE_CATEGORY_ENDOWMENT, _INVOICE_CATEGORY_IRRECOVERABLE):
        return False
    if not row.get('has_invoice') or _decimal_amount(amount) <= 0:
        return False
    matched = _matching_specs(
        invoice_specs_by_category.get(current_category, ()),
        row,
    )
    if not matched:
        return False
    return not any(spec.get('restore_previous_on_payment', True) for spec in matched)


def _apply_payment_category_fallback_undeclare(
    row,
    amount,
    invoice_specs_by_category,
    undeclare_groups,
    restore_groups,
    origin_names,
    register_key=None,
):
    """Undeclare endowment/irrecoverable invoice lines for a fallback collection.

    When a positive payment on an endowment/irrecoverable invoice has no
    payment pricing for that category, reverse the paid amount on the
    matching invoice pricing. If that pricing used undeclare_previous and
    restore_previous_on_payment, also restore the previous tier (mains only).

    register_key ties the reversal (+ restore) to the payment asiento.

    Returns whether the payment counterpart should land on the previous
    (normal) clients account. False means only the bank payment line is needed
    alongside the endowment/irrecoverable reversal.
    """
    current_category = row.get('invoice_category')
    if current_category not in (_INVOICE_CATEGORY_ENDOWMENT, _INVOICE_CATEGORY_IRRECOVERABLE):
        return True
    if not row.get('has_invoice') or _decimal_amount(amount) <= 0:
        return True

    matched = _add_payment_amount_to_invoice_groups(
        undeclare_groups,
        invoice_specs_by_category.get(current_category, ()),
        row,
        amount,
        -1,
        origin_names,
        mains_only=False,
        register_key=register_key,
    )
    if not matched:
        return True

    restore_on_payment = any(
        spec.get('restore_previous_on_payment', True) for spec in matched
    )
    if not restore_on_payment:
        return False

    if not any(spec.get('undeclare_previous') for spec in matched):
        return True

    restore_specs = _previous_invoice_restore_specs(
        invoice_specs_by_category,
        row,
        current_category,
    )
    mains = [spec for spec in restore_specs if spec.get('has_taxes_and_subtotals')]
    if not mains:
        return True
    _add_payment_amount_to_invoice_groups(
        restore_groups,
        mains,
        row,
        amount,
        1,
        origin_names,
        mains_only=True,
        register_key=register_key,
    )
    return True


def _payment_is_catch_all(spec):
    """is_default (legacy) or covers_undeclared (REST) payment catch-all."""
    return bool(spec.get('is_default') or spec.get('covers_undeclared'))


def _payment_separates_by_type(spec):
    """Only separate_by_type splits lines by payment type (and names them).

    is_default / covers_undeclared only decide which movements the pricing
    claims; they never force the split. A catch-all can span any number of
    types (even none declared), so it honours the flag directly.
    """
    if not spec.get('separate_by_type'):
        return False
    return _payment_is_catch_all(spec) or len(spec['payment_type_ids']) > 1


def _payment_type_detail(spec, row):
    """With separate_by_type, split lines by type and append the type name."""
    if not _payment_separates_by_type(spec):
        return None, None
    payment_type_name = _optional_text(row.get('payment_type_name'))
    if not payment_type_name:
        return row.get('payment_type_id'), None
    return row.get('payment_type_id'), payment_type_name


def _payment_origin_detail(spec, row):
    """Grouped BANK_PAYMENT lines split by movement origin.

    Missing origin is already box office, so it stays out of other payment types.
    """
    if not spec.get('separate_by_payment_origin'):
        return None, None
    if row.get('payment_type_token') != _BANK_PAYMENT_TOKEN:
        return None, None
    origin = row.get('payment_origin') or 'box_office'
    return origin, _payment_origin_label(origin)


def _payment_sign_group_key(amount, separate_by_sign):
    """When separate_by_sign, bucket by signed amount polarity (None = net)."""
    if not separate_by_sign:
        return None
    return 'negative' if _decimal_amount(amount) < 0 else 'positive'


def _payment_register_key(
    payment_pricing_id,
    movement_date,
    type_key,
    payment_type_name,
    origin_key,
    movement_declare_as,
    concept_rule_key=None,
    sign_key=None,
):
    """Stable id shared by a payment line and its counterpart/counter lines."""
    return (
        'payment',
        payment_pricing_id,
        str(movement_date or ''),
        type_key,
        payment_type_name or '',
        origin_key,
        movement_declare_as,
        concept_rule_key,
        sign_key,
    )


def _is_payment_register_key(register_key):
    return isinstance(register_key, tuple) and register_key and register_key[0] == 'payment'


def _concept_rule_key_from_rule(rule):
    if not rule:
        return None
    return (
        rule.get('position'),
        rule.get('concept_token'),
        bool(rule.get('apply_to_return')),
    )


def _group_lines_by_register_key(lines):
    """Keep lines that share a register_key contiguous in file order.

    First occurrence of a key fixes the group's position; later lines with
    the same key are appended to that group (preserving relative order).
    """
    groups = OrderedDict()
    for line in lines:
        key = line.get('register_key')
        if key is None:
            key = ('line', id(line))
        if key not in groups:
            groups[key] = []
        groups[key].append(line)

    grouped = []
    for group in groups.values():
        grouped.extend(group)
    return grouped


def _merge_payment_counterpart_lines(lines):
    """Sum payment counterpart lines that land on the very same account.

    Counterpart (have) lines are emitted once per invoice pricing, so several
    pricings sharing the same account (concept + pricing token), title, side,
    cost center and register would print as separate lines. Lines are merged
    only when everything that is written to the export matches; the
    exploitation is not part of the key because it is not exported here.
    Totals are rounded to cents after summing.
    """
    merged = OrderedDict()
    for line in lines:
        # main/iva accounts are only exported on lines that carry IVA.
        has_iva = _sum_iva_values(line.get('iva') or _empty_iva_values(), 'base') != 0
        main_accounting = line.get('main_accounting') if has_iva else None
        iva_accounting = line.get('iva_accounting') if has_iva else None
        key = (
            line.get('register_key'),
            line.get('accounting_concept'),
            line.get('accounting_pricing'),
            line.get('accounting_pricing_name'),
            line.get('declare_as'),
            line.get('cost_center_code'),
            line.get('share_declared_as_title'),
            line.get('movement_date'),
            line.get('name'),
            line.get('category'),
            line.get('invoice_category'),
            line.get('return_category'),
            main_accounting.id if main_accounting is not None else None,
            iva_accounting.id if iva_accounting is not None else None,
            bool(line.get('is_invoice')),
            line.get('register_key') is None and id(line),
        )
        existing = merged.get(key)
        if existing is None:
            merged[key] = dict(line)
        else:
            existing['total'] = round(
                _as_float(existing.get('total')) + _as_float(line.get('total')), 2,
            )
    return list(merged.values())


def _interleave_payment_register_lines(debt_lines, payment_lines):
    """Keep each payment have next to its matching payment/counter line.

    Register numbers are assigned in file order, so pairing by register_key
    here makes each movement appear as consecutive lines with the same
    register (clients/have first, then the payment account).
    """
    groups = OrderedDict()

    def _append(line, side):
        key = line.get('register_key')
        if key is None:
            key = ('line', id(line))
        if key not in groups:
            groups[key] = {'debt': [], 'payment': []}
        groups[key][side].append(line)

    for line in debt_lines:
        _append(line, 'debt')
    for line in payment_lines:
        _append(line, 'payment')

    interleaved = []
    for group in groups.values():
        interleaved.extend(group['debt'])
        interleaved.extend(group['payment'])
    return interleaved


def _payment_origin_names(invoice_specs_by_category):
    if not any(
        spec.get('separate_by_origin')
        for specs in invoice_specs_by_category.values()
        for spec in specs
    ):
        return {}
    return {
        origin.id: origin.name
        for origin in ProductOrigin.objects.all().only('id', 'name')
    }


def _payment_title_share_lookup(invoice_specs_by_category, specs_by_id):
    """Map pricing id → spec fields used for shared declare-as titles."""
    lookup = {}
    for specs in (invoice_specs_by_category or {}).values():
        for spec in specs or ():
            if spec.get('id') is not None:
                lookup[spec['id']] = spec
    for pricing_id, spec in (specs_by_id or {}).items():
        lookup[pricing_id] = spec
    return lookup


def _shared_declared_as_title(payment_spec, counterpart_spec, amount):
    """Title to reuse on counterpart/related lines when either side opts in.

    Payment pricing wins when both set declared_as_on_counterpart.
    """
    negative = _as_float(amount) < 0
    if payment_spec and payment_spec.get('declared_as_on_counterpart'):
        title = (
            payment_spec.get('return_name') if negative else payment_spec.get('name')
        ) or ''
        return _optional_text(title)
    if counterpart_spec and counterpart_spec.get('declared_as_on_counterpart'):
        title = (
            counterpart_spec.get('return_name') if negative else counterpart_spec.get('name')
        ) or ''
        return _optional_text(title)
    return None


def _accumulate_payment_rows(rows, specs_by_category, specs_by_id, invoice_specs_by_category):
    """Split each movement into a payment line and a matching counter line.

    Normal payments: debt on the payment account, have on the invoice account.
    Piggy-bank payments: declare_as / counter from AccountingConfig.
    """
    buckets = {pricing_id: [] for pricing_id in specs_by_id}
    grouped_totals = defaultdict(lambda: defaultdict(lambda: Decimal('0')))
    debt_totals = defaultdict(lambda: Decimal('0'))
    counter_totals = defaultdict(lambda: Decimal('0'))
    # register_key → shared declare-as title (payment or counterpart opt-in).
    shared_titles_by_register = {}
    restore_groups = {}
    undeclare_groups = {}
    origin_names = _payment_origin_names(invoice_specs_by_category)
    title_lookup = _payment_title_share_lookup(invoice_specs_by_category, specs_by_id)

    for row in rows:
        spec, used_fallback = _matching_payment_spec(specs_by_category, row)
        if not spec:
            continue
        amount = row['signed_amount']
        debt_category = (
            _INVOICE_CATEGORY_NORMAL
            if used_fallback
            else row['invoice_category']
        )
        invoice_specs = _invoice_debt_specs(
            invoice_specs_by_category,
            row,
            category=debt_category,
        )
        invoice_id = invoice_specs[0]['id'] if invoice_specs else None
        default_type_key, payment_type_name = _payment_type_detail(spec, row)
        # Piggy-bank forces the column via AccountingConfig; otherwise the
        # payment pricing's declare_as / return_* settings apply later.
        movement_declare_as = row.get('piggy_declare_as') if row.get('is_piggybank') else None
        counter_declare_as = row.get('piggy_counter_declare_as')
        counter_pricing_id = row.get('piggy_counter_pricing_id')
        if row.get('is_piggybank'):
            invoice_id = None

        # Explicit counterpart on the payment pricing overrides invoice matching.
        counterpart_pricing_id = spec.get('counterpart_pricing_id')
        if counterpart_pricing_id and not row.get('is_piggybank'):
            invoice_id = counterpart_pricing_id

        # Decide whether fallback undeclare replaces the clients have before
        # building the payment register_key (so reversal shares that asiento).
        if used_fallback and _payment_fallback_suppresses_counterpart(
            row, amount, invoice_specs_by_category,
        ):
            invoice_id = None

        payment_concept_rule = _match_concept_token_rule(
            spec.get('concept_token_rules') or [],
            row,
        )
        payment_concept_rule_key = _concept_rule_key_from_rule(payment_concept_rule)
        invoice_concept_rule_key = None
        if invoice_id is not None and invoice_specs:
            invoice_concept_rule_key = _concept_rule_key_from_rule(
                _match_concept_token_rule(
                    invoice_specs[0].get('concept_token_rules') or [],
                    row,
                )
            )

        separate_by_type = _payment_separates_by_type(spec)
        if not spec['grouped_lines']:
            type_key = default_type_key
            origin_key = None
            origin_name = None
            sign_key = None
            register_concept_key = payment_concept_rule_key or invoice_concept_rule_key
        else:
            type_key = row['payment_type_id'] if separate_by_type else None
            origin_key, origin_name = _payment_origin_detail(spec, row)
            sign_key = _payment_sign_group_key(amount, spec.get('separate_by_sign'))
            register_concept_key = payment_concept_rule_key

        register_key = _payment_register_key(
            spec['id'],
            row['movement_date'],
            type_key,
            payment_type_name,
            origin_key,
            movement_declare_as,
            register_concept_key,
            sign_key,
        )

        _trace(
            'payment', row['movement_id'],
            pricing_id=spec['id'], counterpart_pricing_id=invoice_id,
            used_fallback=bool(used_fallback), amount=amount,
            register_key=register_key, declare_as=movement_declare_as,
            is_piggybank=bool(row.get('is_piggybank')),
            counter_pricing_id=counter_pricing_id, counter_declare_as=counter_declare_as,
        )

        fallback_share_spec = None
        if used_fallback:
            restore_clients_counterpart = _apply_payment_category_fallback_undeclare(
                row,
                amount,
                invoice_specs_by_category,
                undeclare_groups,
                restore_groups,
                origin_names,
                register_key=register_key,
            )
            if not restore_clients_counterpart:
                # Endowment/irrecoverable reversal replaces the normal-clients have.
                invoice_id = None
            # Prefer sharing the undeclared category pricing's declare-as title
            # (e.g. DOTACIO) onto the bank line when that pricing opts in.
            fallback_share_spec = next(
                (
                    cat_spec
                    for cat_spec in _matching_specs(
                        invoice_specs_by_category.get(row.get('invoice_category'), ()),
                        row,
                    )
                    if cat_spec.get('declared_as_on_counterpart')
                ),
                None,
            )

        counterpart_spec = title_lookup.get(invoice_id) if invoice_id is not None else None
        if counterpart_spec is None and counter_pricing_id:
            counterpart_spec = title_lookup.get(counter_pricing_id)
        # Fallback undeclare target wins over a normal clients counterpart when
        # that category pricing opted into shared declare-as titles.
        shared_title = _shared_declared_as_title(
            spec,
            fallback_share_spec or counterpart_spec,
            amount,
        )
        if shared_title:
            shared_titles_by_register[register_key] = shared_title

        if not spec['grouped_lines']:
            bucket_entry = {
                'movement_date': row['movement_date'],
                'total': amount,
                'payment_type_name': payment_type_name,
                'register_key': register_key,
            }
            if movement_declare_as in (_DECLARE_DEBT, _DECLARE_HAVE):
                bucket_entry['declare_as'] = movement_declare_as
            if payment_concept_rule_key:
                bucket_entry['concept_token_override'] = payment_concept_rule_key[1]
                bucket_entry['concept_token_override_apply_to_return'] = bool(
                    payment_concept_rule_key[2]
                )
                bucket_entry['concept_token_override_source'] = 'own'
            if shared_title:
                shared_line_name = _payment_line_name(shared_title, payment_type_name)
                bucket_entry['share_declared_as_title'] = shared_line_name
                # Only override the bank title when the counterpart opted in.
                if not spec.get('declared_as_on_counterpart'):
                    bucket_entry['line_name'] = shared_line_name
            buckets[spec['id']].append(bucket_entry)
            if invoice_id is not None:
                debt_totals[(
                    spec['id'],
                    invoice_id,
                    row['movement_date'],
                    default_type_key,
                    payment_type_name,
                    None,
                    None,
                    'have',
                    movement_declare_as,
                    invoice_concept_rule_key,
                    None,
                )] += amount
            elif (
                row.get('is_piggybank')
                and counter_pricing_id
                and counter_declare_as
                and counter_declare_as != 'none'
            ):
                counter_totals[(
                    counter_pricing_id,
                    row['movement_date'],
                    default_type_key,
                    payment_type_name,
                    None,
                    None,
                    counter_declare_as,
                    spec['id'],
                    movement_declare_as,
                    None,
                    None,
                )] += amount
            continue

        group_key = (
            row['movement_date'],
            type_key,
            payment_type_name,
            origin_key,
            origin_name,
            movement_declare_as,
            payment_concept_rule_key,
            sign_key,
        )
        grouped_totals[spec['id']][group_key] += amount
        if invoice_id is not None:
            debt_totals[(
                spec['id'],
                invoice_id,
                row['movement_date'],
                type_key,
                payment_type_name,
                origin_key,
                origin_name,
                'have',
                movement_declare_as,
                invoice_concept_rule_key,
                sign_key,
            )] += amount
        elif (
            row.get('is_piggybank')
            and counter_pricing_id
            and counter_declare_as
            and counter_declare_as != 'none'
        ):
            counter_totals[(
                counter_pricing_id,
                row['movement_date'],
                type_key,
                payment_type_name,
                origin_key,
                origin_name,
                counter_declare_as,
                spec['id'],
                movement_declare_as,
                None,
                sign_key,
            )] += amount

    for pricing_id, groups in grouped_totals.items():
        for (
            movement_date,
            _payment_type_id,
            payment_type_name,
            _origin_key,
            origin_name,
            declare_as,
            concept_rule_key,
            sign_key,
        ), total in groups.items():
            detail_name = _payment_detail_name(payment_type_name, origin_name)
            register_key = _payment_register_key(
                pricing_id,
                movement_date,
                _payment_type_id,
                payment_type_name,
                _origin_key,
                declare_as,
                concept_rule_key,
                sign_key,
            )
            bucket_entry = {
                'movement_date': movement_date,
                'total': total,
                'payment_type_name': detail_name,
                'register_key': register_key,
            }
            if declare_as in (_DECLARE_DEBT, _DECLARE_HAVE):
                bucket_entry['declare_as'] = declare_as
            if concept_rule_key:
                bucket_entry['concept_token_override'] = concept_rule_key[1]
                bucket_entry['concept_token_override_apply_to_return'] = bool(concept_rule_key[2])
                bucket_entry['concept_token_override_source'] = 'own'
            shared_title = shared_titles_by_register.get(register_key)
            if shared_title:
                shared_line_name = _payment_line_name(shared_title, detail_name)
                bucket_entry['share_declared_as_title'] = shared_line_name
                payment_spec = specs_by_id.get(pricing_id) or {}
                # Only override the bank title when the counterpart opted in.
                if not payment_spec.get('declared_as_on_counterpart'):
                    bucket_entry['line_name'] = shared_line_name
            buckets[pricing_id].append(bucket_entry)

    debt_entries = defaultdict(list)
    for (
        payment_id,
        invoice_id,
        movement_date,
        _type_key,
        payment_type_name,
        _origin_key,
        origin_name,
        declare_as,
        movement_declare_as,
        concept_rule_key,
        sign_key,
    ), total in debt_totals.items():
        spec = specs_by_id[payment_id]
        counterpart_spec = title_lookup.get(invoice_id) or {}
        detail_name = _payment_detail_name(payment_type_name, origin_name)
        shared_title = _shared_declared_as_title(spec, counterpart_spec, total)
        if shared_title:
            title_base = shared_title
        else:
            title_base = (
                spec.get('return_name') if total < 0 else spec.get('name')
            ) or ''
        line_name = _payment_line_name(title_base, detail_name)
        entry = {
            'total': total,
            'movement_date': movement_date,
            'line_name': line_name,
            'payment_pricing_id': payment_id,
            'declare_as': declare_as,
            'register_key': _payment_register_key(
                payment_id,
                movement_date,
                _type_key,
                payment_type_name,
                _origin_key,
                movement_declare_as,
                concept_rule_key,
                sign_key,
            ),
        }
        if shared_title:
            entry['share_declared_as_title'] = line_name
        if concept_rule_key:
            entry['concept_token_override'] = concept_rule_key[1]
            entry['concept_token_override_apply_to_return'] = bool(concept_rule_key[2])
            entry['concept_token_override_source'] = 'own'
        if spec.get('cost_center_on_counterpart') and spec.get('cost_center_code'):
            entry['cost_center_code'] = spec['cost_center_code']
        debt_entries[invoice_id].append(entry)
    for entries in debt_entries.values():
        entries.sort(key=lambda entry: (
            (entry['line_name'] or '').lower(),
            entry['movement_date'] is None,
            str(entry['movement_date'] or ''),
            entry['payment_pricing_id'],
        ))

    counter_entries = defaultdict(list)
    for (
        counter_pricing_id,
        movement_date,
        _type_key,
        payment_type_name,
        _origin_key,
        origin_name,
        declare_as,
        payment_id,
        movement_declare_as,
        concept_rule_key,
        sign_key,
    ), total in counter_totals.items():
        spec = specs_by_id.get(payment_id) or {}
        counterpart_spec = title_lookup.get(counter_pricing_id) or {}
        detail_name = _payment_detail_name(payment_type_name, origin_name)
        shared_title = _shared_declared_as_title(spec, counterpart_spec, total)
        if shared_title:
            title_base = shared_title
        else:
            title_base = (
                spec.get('return_name') if total < 0 else spec.get('name')
            ) or ''
        line_name = _payment_line_name(title_base, detail_name)
        entry = {
            'total': total,
            'movement_date': movement_date,
            'line_name': line_name,
            'payment_pricing_id': payment_id,
            'declare_as': declare_as,
            'register_key': _payment_register_key(
                payment_id,
                movement_date,
                _type_key,
                payment_type_name,
                _origin_key,
                movement_declare_as,
                concept_rule_key,
                sign_key,
            ),
        }
        if shared_title:
            entry['share_declared_as_title'] = line_name
        if concept_rule_key:
            entry['concept_token_override'] = concept_rule_key[1]
            entry['concept_token_override_apply_to_return'] = bool(concept_rule_key[2])
            entry['concept_token_override_source'] = 'own'
        if spec.get('cost_center_on_counterpart') and spec.get('cost_center_code'):
            entry['cost_center_code'] = spec['cost_center_code']
        counter_entries[counter_pricing_id].append(entry)
    for entries in counter_entries.values():
        entries.sort(key=lambda entry: (
            (entry['line_name'] or '').lower(),
            entry['movement_date'] is None,
            str(entry['movement_date'] or ''),
            entry['payment_pricing_id'],
        ))

    return buckets, debt_entries, restore_groups, undeclare_groups, counter_entries


def _group_payment_amounts(accounting_pricings, movements):
    """Assign each payment movement to one payment accounting pricing.

    Non-catch-all pricings are matched by payment type, IBAN nationality,
    incoming/outgoing, invoice_category and, when BANK_PAYMENT is the only
    type, payment origin. is_default or covers_undeclared is only used when
    nothing else matches. Endowment/irrecoverable movements without a
    matching payment category fall back to normal payment pricing and
    undeclare the paid amount on the related invoice pricing.

    The payment account receives the amount as debt (or AccountingConfig
    declare_as for piggy-bank). The counterpart lands on the invoice
    account or on AccountingConfig counter pricing.
    """
    specs_by_category = defaultdict(lambda: {'specific': [], 'default': []})
    specs_by_id = {}
    invoice_specs_by_category = defaultdict(list)
    mains_by_exploitation = _main_accounting_by_exploitation(accounting_pricings)
    for accounting_pricing in accounting_pricings:
        concept = accounting_pricing.accounting_concept
        if not concept or not concept.is_active:
            continue
        if concept.category == 'invoice':
            main_accounting = mains_by_exploitation.get(accounting_pricing.exploitation_id)
            spec = _invoice_spec(accounting_pricing, main_accounting=main_accounting)
            invoice_specs_by_category[spec['category']].append(spec)
            continue
        if concept.category != 'payment':
            continue
        spec = _payment_spec(accounting_pricing)
        specs_by_id[spec['id']] = spec
        bucket_key = 'default' if _payment_is_catch_all(spec) else 'specific'
        specs_by_category[spec['category']][bucket_key].append(spec)

    return _accumulate_payment_rows(
        _load_payment_rows(movements),
        specs_by_category,
        specs_by_id,
        invoice_specs_by_category,
    )


def _get_payment_category_lines(accounting_pricing, bucket_entries, iva_accounting=None, main_accounting=None):
    concept = accounting_pricing.accounting_concept
    accounting_type = concept.type
    add_subtotals = bool(accounting_type and accounting_type.add_subtotals)
    add_taxes = bool(accounting_type and accounting_type.add_taxes)
    cost_center_code = (
        accounting_pricing.accounting_cost_center.token
        if accounting_pricing.accounting_cost_center_id and accounting_pricing.accounting_cost_center
        else None
    )
    invoice_category = _normalize_invoice_category(accounting_pricing.invoice_category)
    lines = []

    for entry in bucket_entries or ():
        total_amount = _as_float(entry.get('total'))
        if total_amount == 0:
            continue

        iva_values = _empty_iva_values()
        subtotal = 0.00
        total = total_amount
        if add_subtotals:
            subtotal = total_amount
            total = total_amount
        elif add_taxes:
            total = total_amount

        override = _bucket_concept_override(entry)
        line_name = _optional_text(entry.get('line_name'))
        line = {
            'accounting_concept': _line_concept_token(
                accounting_pricing,
                total,
                return_category='payment',
                concept_override=override,
            ),
            'accounting_pricing': accounting_pricing.token,
            'use_register_date': bool(getattr(accounting_pricing, 'use_register_date', False)),
            'accounting_pricing_name': line_name or _line_title(
                accounting_pricing,
                entry.get('payment_type_name'),
                is_return=total_amount < 0,
            ),
            'name': concept.name,
            'exploitation': accounting_pricing.exploitation,
            'category': concept.category,
            'invoice_category': invoice_category,
            'iva': iva_values,
            'subtotal': _as_float(subtotal),
            'total': _as_float(total),
            'movement_date': entry.get('movement_date'),
            'is_invoice': False,
            'return_category': 'payment',
            'iva_accounting': iva_accounting if add_taxes and not add_subtotals else None,
            'main_accounting': main_accounting,
            'cost_center_code': cost_center_code,
        }
        shared_title = _optional_text(entry.get('share_declared_as_title')) or line_name
        if shared_title and (
            entry.get('share_declared_as_title')
            or getattr(accounting_pricing, 'declared_as_on_counterpart', False)
        ):
            line['share_declared_as_title'] = shared_title
        # Piggy-bank rules may force a column; otherwise pricing.declare_as applies.
        if entry.get('declare_as') in (_DECLARE_DEBT, _DECLARE_HAVE):
            line['declare_as'] = entry['declare_as']
        if entry.get('register_key') is not None:
            line['register_key'] = entry['register_key']
        lines.append(line)
    return lines


def _get_payment_debt_line(
    accounting_pricing,
    total,
    main_accounting=None,
    line_name=None,
    movement_date=None,
    declare_as='have',
    register_key=None,
    concept_override=None,
    cost_center_code=None,
    share_declared_as_title=None,
):
    """Counterpart line for a payment (invoice have, or piggy-bank counter)."""
    if total is None:
        return None
    total_amount = _as_float(total)
    if total_amount == 0:
        return None
    concept = accounting_pricing.accounting_concept
    if not concept:
        return None
    resolved_name = line_name if line_name else _line_title(accounting_pricing)
    line = {
        'accounting_concept': _line_concept_token(
            accounting_pricing,
            total_amount,
            return_category='payment',
            concept_override=concept_override,
        ),
        'accounting_pricing': accounting_pricing.token,
        'use_register_date': bool(getattr(accounting_pricing, 'use_register_date', False)),
        'accounting_pricing_name': resolved_name,
        'name': concept.name,
        'exploitation': accounting_pricing.exploitation,
        'category': concept.category,
        'invoice_category': _normalize_invoice_category(accounting_pricing.invoice_category),
        'iva': _empty_iva_values(),
        'subtotal': 0.00,
        'total': total_amount,
        'is_invoice': False,
        'declare_as': declare_as or 'have',
        'return_category': 'payment',
        'iva_accounting': None,
        'main_accounting': main_accounting,
        # Normally empty; payment pricing may opt in via cost_center_on_counterpart.
        'cost_center_code': cost_center_code,
    }
    shared_title = (
        _optional_text(share_declared_as_title)
        or (
            resolved_name
            if getattr(accounting_pricing, 'declared_as_on_counterpart', False)
            else None
        )
    )
    if shared_title:
        line['share_declared_as_title'] = shared_title
    if movement_date is not None:
        line['movement_date'] = movement_date
    if register_key is not None:
        line['register_key'] = register_key
    return line


def describe_debt_have(
    accounting_pricing,
    amount,
    return_category,
    is_invoice=False,
    undeclared=False,
    declare_as=None,
    undeclare_declare_as=None,
    undeclare_sign=None,
):
    """(debt, have) an amount gets on a pricing, with the export's own rules."""
    line = {
        'total': amount,
        'subtotal': amount,
        'return_category': return_category,
        'is_invoice': is_invoice,
        'undeclared': undeclared,
        'iva': {},
    }
    if declare_as in (_DECLARE_DEBT, _DECLARE_HAVE):
        line['declare_as'] = declare_as
    if undeclared and undeclare_declare_as in (_DECLARE_DEBT, _DECLARE_HAVE):
        line['undeclare_override_declare_as'] = undeclare_declare_as
        line['undeclare_override_sign'] = _normalize_sign(
            undeclare_sign, fallback=_SIGN_NEGATIVE,
        )
    return _line_debt_have(_apply_declare_settings(line, accounting_pricing))


def _line_debt_have(line):
    """Resolve debt/have amounts from declare_as (same rules as XML export)."""
    declare_as = line.get('declare_as')
    total = line.get('total')
    if declare_as == 'have':
        return 0.00, total
    if declare_as == 'debt' or line.get('is_invoice'):
        return total, 0.00
    return 0.00, total


def _assign_register_number(line, register_numbers_by_key, next_register_number):
    register_key = line.get('register_key')
    if register_key is None:
        register_key = ('line', id(line))
    if register_key not in register_numbers_by_key:
        register_numbers_by_key[register_key] = next_register_number
        next_register_number += 1
    return register_numbers_by_key[register_key], next_register_number


def repeat_to_at_least_length(s, wanted):
    if wanted >= 0:
        return s * (wanted // len(s))
    return ''


def accounting_period_querysets(start_date, end_date):
    """Pricings, invoices and movements that feed the accounting export."""
    invoice_type_invoice_token = ConfigProject.objects.get(token='invoice_type_invoice_token').value
    invoice_status_pending_token = ConfigProject.objects.get(token='invoice_status_pending_token').value
    commitment_status_token = ConfigProject.objects.get(token='invoice_status_commitment_token').value
    accounting_pricings = AccountingPricing.objects.filter(is_active=True).order_by(
        'accounting_concept__category',
        'accounting_concept__name',
        '-is_default',
        'id',
    )

    invoices = Invoice.objects.filter(
        issue_date__range=(start_date, end_date),
        type_final=invoice_type_invoice_token,
        status__isnull=False,
        is_active=True).exclude(
            status__token=invoice_status_pending_token
            ).distinct()
    endowment_invoices = Invoice.objects.filter(
        endowment_date__range=(start_date, end_date),
        status__isnull=False,
        is_active=True,
    ).distinct()
    irrecoverable_invoices = Invoice.objects.filter(
        irrecoverable_date__range=(start_date, end_date),
        status__isnull=False,
        is_active=True,
    ).distinct()
    # Invoices without status are history-only: neither they nor their payments feed the accounting.
    # Inactive payments are ignored too.
    movements = PaymentMovement.objects.filter(
        timestamp__date__range=(start_date, end_date),
        is_active=True,
        payment__is_active=True,
    ).exclude(
        Q(payment__invoice__isnull=False) & (
            Q(payment__invoice__status__isnull=True) | Q(payment__invoice__is_active=False)
        )
    ).exclude(
        previous_status__token=commitment_status_token
        ).exclude(
            payment_type__token='BALANCE'
            ).distinct()
    return (
        accounting_pricings,
        invoices,
        endowment_invoices,
        irrecoverable_invoices,
        movements,
    )


def generate_general_accounting(request):
    """
    Build the general accounting export.

    Returns (content_file, document_format) where document_format is 'xml' or 'csv'.
    Returns (None, None) when there is nothing to declare.
    """
    # Lazy imports avoid circular dependency with export helpers.
    from pricing.utils.accounting_csv_service import generate_accounting_csv
    from pricing.utils.accounting_xml_service import generate_accounting_xml

    request_start = request.data.get('start_date')
    request_end = request.data.get('end_date') or request_start
    start_date = datetime.strptime(str(request_start)[:10], "%Y-%m-%d").date()
    end_date = datetime.strptime(str(request_end)[:10], "%Y-%m-%d").date()
    if end_date < start_date:
        start_date, end_date = end_date, start_date
    # File header / register numbering use the period end (generation day).
    date = end_date

    request_exploitation = request.data.get('exploitation') if hasattr(request, 'data') else None
    try:
        request_exploitation_id = int(request_exploitation) if request_exploitation not in (None, '', []) else None
    except (TypeError, ValueError):
        request_exploitation_id = None
    accounting_config = _accounting_config_snapshot(request_exploitation_id)
    document_format = (accounting_config.get('document_format') or 'xml').lower()
    if document_format not in ('xml', 'csv'):
        document_format = 'xml'

    (
        accounting_pricings,
        invoices,
        endowment_invoices,
        irrecoverable_invoices,
        movements,
    ) = accounting_period_querysets(start_date, end_date)

    # print("total invoices: ", invoices.count())
    # print("total endowment invoices: ", endowment_invoices.count())
    # print("total irrecoverable invoices: ", irrecoverable_invoices.count())
    # print("total movements: ", movements.count())
    total_invoices = sum(invoice.total_final for invoice in invoices)
    # print("total invoices: ", total_invoices)
    
    
    
    if (
        invoices.count() == 0
        and endowment_invoices.count() == 0
        and irrecoverable_invoices.count() == 0
        and movements.count() == 0
    ):
        return None, None

    lines = get_accounting_lines(
        accounting_pricings,
        invoices,
        movements,
        endowment_invoices,
        irrecoverable_invoices,
    )

    if document_format == 'csv':
        content_file = generate_accounting_csv(lines, date, accounting_config)
    else:
        content_file = generate_accounting_xml(lines, date, accounting_config)

    # Només els documents diaris avisen els plugins; un informe manual no envia res.
    # Després de generar el fitxer: si l'exportació falla, no s'envia res.
    if request.data.get('source') == SOURCE_DAILY_DOCUMENT:
        emit_accounting_lines(
            lines,
            _line_debt_have,
            start_date=start_date,
            end_date=end_date,
            exploitation_id=request_exploitation_id,
            daily_document_token=request.data.get('daily_document_token'),
            daily_document_name=request.data.get('name'),
        )

    return content_file, document_format


def _merge_related_ids(incoming_ids, related_manager):
    merged_ids = list(incoming_ids or [])
    merged_ids.extend(related_manager.values_list('id', flat=True))
    return list(dict.fromkeys(merged_ids))




def bulk_save_accounting_pricing(data, user):
    try:
        items = data.get('items', []) if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise Exception("Invalid payload: expected {'items': [...]} or a list of items")

        main_company_token = ConfigProject.objects.get(token='main_company_token').value
        main_company = Company.objects.get(vat=main_company_token)

        with transaction.atomic():
            for item in items:
                if not isinstance(item, dict):
                    raise Exception(f"Invalid item: expected dict, got {type(item)}")

                id = item.get('id')
                token = item.get('token')
                name = item.get('name')
                is_default = item.get('is_default', False)
                covers_undeclared = bool(item.get('covers_undeclared', False))
                is_active = item.get('is_active', True)
                exploitation_id = item.get('exploitation')
                company_id = item.get('company', None)
                category = item.get('category')
                if category not in ('lineitem', 'payment'):
                    covers_undeclared = False
                accounting_concept_id = item.get('accounting_concept')
                cost_center_id = item.get('cost_center', None)
                group_values = item.get('group_values', True)
                separate_by_type = item.get('separate_by_type', True)
                separate_by_sign = bool(item.get('separate_by_sign', False))
                separate_by_origin = bool(item.get('separate_by_origin', False))
                if category != 'invoice' or not group_values:
                    separate_by_origin = False
                if category != 'payment' or not group_values:
                    separate_by_sign = False
                
                product_ids = item.get('products', [])
                price_rate_ids = item.get('price_rates', [])
                line_item_type_ids = item.get('line_item_types', [])
                price_interval_ids = item.get('price_intervals', [])
                price_variable_interval_ids = item.get('price_variables', [])
                
                payment_type_ids = item.get('payment_types', [])
                bank_ids = item.get('banks', [])
                outgoing_payments = item.get('outgoing_payments', True)
                incoming_payments = item.get('incoming_payments', True)
                national_iban = item.get('national_iban', True)
                foreign_iban = item.get('foreign_iban', True)
                payment_origin, separate_by_payment_origin = _bank_payment_origin_flags(
                    category,
                    group_values,
                    payment_type_ids,
                    item.get('payment_origin'),
                    item.get('separate_by_payment_origin', False),
                )
                
                undeclare_previous = item.get('undeclare_previous', False)
                restore_previous_on_payment = item.get('restore_previous_on_payment', True)
                undeclare_declare_as = _normalize_declare_as(
                    item.get('undeclare_declare_as'), fallback=_DECLARE_DEBT,
                )
                undeclare_sign = _normalize_sign(
                    item.get('undeclare_sign'), fallback=_SIGN_NEGATIVE,
                )
                counterpart_pricing_id = item.get('counterpart_accounting_pricing_id', None)
                if category != 'payment':
                    counterpart_pricing_id = None
                counterpart_pricing = None
                if counterpart_pricing_id:
                    counterpart_pricing = AccountingPricing.objects.filter(
                        id=counterpart_pricing_id,
                        is_active=True,
                    ).first()
                cost_center_on_counterpart = bool(
                    item.get('cost_center_on_counterpart', False)
                )
                if category != 'payment':
                    cost_center_on_counterpart = False
                declared_as_on_counterpart = bool(
                    item.get('declared_as_on_counterpart', False)
                )
                use_register_date = bool(item.get('use_register_date', False))
                invoice_category = item.get('invoice_category', None)
                token_return = _optional_text(item.get('token_return')) or None
                token_return_invoice = _optional_text(item.get('token_return_invoice')) or None
                token_return_payment = _optional_text(item.get('token_return_payment')) or None
                token_return_lineitem = _optional_text(item.get('token_return_lineitem')) or None
                declared_as = _optional_text(item.get('declared_as')) or None
                declared_as_return = _optional_text(item.get('declared_as_return')) or None
                concept_token_rules = _normalize_concept_token_rules(
                    item.get('concept_token_rules')
                )
                declare_as = _normalize_declare_as(item.get('declare_as'), fallback=_DECLARE_DEBT)
                declare_sign = _normalize_sign(item.get('declare_sign'), fallback=_SIGN_POSITIVE)
                return_declare_as = _normalize_declare_as(
                    item.get('return_declare_as'), fallback=_DECLARE_DEBT,
                )
                return_sign = _normalize_sign(item.get('return_sign'), fallback=_SIGN_NEGATIVE)
                return_declare_as_invoice = _optional_declare_as(item.get('return_declare_as_invoice'))
                return_sign_invoice = _optional_sign(item.get('return_sign_invoice'))
                return_declare_as_payment = _optional_declare_as(item.get('return_declare_as_payment'))
                return_sign_payment = _optional_sign(item.get('return_sign_payment'))
                return_declare_as_lineitem = _optional_declare_as(item.get('return_declare_as_lineitem'))
                return_sign_lineitem = _optional_sign(item.get('return_sign_lineitem'))
                origin_ids = item.get('origins', [])
                contract_type_ids = item.get('contract_types', [])

                found_banks = Bank.objects.filter(id__in=bank_ids).distinct()
                if not company_id:
                    company = main_company
                else:
                    company = Company.objects.get(id=company_id)

                if not exploitation_id:
                    exploitation = Exploitation.objects.all().first()
                else:
                    exploitation = Exploitation.objects.get(id=exploitation_id)

                if not accounting_concept_id:
                    raise Exception("Accounting concept is required")
                else:
                    accounting_concept = AccountingConcept.objects.get(id=accounting_concept_id)
                
                cost_center = None
                if cost_center_id:
                    cost_center = AccountingCostCenter.objects.get(id=cost_center_id)

                if not id:
                    existing_pricing_accounting = None
                    try:
                        existing_pricing_accounting = AccountingPricing.objects.get(
                            token=token,
                            accounting_concept=accounting_concept,
                            exploitation=exploitation,
                            company=company,
                            banks__in=found_banks,
                            is_active=True,
                            invoice_category=invoice_category,
                            outgoing_payments=outgoing_payments,
                            incoming_payments=incoming_payments,
                            national_iban=national_iban,
                            foreign_iban=foreign_iban,
                            payment_origin=payment_origin,
                            )
                        
                    except Exception as e:
                        pass
                    if existing_pricing_accounting:
                        accounting_pricing_saved = existing_pricing_accounting
                        if token_return:
                            accounting_pricing_saved.token_return = token_return
                        accounting_pricing_saved.token_return_invoice = token_return_invoice
                        accounting_pricing_saved.token_return_payment = token_return_payment
                        accounting_pricing_saved.token_return_lineitem = token_return_lineitem
                        if declared_as:
                            accounting_pricing_saved.declared_as = declared_as
                        accounting_pricing_saved.declared_as_return = declared_as_return
                        accounting_pricing_saved.concept_token_rules = concept_token_rules
                        accounting_pricing_saved.declare_as = declare_as
                        accounting_pricing_saved.declare_sign = declare_sign
                        accounting_pricing_saved.return_declare_as = return_declare_as
                        accounting_pricing_saved.return_sign = return_sign
                        accounting_pricing_saved.return_declare_as_invoice = return_declare_as_invoice
                        accounting_pricing_saved.return_sign_invoice = return_sign_invoice
                        accounting_pricing_saved.return_declare_as_payment = return_declare_as_payment
                        accounting_pricing_saved.return_sign_payment = return_sign_payment
                        accounting_pricing_saved.return_declare_as_lineitem = return_declare_as_lineitem
                        accounting_pricing_saved.return_sign_lineitem = return_sign_lineitem
                        accounting_pricing_saved.undeclare_previous = undeclare_previous
                        accounting_pricing_saved.restore_previous_on_payment = restore_previous_on_payment
                        accounting_pricing_saved.undeclare_declare_as = undeclare_declare_as
                        accounting_pricing_saved.undeclare_sign = undeclare_sign
                        accounting_pricing_saved.covers_undeclared = covers_undeclared
                        accounting_pricing_saved.counterpart_accounting_pricing = (
                            counterpart_pricing
                            if counterpart_pricing and counterpart_pricing.id != accounting_pricing_saved.id
                            else None
                        )
                        accounting_pricing_saved.cost_center_on_counterpart = cost_center_on_counterpart
                        accounting_pricing_saved.declared_as_on_counterpart = declared_as_on_counterpart
                        accounting_pricing_saved.use_register_date = use_register_date
                        accounting_pricing_saved.separate_by_origin = separate_by_origin
                        accounting_pricing_saved.accounting_cost_center = cost_center
                        product_ids = _merge_related_ids(product_ids, accounting_pricing_saved.products)
                        price_rate_ids = _merge_related_ids(price_rate_ids, accounting_pricing_saved.price_rates)
                        line_item_type_ids = _merge_related_ids(line_item_type_ids, accounting_pricing_saved.line_item_types)
                        price_interval_ids = _merge_related_ids(price_interval_ids, accounting_pricing_saved.price_intervals)
                        price_variable_interval_ids = _merge_related_ids(price_variable_interval_ids, accounting_pricing_saved.price_variables)
                        payment_type_ids = _merge_related_ids(payment_type_ids, accounting_pricing_saved.payment_types)
                        payment_origin, separate_by_payment_origin = _bank_payment_origin_flags(
                            category,
                            group_values,
                            payment_type_ids,
                            payment_origin,
                            separate_by_payment_origin,
                        )
                        accounting_pricing_saved.payment_origin = payment_origin
                        accounting_pricing_saved.separate_by_payment_origin = separate_by_payment_origin
                        accounting_pricing_saved.separate_by_sign = separate_by_sign
                        accounting_pricing_saved.separate_by_type = separate_by_type
                        bank_ids = _merge_related_ids(bank_ids, accounting_pricing_saved.banks)
                        origin_ids = _merge_related_ids(origin_ids, accounting_pricing_saved.origins)
                        contract_type_ids = _merge_related_ids(contract_type_ids, accounting_pricing_saved.contract_types)
                    else:
                        accounting_pricing_saved = AccountingPricing.objects.create(
                            token=token,
                            token_return=token_return,
                            token_return_invoice=token_return_invoice,
                            token_return_payment=token_return_payment,
                            token_return_lineitem=token_return_lineitem,
                            name=name,
                            declared_as=declared_as,
                            declared_as_return=declared_as_return,
                            concept_token_rules=concept_token_rules,
                            declare_as=declare_as,
                            declare_sign=declare_sign,
                            return_declare_as=return_declare_as,
                            return_sign=return_sign,
                            return_declare_as_invoice=return_declare_as_invoice,
                            return_sign_invoice=return_sign_invoice,
                            return_declare_as_payment=return_declare_as_payment,
                            return_sign_payment=return_sign_payment,
                            return_declare_as_lineitem=return_declare_as_lineitem,
                            return_sign_lineitem=return_sign_lineitem,
                            accounting_concept=accounting_concept,
                            accounting_cost_center=cost_center,
                            company=company,
                            exploitation=exploitation,
                            is_default=is_default,
                            covers_undeclared=covers_undeclared,
                            is_active=is_active,
                            created_by=user,
                            last_updated_by=user,
                            undeclare_previous=undeclare_previous,
                            restore_previous_on_payment=restore_previous_on_payment,
                            undeclare_declare_as=undeclare_declare_as,
                            undeclare_sign=undeclare_sign,
                            counterpart_accounting_pricing=counterpart_pricing,
                            cost_center_on_counterpart=cost_center_on_counterpart,
                            declared_as_on_counterpart=declared_as_on_counterpart,
                            use_register_date=use_register_date,
                            invoice_category=invoice_category,
                            outgoing_payments=outgoing_payments,
                            incoming_payments=incoming_payments,
                            national_iban=national_iban,
                            foreign_iban=foreign_iban,
                            grouped_lines=group_values,
                            separate_by_type=separate_by_type,
                            separate_by_sign=separate_by_sign,
                            separate_by_origin=separate_by_origin,
                            payment_origin=payment_origin,
                            separate_by_payment_origin=separate_by_payment_origin,
                        )
                else:
                    accounting_pricing_saved = AccountingPricing.objects.get(id=id)
                    accounting_pricing_saved.token = token
                    accounting_pricing_saved.token_return = token_return
                    accounting_pricing_saved.token_return_invoice = token_return_invoice
                    accounting_pricing_saved.token_return_payment = token_return_payment
                    accounting_pricing_saved.token_return_lineitem = token_return_lineitem
                    accounting_pricing_saved.name = name
                    accounting_pricing_saved.declared_as = declared_as
                    accounting_pricing_saved.declared_as_return = declared_as_return
                    accounting_pricing_saved.concept_token_rules = concept_token_rules
                    accounting_pricing_saved.declare_as = declare_as
                    accounting_pricing_saved.declare_sign = declare_sign
                    accounting_pricing_saved.return_declare_as = return_declare_as
                    accounting_pricing_saved.return_sign = return_sign
                    accounting_pricing_saved.return_declare_as_invoice = return_declare_as_invoice
                    accounting_pricing_saved.return_sign_invoice = return_sign_invoice
                    accounting_pricing_saved.return_declare_as_payment = return_declare_as_payment
                    accounting_pricing_saved.return_sign_payment = return_sign_payment
                    accounting_pricing_saved.return_declare_as_lineitem = return_declare_as_lineitem
                    accounting_pricing_saved.return_sign_lineitem = return_sign_lineitem
                    accounting_pricing_saved.accounting_concept = accounting_concept
                    accounting_pricing_saved.company = company
                    accounting_pricing_saved.exploitation = exploitation
                    accounting_pricing_saved.is_default = is_default
                    accounting_pricing_saved.covers_undeclared = covers_undeclared
                    accounting_pricing_saved.is_active = is_active
                    accounting_pricing_saved.last_updated_by = user
                    accounting_pricing_saved.accounting_cost_center = cost_center
                    accounting_pricing_saved.undeclare_previous = undeclare_previous
                    accounting_pricing_saved.restore_previous_on_payment = restore_previous_on_payment
                    accounting_pricing_saved.undeclare_declare_as = undeclare_declare_as
                    accounting_pricing_saved.undeclare_sign = undeclare_sign
                    accounting_pricing_saved.counterpart_accounting_pricing = (
                        counterpart_pricing
                        if counterpart_pricing and counterpart_pricing.id != accounting_pricing_saved.id
                        else None
                    )
                    accounting_pricing_saved.cost_center_on_counterpart = cost_center_on_counterpart
                    accounting_pricing_saved.declared_as_on_counterpart = declared_as_on_counterpart
                    accounting_pricing_saved.use_register_date = use_register_date
                    accounting_pricing_saved.invoice_category = invoice_category
                    accounting_pricing_saved.outgoing_payments = outgoing_payments
                    accounting_pricing_saved.incoming_payments = incoming_payments
                    accounting_pricing_saved.national_iban = national_iban
                    accounting_pricing_saved.foreign_iban = foreign_iban
                    accounting_pricing_saved.grouped_lines = group_values
                    accounting_pricing_saved.separate_by_type = separate_by_type
                    accounting_pricing_saved.separate_by_sign = separate_by_sign
                    accounting_pricing_saved.separate_by_origin = separate_by_origin
                    accounting_pricing_saved.payment_origin = payment_origin
                    accounting_pricing_saved.separate_by_payment_origin = separate_by_payment_origin
                    
                if category == 'payment':
                    accounting_pricing_saved.payment_types.set(PaymentType.objects.filter(id__in=payment_type_ids).distinct())
                    accounting_pricing_saved.banks.set(Bank.objects.filter(id__in=bank_ids).distinct())
                elif category == 'lineitem':
                    accounting_pricing_saved.products.set(Product.objects.filter(id__in=product_ids).distinct())
                    accounting_pricing_saved.price_rates.set(PriceRate.objects.filter(id__in=price_rate_ids).distinct())
                    accounting_pricing_saved.line_item_types.set(LineItemType.objects.filter(id__in=line_item_type_ids).distinct())
                    accounting_pricing_saved.price_intervals.set(PriceInterval.objects.filter(id__in=price_interval_ids).distinct())
                    accounting_pricing_saved.price_variables.set(PriceVariableInterval.objects.filter(id__in=price_variable_interval_ids).distinct())
                elif category == 'invoice':
                    accounting_pricing_saved.origins.set(ProductOrigin.objects.filter(id__in=origin_ids).distinct())
                    accounting_pricing_saved.contract_types.set(ContractUseType.objects.filter(id__in=contract_type_ids).distinct())
                accounting_pricing_saved.save()
    except Exception as e:
        raise Exception(f"Couldn't bulk save accounting pricing: {e}") from e