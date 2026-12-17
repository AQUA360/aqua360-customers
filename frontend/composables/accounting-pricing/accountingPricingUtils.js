// Pure helpers and constants for the accounting pricing form (no reactive state, no i18n).

/** Invoice category: exclusive choice (not a customizable config list). */
export const INVOICE_CATEGORIES = [
    { token: 'normal', nameKey: 'pricing_block.accounting_pricing_invoice_category_normal' },
    { token: 'endowment', nameKey: 'pricing_block.accounting_pricing_invoice_category_endowment' },
    { token: 'irrecuperable', nameKey: 'pricing_block.accounting_pricing_invoice_category_irrecuperable' },
];

/** IBAN nationality and movement direction only apply to these payment methods. */
export const IBAN_PAYMENT_TYPE_TOKENS = ['DIRECT_DEBIT', 'BANK_TRANSFER'];

/** Payment origin only applies to this payment method. */
export const BANK_PAYMENT_TOKEN = 'BANK_PAYMENT';

export const PAYMENT_ORIGIN_OPTIONS = [
    { token: 'box_office', nameKey: 'billing_block.box_office' },
    { token: 'post_office', nameKey: 'billing_block.post_office' },
];

export const CONCEPT_RULE_FIELD_OPTIONS = [
    { token: 'customer_token_final', nameKey: 'pricing_block.accounting_pricing_concept_rule_field_customer' },
    { token: 'payer_token_final', nameKey: 'pricing_block.accounting_pricing_concept_rule_field_payer' },
    { token: 'payment_type_token_final', nameKey: 'pricing_block.accounting_pricing_concept_rule_field_payment_type' },
    { token: 'origin_id', nameKey: 'pricing_block.accounting_pricing_concept_rule_field_origin' },
    { token: 'use_type_id', nameKey: 'pricing_block.accounting_pricing_concept_rule_field_use_type' },
    { token: 'invoice_category', nameKey: 'pricing_block.accounting_pricing_concept_rule_field_invoice_category' },
];

export const CONCEPT_RULE_OP_OPTIONS = [
    { token: 'eq', nameKey: 'pricing_block.accounting_pricing_concept_rule_op_eq' },
    { token: 'ne', nameKey: 'pricing_block.accounting_pricing_concept_rule_op_ne' },
    { token: 'startswith', nameKey: 'pricing_block.accounting_pricing_concept_rule_op_startswith' },
    { token: 'contains', nameKey: 'pricing_block.accounting_pricing_concept_rule_op_contains' },
];

export const CONCEPT_RULE_ID_FIELDS = new Set(['origin_id', 'use_type_id', 'invoice_category']);

export const emptyConceptTokenRule = (position = 0) => ({
    field: 'customer_token_final',
    op: 'eq',
    value: '',
    concept_token: '',
    apply_to_return: false,
    position,
});

export const normalizeConceptTokenRules = (raw) => {
    if (!Array.isArray(raw)) return [];
    return raw
        .filter((item) => item && typeof item === 'object')
        .map((item, index) => ({
            field: item.field || 'customer_token_final',
            op: item.op || 'eq',
            value: item.value == null ? '' : String(item.value),
            concept_token: item.concept_token || '',
            apply_to_return: !!item.apply_to_return,
            position: Number.isFinite(Number(item.position)) ? Number(item.position) : index,
        }))
        .sort((a, b) => a.position - b.position)
        .map((item, index) => ({ ...item, position: index }));
};

export const normalizeDeclareAs = (value, fallback = 'debt') =>
    value === 'have' || value === 'debt' ? value : fallback;

/** Additional-line selectors also allow "none" (skip emission). */
export const normalizeAdditionalDeclareAs = (value, fallback = 'debt') =>
    value === 'have' || value === 'debt' || value === 'none' ? value : fallback;

export const normalizeSign = (value, fallback = 'positive') =>
    value === 'negative' || value === 'positive' ? value : fallback;

export const optionalDeclareAs = (value) =>
    value === 'have' || value === 'debt' ? value : null;

