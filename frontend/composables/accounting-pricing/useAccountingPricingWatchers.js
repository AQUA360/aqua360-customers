// Reactions of the form to its own selections. Kept out of the root component so it only wires things up.
import { computed, watch } from 'vue';
import { useDebounceFn } from '@vueuse/core';

const LOOKUP_DEBOUNCE_MS = 250;

// Option objects (`{ code | id }`) or plain ids → something cheap and stable to compare.
const keyOf = (item) => item?.code ?? item?.id ?? item;
const signatureOf = (values) =>
    JSON.stringify(
        values.map((value) => (Array.isArray(value) ? value.map(keyOf) : keyOf(value))),
    );

export function useAccountingPricingWatchers(ctx) {
    const {
        applyCompanyFromExploitation,
        costCenterOnCounterpart,
        ensureAssignments,
        formStep,
        getAccountingConcepts,
        getProducts,
        getPriceRatesForProducts,
        isEditing,
        loadExistingAssignments,
        loadingData,
        selectAddSubtotal,
        selectAddTaxes,
        selectedBanks,
        selectedCategory,
        selectedCompany,
        selectedContractTypes,
        selectedCostCenter,
        selectedExploitation,
        selectedForeignIban,
        selectedIncomingPayments,
        selectedInvoiceCategory,
        selectedLineItemTypes,
        selectedNationalIban,
        selectedOrigins,
        selectedOutgoingPayments,
        selectedPaymentCategory,
        selectedPaymentTypes,
        selectedPriceIntervals,
        selectedPriceRates,
        selectedPriceVariables,
        selectedProducts,
        undeclarePrevious,
    } = ctx;

    // The rows to assign depend on the relation selections. Watching a signature (instead of deep-watching
    // eight arrays of option objects) only fires when the selected ids really change.
    const rowsSignature = computed(() =>
        signatureOf([
            selectedPaymentTypes.value,
            selectedProducts.value,
            selectedPriceRates.value,
            selectedLineItemTypes.value,
            selectedPriceIntervals.value,
            selectedPriceVariables.value,
            selectedOrigins.value,
            selectedContractTypes.value,
        ]),
    );
    watch(rowsSignature, () => ensureAssignments());

    // What already exists in the backend depends on the scope. Debounced so quick successive changes
    // trigger one lookup (and `loadExistingAssignments` ignores any response that is no longer the latest).
    const scopeSignature = computed(() =>
        signatureOf([
            selectedCompany.value,
            selectedExploitation.value,
            selectedBanks.value,
            selectedForeignIban.value,
            selectedNationalIban.value,
            selectedOutgoingPayments.value,
            selectedIncomingPayments.value,
            selectedInvoiceCategory.value,
            selectedPaymentCategory.value,
            selectedOrigins.value,
            selectedContractTypes.value,
            undeclarePrevious.value,
        ]),
    );
    const reloadExisting = useDebounceFn(async () => {
        if (formStep.value !== 'values' || loadingData.value) return;
        await loadExistingAssignments();
    }, LOOKUP_DEBOUNCE_MS);
    watch(scopeSignature, reloadExisting);

    watch(selectedCostCenter, (value) => {
        if (!value) costCenterOnCounterpart.value = false;
    });

    watch([selectAddTaxes, selectAddSubtotal], async () => {
        if (!selectedCategory.value || isEditing.value) return;
        await getAccountingConcepts();
    });

    watch(selectedExploitation, async () => {
        if (formStep.value === 'values') {
            applyCompanyFromExploitation({ overwrite: true });
            return;
        }
        applyCompanyFromExploitation();
        if (isEditing.value || loadingData.value) return;
        if (selectedCategory.value) {
            await getAccountingConcepts();
        }
        if (selectedCategory.value === 'lineitem') {
            await getProducts();
            selectedProducts.value = [];
            await getPriceRatesForProducts();
        }
    });
}

