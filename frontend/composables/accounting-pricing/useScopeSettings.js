// Invoice / payment scope: categories, IBAN & movement scope, bank payment origin, undeclare previous, counterpart.
import { computed } from 'vue';
import {
    BANK_PAYMENT_TOKEN,
    IBAN_PAYMENT_TYPE_TOKENS,
    INVOICE_CATEGORIES,
    PAYMENT_ORIGIN_OPTIONS,
    idsOf,
    normalizeDeclareAs,
    normalizeSign,
} from './accountingPricingUtils';

export function useScopeSettings(ctx) {
    const {
        costCenterOnCounterpart,
        coversUndeclared,
        groupValues,
        hydrateCounterpartPricing,
        isEditing,
        paymentTypes,
        restorePreviousOnPayment,
        selectedCategory,
        selectedContractTypes,
        selectedCounterpartPricing,
        selectedForeignIban,
        selectedIncomingPayments,
        selectedInvoiceCategory,
        selectedNationalIban,
        selectedOrigins,
        selectedOutgoingPayments,
        selectedPaymentCategory,
        selectedPaymentOrigin,
        selectedPaymentTypes,
        separateByOrigin,
        separateByPaymentOrigin,
        separateBySign,
        separateByType,
        t,
        undeclareDeclareAs,
        undeclarePrevious,
        undeclareSign,
        valueAssignments,
    } = ctx;

    // Defined by a later composable (resolved lazily through the shared context).
    const clearExistingLookup = (...args) => ctx.clearExistingLookup(...args);

    /** Relations required before showing default token/name. */
    const paymentTypeTokenById = computed(() => {
        const map = new Map();
        paymentTypes.value.forEach((item) => {
            const id = item?.code ?? item?.id;
            if (id == null || !item?.token) return;
            map.set(String(id), item.token);
        });
        return map;
    });

    const selectionIncludesIbanPayment = (paymentTypeIds) =>
        (paymentTypeIds || []).some((id) =>
            IBAN_PAYMENT_TYPE_TOKENS.includes(paymentTypeTokenById.value.get(String(id))),
        );

    const showsIbanPaymentScope = computed(
        () =>
            selectedCategory.value === 'payment' &&
            selectedPaymentTypes.value.some((item) =>
                IBAN_PAYMENT_TYPE_TOKENS.includes(item?.token),
            ),
    );

    /**
     * A checked IBAN type and a checked direction together claim that combination.
     * Anything not under a checked option goes to the default pricing
     * (all four flags false, or the first one found).
     * Omitted (non direct-debit / bank-transfer) is sent as false.
     */
    const ibanPaymentScopePayload = (paymentTypeIds = null) => {
        const ids = paymentTypeIds ?? idsOf(selectedPaymentTypes.value);
        const active =
            selectedCategory.value === 'payment' && selectionIncludesIbanPayment(ids);
        return {
            foreign_iban: active && selectedForeignIban.value,
            national_iban: active && selectedNationalIban.value,
            outgoing_payments: active && selectedOutgoingPayments.value,
            incoming_payments: active && selectedIncomingPayments.value,
        };
    };

    const selectionIncludesBankPayment = (paymentTypeIds) =>
        (paymentTypeIds || []).some(
            (id) => paymentTypeTokenById.value.get(String(id)) === BANK_PAYMENT_TOKEN,
        );

    const selectionIsOnlyBankPayment = (paymentTypeIds) => {
        const ids = paymentTypeIds || [];
        return (
            ids.length > 0 &&
            ids.every((id) => paymentTypeTokenById.value.get(String(id)) === BANK_PAYMENT_TOKEN)
        );
    };

    const showsBankPaymentOrigin = computed(
        () =>
            selectedCategory.value === 'payment' &&
            selectedPaymentTypes.value.some((item) => item?.token === BANK_PAYMENT_TOKEN),
    );

    const bankPaymentOriginExclusive = computed(
        () =>
            selectedPaymentTypes.value.length > 0 &&
            selectedPaymentTypes.value.every((item) => item?.token === BANK_PAYMENT_TOKEN),
    );

    const paymentOriginOptions = computed(() =>
        PAYMENT_ORIGIN_OPTIONS.map((item) => ({
            token: item.token,
            name: t(item.nameKey),
        })),
    );

    const paymentOriginHint = computed(() => {
        if (!bankPaymentOriginExclusive.value) {
            return t('pricing_block.accounting_pricing_payment_origin_mixed_hint');
        }
        if (
            selectedPaymentOrigin.value === 'box_office' ||
            selectedPaymentOrigin.value === 'post_office'
        ) {
            return t('pricing_block.accounting_pricing_payment_origin_only_hint');
        }
        return t('pricing_block.accounting_pricing_payment_origin_all_hint');
    });

    /**
     * A single origin is sent only when BANK_PAYMENT is the sole payment type.
     * Grouped lines can still split bank payments by origin when other types are selected.
     */
    const bankPaymentOriginPayload = (paymentTypeIds = null, grouped = null) => {
        const ids = paymentTypeIds ?? idsOf(selectedPaymentTypes.value);
        const linesGrouped = grouped === null || grouped === undefined ? groupValues.value : !!grouped;
        const active = selectedCategory.value === 'payment';
        const onlyBank = active && selectionIsOnlyBankPayment(ids);
        const includesBank = active && selectionIncludesBankPayment(ids);
        return {
            payment_origin: onlyBank ? selectedPaymentOrigin.value || null : null,
            separate_by_payment_origin:
                includesBank && linesGrouped ? !!separateByPaymentOrigin.value : false,
        };
    };

    const selectPaymentOrigin = (origin) => {
        if (origin && !bankPaymentOriginExclusive.value) return;
        selectedPaymentOrigin.value = origin || null;
    };

    const resetIbanPaymentScope = () => {
        selectedForeignIban.value = false;
        selectedNationalIban.value = false;
        selectedOutgoingPayments.value = false;
        selectedIncomingPayments.value = false;
    };

    const applyIbanPaymentScope = (response) => {
        selectedForeignIban.value = response?.foreign_iban === true;
        selectedNationalIban.value = response?.national_iban === true;
        selectedOutgoingPayments.value = response?.outgoing_payments === true;
        selectedIncomingPayments.value = response?.incoming_payments === true;
    };

    const showsInvoiceOrigins = computed(
        () =>
            selectedCategory.value === 'invoice' &&
            selectedInvoiceCategory.value === 'normal',
    );

    const showsInvoiceContractTypes = computed(
        () =>
            selectedCategory.value === 'invoice' &&
            selectedInvoiceCategory.value === 'normal',
    );

    const showsUndeclarePrevious = computed(
        () =>
            selectedCategory.value === 'invoice' &&
            (selectedInvoiceCategory.value === 'endowment' ||
                selectedInvoiceCategory.value === 'irrecuperable'),
    );

    const invoiceCategoryOptions = computed(() =>
        INVOICE_CATEGORIES.map((item) => ({
            token: item.token,
            name: t(item.nameKey),
        })),
    );

    const invoiceCategoryHint = computed(() => {
        if (selectedInvoiceCategory.value === 'normal') {
            return t('pricing_block.accounting_pricing_invoice_category_normal_hint');
        }
        if (selectedInvoiceCategory.value === 'endowment') {
            return t('pricing_block.accounting_pricing_invoice_category_endowment_hint');
        }
        return t('pricing_block.accounting_pricing_invoice_category_irrecuperable_hint');
    });

    const undeclarePreviousHint = computed(() => {
        if (selectedInvoiceCategory.value === 'irrecuperable') {
            return t('pricing_block.accounting_pricing_undeclare_previous_irrecuperable_hint');
        }
        return t('pricing_block.accounting_pricing_undeclare_previous_endowment_hint');
    });

    const resetInvoiceScope = () => {
        selectedInvoiceCategory.value = 'normal';
        selectedOrigins.value = [];
        selectedContractTypes.value = [];
        undeclarePrevious.value = false;
        undeclareDeclareAs.value = 'debt';
        undeclareSign.value = 'negative';
        restorePreviousOnPayment.value = true;
        separateByOrigin.value = false;
    };

    const resetPaymentScope = () => {
        selectedPaymentCategory.value = 'normal';
        separateByType.value = false;
        separateBySign.value = false;
        selectedPaymentOrigin.value = null;
        separateByPaymentOrigin.value = false;
        selectedCounterpartPricing.value = null;
        costCenterOnCounterpart.value = false;
    };

    const selectInvoiceCategory = (token) => {
        if (isEditing.value) return;
        if (selectedInvoiceCategory.value === token) return;
        selectedInvoiceCategory.value = token;
        if (token === 'normal') {
            undeclarePrevious.value = false;
            undeclareDeclareAs.value = 'debt';
            undeclareSign.value = 'negative';
            restorePreviousOnPayment.value = true;
        } else {
            selectedOrigins.value = [];
            selectedContractTypes.value = [];
            valueAssignments.value = {};
            clearExistingLookup();
        }
    };

    /**
     * Invoice scope flags sent with every invoice accounting pricing.
     * Origins and contract types only apply to normal; undeclare_previous only to endowment/irrecuperable.
     */
    const invoiceScopePayload = () => {
        if (selectedCategory.value !== 'invoice') {
            return {
                invoice_category: null,
                undeclare_previous: false,
                undeclare_declare_as: 'debt',
                undeclare_sign: 'negative',
                restore_previous_on_payment: true,
            };
        }
        const category = selectedInvoiceCategory.value || 'normal';
        const isProvision =
            category === 'endowment' || category === 'irrecuperable';
        const undeclare = isProvision && undeclarePrevious.value;
        return {
            invoice_category: category,
            undeclare_previous: undeclare,
            undeclare_declare_as: undeclare
                ? normalizeDeclareAs(undeclareDeclareAs.value)
                : 'debt',
            undeclare_sign: undeclare
                ? normalizeSign(undeclareSign.value, 'negative')
                : 'negative',
            restore_previous_on_payment: isProvision
                ? restorePreviousOnPayment.value !== false
                : true,
        };
    };

    const applyInvoiceScope = (response) => {
        const category = response?.invoice_category || 'normal';
        selectedInvoiceCategory.value = INVOICE_CATEGORIES.some((c) => c.token === category)
            ? category
            : 'normal';
        undeclarePrevious.value =
            (selectedInvoiceCategory.value === 'endowment' ||
                selectedInvoiceCategory.value === 'irrecuperable') &&
            response?.undeclare_previous === true;
        undeclareDeclareAs.value = normalizeDeclareAs(response?.undeclare_declare_as);
        undeclareSign.value = normalizeSign(response?.undeclare_sign, 'negative');
        restorePreviousOnPayment.value = response?.restore_previous_on_payment !== false;
        separateByOrigin.value = response?.separate_by_origin === true;
    };

    const paymentCategoryOptions = computed(() =>
        INVOICE_CATEGORIES.map((item) => ({
            token: item.token,
            name: t(item.nameKey),
        })),
    );

    const paymentCategoryHint = computed(() => {
        if (selectedPaymentCategory.value === 'normal') {
            return t('pricing_block.accounting_pricing_payment_category_normal_hint');
        }
        if (selectedPaymentCategory.value === 'endowment') {
            return t('pricing_block.accounting_pricing_payment_category_endowment_hint');
        }
        return t('pricing_block.accounting_pricing_payment_category_irrecuperable_hint');
    });

    const selectPaymentCategory = (token) => {
        if (isEditing.value) return;
        if (selectedPaymentCategory.value === token) return;
        selectedPaymentCategory.value = token;
    };

    /**
     * Payment category is an exclusive choice, same tokens as invoice.
     * Only spreads invoice_category for payment; otherwise leave invoice scope alone
     * (do not null it out after invoiceScopePayload).
     */
    const paymentScopePayload = () => {
        if (selectedCategory.value !== 'payment') {
            return {};
        }
        return {
            invoice_category: selectedPaymentCategory.value || 'normal',
        };
    };

    const applyPaymentScope = (response) => {
        const category = response?.invoice_category || 'normal';
        selectedPaymentCategory.value = INVOICE_CATEGORIES.some((c) => c.token === category)
            ? category
            : 'normal';
        separateByType.value = response?.separate_by_type === true;
        separateBySign.value = response?.separate_by_sign === true;
        separateByPaymentOrigin.value = response?.separate_by_payment_origin === true;
        selectedPaymentOrigin.value =
            response?.payment_origin === 'box_office' || response?.payment_origin === 'post_office'
                ? response.payment_origin
                : null;
        if (!bankPaymentOriginExclusive.value) {
            selectedPaymentOrigin.value = null;
        }
        hydrateCounterpartPricing(
            response?.counterpart_accounting_pricing
            ?? response?.counterpart_accounting_pricing_id
            ?? null,
        );
        costCenterOnCounterpart.value = response?.cost_center_on_counterpart === true;
    };

    const ibanScopeHint = computed(() => {
        const foreign = selectedForeignIban.value;
        const national = selectedNationalIban.value;
        if (!foreign && !national) {
            return t('pricing_block.accounting_pricing_iban_default_hint');
        }
        if (foreign && national) {
            return t('pricing_block.accounting_pricing_iban_both_hint');
        }
        if (foreign) return t('pricing_block.accounting_pricing_iban_foreign_hint');
        return t('pricing_block.accounting_pricing_iban_national_hint');
    });

    const movementScopeHint = computed(() => {
        const outgoing = selectedOutgoingPayments.value;
        const incoming = selectedIncomingPayments.value;
        if (!outgoing && !incoming) {
            return t('pricing_block.accounting_pricing_movement_default_hint');
        }
        if (outgoing && incoming) {
            return t('pricing_block.accounting_pricing_movement_both_hint');
        }
        if (incoming) return t('pricing_block.accounting_pricing_movement_incoming_hint');
        return t('pricing_block.accounting_pricing_movement_outgoing_hint');
    });

    /** covers_undeclared lineitem/payment = REST catch-all; relations are optional. */
    const showsCoversUndeclared = computed(
        () =>
            selectedCategory.value === 'lineitem' || selectedCategory.value === 'payment',
    );

    const isRestCatchAll = computed(
        () => coversUndeclared.value && showsCoversUndeclared.value,
    );

    return {
        paymentTypeTokenById,
        selectionIncludesIbanPayment,
        showsIbanPaymentScope,
        ibanPaymentScopePayload,
        selectionIncludesBankPayment,
        selectionIsOnlyBankPayment,
        showsBankPaymentOrigin,
        bankPaymentOriginExclusive,
        paymentOriginOptions,
        paymentOriginHint,
        bankPaymentOriginPayload,
        selectPaymentOrigin,
        resetIbanPaymentScope,
        applyIbanPaymentScope,
        showsInvoiceOrigins,
        showsInvoiceContractTypes,
        showsUndeclarePrevious,
        invoiceCategoryOptions,
        invoiceCategoryHint,
        undeclarePreviousHint,
        resetInvoiceScope,
        resetPaymentScope,
        selectInvoiceCategory,
        invoiceScopePayload,
        applyInvoiceScope,
        paymentCategoryOptions,
        paymentCategoryHint,
        selectPaymentCategory,
        paymentScopePayload,
        applyPaymentScope,
        ibanScopeHint,
        movementScopeHint,
        showsCoversUndeclared,
        isRestCatchAll,
    };
}