export const optionalSign = (value) =>
    value === 'negative' || value === 'positive' ? value : null;

export const assignmentKey = (kind, id) => `${kind}:${String(id)}`;

/** Deepest relation field → assignment kind (used to map find-existing results). */
export const EXISTING_RELATION_PRIORITY = [
    ['price_variables', 'price_variable'],
    ['price_intervals', 'price_interval'],
    ['line_item_types', 'line_item_type'],
    ['price_rates', 'price_rate'],
    ['products', 'product'],
    ['payment_types', 'payment_type'],
    ['origins', 'origin'],
    ['contract_types', 'contract_type'],
];

export const relationIdsOf = (items) =>
    (items || [])
        .map((item) => (item && typeof item === 'object' ? item.id ?? item.code : item))
        .filter((id) => id !== undefined && id !== null && id !== '');

/** Map find-existing records → `{ [assignmentKey]: { id, token, tokenReturn, name, declaredAs } }`. */
export const mapExistingRecordsToKeys = (records) => {
    const map = {};
    (records || []).forEach((record) => {
        const meta = {
            id: record.id,
            token: record.token || '',
            tokenReturn: record.token_return || '',
            name: record.name || '',
            declaredAs: record.declared_as || '',
        };

        // Preferred flat shape: { kind, value_id }
        const flatId = record.value_id ?? record.relation_id ?? null;
        if (record.kind && flatId != null) {
            map[assignmentKey(record.kind, flatId)] = meta;
            return;
        }

        for (const [field, kind] of EXISTING_RELATION_PRIORITY) {
            const ids = relationIdsOf(record[field]);
            if (!ids.length) continue;
            ids.forEach((id) => {
                map[assignmentKey(kind, id)] = meta;
            });
            return;
        }
    });
    return map;
};

export const mapAdditionalLineConceptOption = (concept) => {
    if (!concept) return null;
    return {
        ...concept,
        code: concept.id,
        label: `${concept.token || '—'} · ${concept.name}`,
    };
};

export const itemLabel = (item) =>
    item?.label || item?.name || String(item?.code ?? item?.id ?? '');

export const unselectedByCode = (all, selected) => {
    const selectedIds = new Set((selected || []).map((item) => item.code ?? item.id));
    return (all || []).filter((item) => !selectedIds.has(item.code ?? item.id));
};

/**
 * Levels that receive token+name rows.
 * Products only appear when no deeper cascade is selected.
 * Price rates / line items / intervals / variables each get their own rows when selected.
 */
export const summarizeAssignmentRows = (rows) => {
    let keepingDefault = 0;
    let hasCustom = 0;
    let isEmpty = 0;
    let alreadyExists = 0;

    (rows || []).forEach((row) => {
        if (row.alreadyExists) {
            alreadyExists += 1;
            return;
        }
        if (row.useDefault) {
            keepingDefault += 1;
            return;
        }
        const filled =
            !!(row.customToken || '').trim() && !!(row.customName || '').trim();
        if (filled) hasCustom += 1;
        else isEmpty += 1;
    });

    return {
        keepingDefault,
        hasCustom,
        isEmpty,
        alreadyExists,
        total: (rows || []).length,
    };
};

export const counterpartPricingOptionLabel = (item) => {
    if (!item) return '';
    const concept = item.accounting_concept?.token || item.accounting_concept?.name || '';
    const token = item.token || '';
    const name = item.declared_as || item.name || '';
    return [concept, token, name].filter(Boolean).join(' · ') || String(item.id);
};

export const toCounterpartPricingOption = (item) => ({
    ...item,
    code: item.id,
    label: counterpartPricingOptionLabel(item),
});

export const toSelectOption = (item, labelFn) => ({
    ...item,
    code: item.id,
    label: labelFn ? labelFn(item) : item.name || item.token || String(item.id),
});

export const optionId = (item) => String(item?.code ?? item?.id);

