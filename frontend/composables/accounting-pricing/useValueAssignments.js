// Per-value token/name assignment rows, the "already exists" lookup and the row setters.
import { computed } from 'vue';
import {
    assignmentKey,
    itemLabel,
    mapExistingRecordsToKeys,
    summarizeAssignmentRows,
} from './accountingPricingUtils';

export function useValueAssignments(ctx) {
    const {
        bankPaymentOriginPayload,
        existingAssignments,
        existingSelection,
        groupValues,
        ibanPaymentScopePayload,
        invoiceScopePayload,
        isEditing,
        loadingExisting,
        paymentScopePayload,
        props,
        selectedAccountingConcept,
        selectedCategory,
        selectedCompany,
        selectedContractTypes,
        selectedExploitation,
        selectedInvoiceCategory,
        selectedLineItemTypes,
        selectedOrigins,
        selectedPaymentTypes,
        selectedPriceIntervals,
        selectedPriceRates,
        selectedPriceVariables,
        selectedProducts,
        t,
        toast,
        valueAssignments,
    } = ctx;
    const { $AccountingPricingApiService } = useNuxtApp();

    // Defined by a later composable (resolved lazily through the shared context).
    const buildRelationPayload = (...args) => ctx.buildRelationPayload(...args);

    const kindLabel = (kind) => {
        const map = {
            payment_type: t('payment_types'),
            product: t('product'),
            price_rate: t('price_rate'),
            line_item_type: t('line_item'),
            price_interval: t('pricing_block.price_interval'),
            price_variable: t('pricing_block.variable_price'),
            origin: t('common.origins'),
            contract_type: t('common.usage_type'),
        };
        return map[kind] || kind;
    };

    const valueAssignmentGroups = computed(() => {
        const groups = [];

        const toRows = (kind, items, rowHintFn = null) =>
            (items || []).map((item) => {
                const key = assignmentKey(kind, item.code ?? item.id);
                const assignment = valueAssignments.value[key] || {
                    useDefault: true,
                    token: '',
                    tokenReturn: '',
                    name: '',
                    declaredAs: '',
                    costCenter: null,
                    groupValues: true,
                };
                return {
                    key,
                    kind,
                    kindLabel: kindLabel(kind),
                    item,
                    label: itemLabel(item),
                    hint: rowHintFn ? rowHintFn(item) : null,
                    useDefault: assignment.useDefault,
                    customToken: assignment.token,
                    customTokenReturn: assignment.tokenReturn,
                    customName: assignment.name,
                    customDeclaredAs: assignment.declaredAs,
                    customCostCenter: assignment.costCenter || null,
                    customGroupValues:
                        assignment.groupValues === undefined
                            ? true
                            : !!assignment.groupValues,
                    alreadyExists: !!existingAssignments.value[key],
                    existing: existingAssignments.value[key] || null,
                };
            });

        const pushGroup = (kind, title, rows) => {
            if (!rows.length) return;
            groups.push({
                kind,
                title,
                rows,
                summary: summarizeAssignmentRows(rows),
            });
        };

        if (selectedCategory.value === 'payment' && selectedPaymentTypes.value.length) {
            pushGroup(
                'payment_type',
                t('payment_types'),
                toRows('payment_type', selectedPaymentTypes.value),
            );
            return groups;
        }

        if (
            selectedCategory.value === 'invoice' &&
            selectedInvoiceCategory.value === 'normal' &&
            selectedOrigins.value.length
        ) {
            pushGroup(
                'origin',
                t('common.origins'),
                toRows('origin', selectedOrigins.value),
            );
            return groups;
        }

        if (
            selectedCategory.value === 'invoice' &&
            selectedInvoiceCategory.value === 'normal' &&
            selectedContractTypes.value.length
        ) {
            pushGroup(
                'contract_type',
                t('common.usage_type'),
                toRows('contract_type', selectedContractTypes.value),
            );
            return groups;
        }

        if (selectedCategory.value !== 'lineitem') return groups;

        const hasDeeperThanProduct =
            selectedPriceRates.value.length > 0 ||
            selectedLineItemTypes.value.length > 0 ||
            selectedPriceIntervals.value.length > 0 ||
            selectedPriceVariables.value.length > 0;

        if (selectedProducts.value.length && !hasDeeperThanProduct) {
            pushGroup(
                'product',
                t('common.products'),
                toRows('product', selectedProducts.value),
            );
            return groups;
        }

        if (selectedPriceRates.value.length) {
            pushGroup(
                'price_rate',
                t('common.price_rates'),
                toRows('price_rate', selectedPriceRates.value, (rate) => {
                    const childCount = selectedLineItemTypes.value.filter(
                        (lit) => String(lit.price_rate_id) === String(rate.code ?? rate.id),
                    ).length;
                    if (childCount > 0) {
                        return t('pricing_block.accounting_pricing_parent_with_overrides_hint');
                    }
                    return t('pricing_block.accounting_pricing_parent_covers_children_hint');
                }),
            );
        }

        if (selectedLineItemTypes.value.length) {
            const hasDeeper =
                selectedPriceIntervals.value.length > 0 ||
                selectedPriceVariables.value.length > 0;
            pushGroup(
                'line_item_type',
                t('pricing_block.line_items'),
                toRows('line_item_type', selectedLineItemTypes.value, () =>
                    hasDeeper
                        ? t('pricing_block.accounting_pricing_parent_with_overrides_hint')
                        : null,
                ),
            );
        }

        if (selectedPriceIntervals.value.length) {
            pushGroup(
                'price_interval',
                t('pricing_block.price_interval'),
                toRows('price_interval', selectedPriceIntervals.value),
            );
        }

        if (selectedPriceVariables.value.length) {
            pushGroup(
                'price_variable',
                t('pricing_block.variable_price'),
                toRows('price_variable', selectedPriceVariables.value),
            );
        }

        return groups;
    });

    const assignmentRows = computed(() =>
        valueAssignmentGroups.value.flatMap((group) => group.rows),
    );

    const hasAssignmentRows = computed(() => assignmentRows.value.length > 0);

    const hasSavableAssignments = computed(() => {
        if (isEditing.value) return true;
        if (hasAssignmentRows.value) {
            return assignmentRows.value.some((row) => !row.alreadyExists);
        }
        return !existingSelection.value;
    });

    const clearExistingLookup = () => {
        existingAssignments.value = {};
        existingSelection.value = null;
    };

    const exploitationIdForSave = () => {
        if (selectedExploitation.value?.code != null) return selectedExploitation.value.code;
        try {
            return localStorage.getItem('exploitation') || null;
        } catch (error) {
            return null;
        }
    };

    const buildFindExistingPayload = () => ({
        exploitation: exploitationIdForSave(),
        company: selectedCompany.value?.code ?? null,
        accounting_concept: selectedAccountingConcept.value?.code ?? null,
        category: selectedCategory.value,
        ...buildRelationPayload(),
        ...ibanPaymentScopePayload(),
        ...bankPaymentOriginPayload(),
        ...invoiceScopePayload(),
        ...paymentScopePayload(),
    });

    // Only the latest lookup may write its result: a slower, older response must not overwrite a newer one.
    let existingLookupId = 0;

    const loadExistingAssignments = async () => {
        const lookupId = ++existingLookupId;
        const isStale = () => lookupId !== existingLookupId;
        loadingExisting.value = true;
        clearExistingLookup();
        try {
            const response = await $AccountingPricingApiService.findExisting(
                buildFindExistingPayload(),
            );
            if (isStale()) return;

            // Ignore the record currently being edited so its token/name stay writable.
            const results = (response.results || []).filter(
                (record) => !props.id || String(record.id) !== String(props.id),
            );

            const byKey = mapExistingRecordsToKeys(results);
            existingAssignments.value = byKey;

            if (!isEditing.value && !Object.keys(byKey).length && results.length) {
                const first = results[0];
                existingSelection.value = {
                    id: first.id,
                    token: first.token || '',
                    tokenReturn: first.token_return || '',
                    name: first.name || '',
                    declaredAs: first.declared_as || '',
                };
            }
        } catch (error) {
            if (isStale()) return;
            console.error(error);
            clearExistingLookup();
            toast.error(t('common.error'));
        } finally {
            if (!isStale()) loadingExisting.value = false;
        }
    };

    const ensureAssignments = () => {
        const next = { ...valueAssignments.value };
        const validKeys = new Set();
        assignmentRows.value.forEach((row) => {
            validKeys.add(row.key);
            if (!next[row.key]) {
                next[row.key] = {
                    useDefault: true,
                    token: '',
                    tokenReturn: '',
                    name: '',
                    declaredAs: '',
                    costCenter: null,
                    groupValues: true,
                };
            }
        });
        Object.keys(next).forEach((key) => {
            if (!validKeys.has(key)) delete next[key];
        });
        valueAssignments.value = next;
    };

    const setAssignmentUseDefault = (key, useDefault) => {
        valueAssignments.value = {
            ...valueAssignments.value,
            [key]: {
                ...(valueAssignments.value[key] || {
                    token: '',
                    tokenReturn: '',
                    name: '',
                    declaredAs: '',
                    costCenter: null,
                    groupValues: true,
                }),
                useDefault,
                token: useDefault ? '' : valueAssignments.value[key]?.token || '',
                tokenReturn: useDefault ? '' : valueAssignments.value[key]?.tokenReturn || '',
                name: useDefault ? '' : valueAssignments.value[key]?.name || '',
                declaredAs: useDefault ? '' : valueAssignments.value[key]?.declaredAs || '',
                costCenter: useDefault ? null : valueAssignments.value[key]?.costCenter || null,
                groupValues: useDefault
                    ? true
                    : (valueAssignments.value[key]?.groupValues ?? groupValues.value),
            },
        };
    };

    const setAssignmentToken = (key, value) => {
        valueAssignments.value = {
            ...valueAssignments.value,
            [key]: {
                ...(valueAssignments.value[key] || {
                    useDefault: false,
                    tokenReturn: '',
                    name: '',
                    declaredAs: '',
                    costCenter: null,
                    groupValues: true,
                }),
                useDefault: false,
                token: value,
            },
        };
    };

    const setAssignmentTokenReturn = (key, value) => {
        valueAssignments.value = {
            ...valueAssignments.value,
            [key]: {
                ...(valueAssignments.value[key] || {
                    useDefault: false,
                    token: '',
                    name: '',
                    declaredAs: '',
                    costCenter: null,
                    groupValues: true,
                }),
                useDefault: false,
                tokenReturn: value,
            },
        };
    };

    const setAssignmentName = (key, value) => {
        valueAssignments.value = {
            ...valueAssignments.value,
            [key]: {
                ...(valueAssignments.value[key] || {
                    useDefault: false,
                    token: '',
                    tokenReturn: '',
                    declaredAs: '',
                    costCenter: null,
                    groupValues: true,
                }),
                useDefault: false,
                name: value,
            },
        };
    };

    const setAssignmentDeclaredAs = (key, value) => {
        valueAssignments.value = {
            ...valueAssignments.value,
            [key]: {
                ...(valueAssignments.value[key] || {
                    useDefault: false,
                    token: '',
                    tokenReturn: '',
                    name: '',
                    costCenter: null,
                    groupValues: true,
                }),
                useDefault: false,
                declaredAs: value,
            },
        };
    };

    const setAssignmentCostCenter = (key, value) => {
        valueAssignments.value = {
            ...valueAssignments.value,
            [key]: {
                ...(valueAssignments.value[key] || {
                    useDefault: false,
                    token: '',
                    tokenReturn: '',
                    name: '',
                    declaredAs: '',
                    groupValues: true,
                }),
                useDefault: false,
                costCenter: value || null,
            },
        };
    };

    const setAssignmentGroupValues = (key, value) => {
        valueAssignments.value = {
            ...valueAssignments.value,
            [key]: {
                ...(valueAssignments.value[key] || {
                    useDefault: false,
                    token: '',
                    tokenReturn: '',
                    name: '',
                    declaredAs: '',
                    costCenter: null,
                }),
                useDefault: false,
                groupValues: !!value,
            },
        };
    };

    return {
        kindLabel,
        valueAssignmentGroups,
        assignmentRows,
        hasAssignmentRows,
        hasSavableAssignments,
        clearExistingLookup,
        exploitationIdForSave,
        buildFindExistingPayload,
        loadExistingAssignments,
        ensureAssignments,
        setAssignmentUseDefault,
        setAssignmentToken,
        setAssignmentTokenReturn,
        setAssignmentName,
        setAssignmentDeclaredAs,
        setAssignmentCostCenter,
        setAssignmentGroupValues,
    };
}
