// Reactive state of the accounting pricing form (every `ref`, plus the few computeds derived straight from it).
import { computed, ref } from 'vue';
import { useToast } from 'vue-toastification';

export function useAccountingPricingState(props, emit) {
    const { t } = useI18n();
    const toast = useToast();

    const objectPermissions = ref(null);

    const loading = ref(false);
    const loadingData = ref(false);
    const loadingConcepts = ref(false);
    const loadingRelations = ref(false);
    const saving = ref(false);
    const attemptedSave = ref(false);
    /** 'relations' = category & selections; 'values' = token/name assignment */
    const formStep = ref('relations');

    const categories = ref([
        { token: 'invoice', name: t('invoice') },
        { token: 'lineitem', name: t('pricing_block.line_items') },
        { token: 'payment', name: t('payments') },
    ]);
    const selectAddTaxes = ref(false);
    const selectAddSubtotal = ref(false);
    const selectedCategory = ref(null);

    const accountingTypes = ref([]);
    const accountingConcepts = ref([]);
    const exploitations = ref([]);
    const paymentTypes = ref([]);
    const products = ref([]);
    const priceRates = ref([]);
    const lineItemTypes = ref([]);
    const priceIntervals = ref([]);
    const priceVariables = ref([]);
    const selectedForeignIban = ref(false);
    const selectedNationalIban = ref(false);
    const selectedOutgoingPayments = ref(false);
    const selectedIncomingPayments = ref(false);

    const selectedInvoiceCategory = ref('normal');
    const selectedPaymentCategory = ref('normal');
    const origins = ref([]);
    const selectedOrigins = ref([]);
    const loadingOrigins = ref(false);

    const contractTypes = ref([]);
    const selectedContractTypes = ref([]);
    const loadingContractTypes = ref(false);
    /** When endowment/irrecuperable: subtract previously declared normal invoices into this pricing. */
    const undeclarePrevious = ref(false);
    /** How that previous-account reversal is declared (exception to the previous pricing return settings). */
    const undeclareDeclareAs = ref('debt');
    const undeclareSign = ref('negative');
    /**
     * On collection without a matching payment pricing: also restore the previous
     * clients account and put the payment counterpart there. Off = only reverse
     * this pricing (+ additionals) and the bank payment line.
     */
    const restorePreviousOnPayment = ref(true);
    /** Payment category: optional have counterpart pricing (instead of matched invoice account). */
    const selectedCounterpartPricing = ref(null);
    const counterpartPricingOptions = ref([]);
    const loadingCounterpartPricings = ref(false);
    /** Payment: also put this pricing's cost center on the have/counterpart line. */
    const costCenterOnCounterpart = ref(false);

    /** Form-level defaults applied to every saved object (overridable per assignment row). */
    const token = ref('');
    const tokenReturn = ref('');
    const tokenReturnInvoice = ref('');
    const tokenReturnPayment = ref('');
    const tokenReturnLineitem = ref('');
    const name = ref('');
    const declaredAsReturn = ref('');
    const declaredAs = ref('');
    /** When True, counterpart and related (additional) lines reuse this declare-as title. */
    const declaredAsOnCounterpart = ref(false);
    const useRegisterDate = ref(false);
    /** Normal amounts: debt/have column + normal/negative sign. */
    const declareAs = ref('debt');
    const declareSign = ref('positive');
    /** Returns/undeclares: debt/have column + normal/negative sign (defaults + optional category overrides). */
    const returnDeclareAs = ref('debt');
    const returnSign = ref('negative');
    const returnDeclareAsInvoice = ref(null);
    const returnSignInvoice = ref(null);
    const returnDeclareAsPayment = ref(null);
    const returnSignPayment = ref(null);
    const returnDeclareAsLineitem = ref(null);
    const returnSignLineitem = ref(null);

    const conceptTokenRules = ref([]);

    /** Default for group_values; when true, matching rows merge into one record on save. */
    const groupValues = ref(true);
    /** Payment only. Backend splits generated lines by each available payment type. */
    const separateByType = ref(false);
    /** Payment only. Grouped lines keep positive cobraments and negative returns separate. */
    const separateBySign = ref(false);
    /** Invoice only. Shared pricing, one generated line per invoice origin. */
    const separateByOrigin = ref(false);
    /** BANK_PAYMENT only. null handles every origin; a token handles just that one. */
    const selectedPaymentOrigin = ref(null);
    /** Payment only. Grouped BANK_PAYMENT lines are summed per movement origin. */
    const separateByPaymentOrigin = ref(false);
    const is_default = ref(false);
    /** Lineitem/payment: catch amounts not claimed by a more specific pricing. */
    const coversUndeclared = ref(false);
    const is_active = ref(true);
    const selectedExploitation = ref(null);
    const selectedCompany = ref(null);
    const companies = ref([]);
    const banks = ref([]);
    const selectedBanks = ref([]);
    const loadingBanks = ref(false);
    const selectedAccountingConcept = ref(null);
    /** Optional singular cost center — all accounting categories. */
    const selectedCostCenter = ref(null);
    const costCenters = ref([]);
    const loadingCostCenters = ref(false);

    const selectedPaymentTypes = ref([]);
    const selectedProducts = ref([]);
    const selectedPriceRates = ref([]);
    const selectedLineItemTypes = ref([]);
    const selectedPriceIntervals = ref([]);
    const selectedPriceVariables = ref([]);

    /** Map keyed by `${kind}:${id}` → { useDefault, token, tokenReturn, name, declaredAs, costCenter, groupValues } */
    const valueAssignments = ref({});
    /** Map keyed by `${kind}:${id}` → { id, token, tokenReturn, name, declaredAs } for rows already saved. */
    const existingAssignments = ref({});
    const loadingExisting = ref(false);
    /** When invoice / no per-row assignments: an existing record covers the selection. */
    const existingSelection = ref(null);

    /** Extra declaration lines attached to this accounting pricing (edit mode). */
    const additionalLines = ref([]);
    const loadingAdditionalLines = ref(false);
    const savingAdditionalLine = ref(false);
    const showAdditionalLinePanel = ref(false);
    const additionalLineAttemptedSave = ref(false);
    const additionalLineConcepts = ref([]);
    const loadingAdditionalLineConcepts = ref(false);
    const additionalLineForm = ref({
        id: null,
        token: '',
        tokenReturn: '',
        name: '',
        declaredAs: '',
        declaredAsReturn: '',
        accountingConcept: null,
        accountingCostCenter: null,
        isNegative: false,
        declareAs: 'debt',
        declareSign: 'positive',
        returnDeclareAs: 'debt',
        returnSign: 'negative',
        returnDeclareAsPayment: 'debt',
        returnSignPayment: 'negative',
    });

    const showExploitation = computed(() => exploitations.value.length > 1);
    const isEditing = computed(() => !!props.id);
    /** Snapshot: loaded record went deeper than products, so those children stay editable. */
    const loadedHasProductChildren = ref(false);
    const canEditProductChildren = computed(
        () => !isEditing.value || loadedHasProductChildren.value,
    );

    const showsCostCenter = computed(
        () =>
            selectedCategory.value === 'invoice' ||
            selectedCategory.value === 'lineitem' ||
            selectedCategory.value === 'payment',
    );

    return {
        t,
        toast,
        props,
        emit,
        objectPermissions,
        loading,
        loadingData,
        loadingConcepts,
        loadingRelations,
        saving,
        attemptedSave,
        formStep,
        categories,
        selectAddTaxes,
        selectAddSubtotal,
        selectedCategory,
        accountingTypes,
        accountingConcepts,
        exploitations,
        paymentTypes,
        products,
        priceRates,
        lineItemTypes,
        priceIntervals,
        priceVariables,
        selectedForeignIban,
        selectedNationalIban,
        selectedOutgoingPayments,
        selectedIncomingPayments,
        selectedInvoiceCategory,
        selectedPaymentCategory,
        origins,
        selectedOrigins,
        loadingOrigins,
        contractTypes,
        selectedContractTypes,
        loadingContractTypes,
        undeclarePrevious,
        undeclareDeclareAs,
        undeclareSign,
        restorePreviousOnPayment,
        selectedCounterpartPricing,
        counterpartPricingOptions,
        loadingCounterpartPricings,
        costCenterOnCounterpart,
        token,
        tokenReturn,
        tokenReturnInvoice,
        tokenReturnPayment,
        tokenReturnLineitem,
        name,
        declaredAsReturn,
        declaredAs,
        declaredAsOnCounterpart,
        useRegisterDate,
        declareAs,
        declareSign,
        returnDeclareAs,
        returnSign,
        returnDeclareAsInvoice,
        returnSignInvoice,
        returnDeclareAsPayment,
        returnSignPayment,
        returnDeclareAsLineitem,
        returnSignLineitem,
        conceptTokenRules,
        groupValues,
        separateByType,
        separateBySign,
        separateByOrigin,
        selectedPaymentOrigin,
        separateByPaymentOrigin,
        is_default,
        coversUndeclared,
        is_active,
        selectedExploitation,
        selectedCompany,
        companies,
        banks,
        selectedBanks,
        loadingBanks,
        selectedAccountingConcept,
        selectedCostCenter,
        costCenters,
        loadingCostCenters,
        selectedPaymentTypes,
        selectedProducts,
        selectedPriceRates,
        selectedLineItemTypes,
        selectedPriceIntervals,
        selectedPriceVariables,
        valueAssignments,
        existingAssignments,
        loadingExisting,
        existingSelection,
        additionalLines,
        loadingAdditionalLines,
        savingAdditionalLine,
        showAdditionalLinePanel,
        additionalLineAttemptedSave,
        additionalLineConcepts,
        loadingAdditionalLineConcepts,
        additionalLineForm,
        showExploitation,
        isEditing,
        loadedHasProductChildren,
        canEditProductChildren,
        showsCostCenter,
    };
}