export const mapLineItemTypeOption = (item) => {
    const rateName = item?.billing_range?.price_rate?.name;
    return {
        ...toSelectOption(item, (i) =>
            rateName ? `${rateName} · ${i.name}` : i.name || i.token || String(i.id),
        ),
        price_interval: item.price_interval || null,
        price_variable: item.price_variable || null,
        price_rate_id: item?.billing_range?.price_rate?.id || item.price_rate_id || null,
        billing_range_id: item?.billing_range?.id || item.billing_range_id || null,
    };
};

export const mapStretchOption = (item) => ({
    ...toSelectOption(item, (i) => i.token || i.name || String(i.id)),
    line_item_type_id: item?.line_item_type?.id || item?.line_item_type_id || null,
});

/** Keep saved relations visible even when the parent cascade level was not persisted. */
export const hydrateRelationSelection = (options, savedItems, mapFn) => {
    const merged = [...(options || [])];
    const ids = new Set(merged.map(optionId));
    (savedItems || []).forEach((item) => {
        if (item?.id == null || ids.has(String(item.id))) return;
        ids.add(String(item.id));
        merged.push(mapFn(item));
    });
    const selectedIds = new Set((savedItems || []).map((item) => String(item.id)));
    return {
        options: merged,
        selected: merged.filter((item) => selectedIds.has(optionId(item))),
    };
};

export const companyIdOf = (source) => {
    if (source == null) return null;
    if (typeof source === 'object') return source.id ?? source.code ?? null;
    return source;
};

export const mapCostCenterOption = (item) =>
    toSelectOption(item, (i) => `${i.token || '—'} · ${i.name || ''}`.trim());

export const costCenterIdOf = (option) => {
    if (option == null) return null;
    if (typeof option === 'object') return option.code ?? option.id ?? null;
    return option;
};

export const bankOptionLabel = (item) => {
    const token = item?.token || '';
    const name = item?.name || '';
    if (name && token) return `${name} - ${token}`;
    return name || token || String(item?.id ?? '');
};

export const bankListFromResponse = (response) => {
    if (Array.isArray(response)) return response;
    if (Array.isArray(response?.results)) return response.results;
    return [];
};

export const mapRelatedOptions = (items) =>
    (items || []).map((item) => toSelectOption(item));

export const idsOf = (items) => (items || []).map((item) => item.code ?? item.id);

export const emptyRelationPayload = () => ({
    payment_types: [],
    products: [],
    price_rates: [],
    line_item_types: [],
    price_intervals: [],
    price_variables: [],
    banks: [],
    origins: [],
    contract_types: [],
});

export const optionalText = (value) => {
    const text = (value || '').trim();
    return text || null;
};

export const RELATION_FIELDS = [
    'payment_types',
    'products',
    'price_rates',
    'line_item_types',
    'price_intervals',
    'price_variables',
    'banks',
    'origins',
    'contract_types',
];

export const mergeIds = (a, b) => [...new Set([...(a || []), ...(b || [])])];

/**
 * Tailwind classes that tighten the global `.input` and vue-select look inside the form and its modal.
 * Kept here (a scanned folder) so Tailwind generates them; applied on the form root and on the modal.
 */
export const AP_FIELD_THEME = [
    '[&_.input]:px-[0.65rem] [&_.input]:py-[0.35rem] [&_.input]:text-[0.8125rem] [&_.input]:leading-[1.35rem]',
    '[&_.v-select>.vs__dropdown-toggle]:min-h-8 [&_.v-select>.vs__dropdown-toggle]:pb-0',
    '[&_.vs__selected]:mt-px [&_.vs__selected]:text-[0.8125rem]',
    '[&_.vs__search]:mt-px [&_.vs__search]:text-[0.8125rem]',
].join(' ');

/**
 * vue-select `calculatePosition` for `append-to-body` dropdowns: the form is shown inside an overlay
 * (z-10000), so the body-level menu needs a higher z-index than the default.
 */
export const placeDropdown = (dropdownList, _component, { width, top, left }) => {
    dropdownList.style.top = top;
    dropdownList.style.left = left;
    dropdownList.style.width = width;
    dropdownList.style.zIndex = '10050';
};
