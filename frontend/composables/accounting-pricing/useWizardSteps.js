// Two-step wizard navigation (relations -> values) and category selection.
import { computed } from 'vue';

export function useWizardSteps(ctx) {
    const {
        applyCompanyFromExploitation,
        attemptedSave,
        clearExistingLookup,
        coversUndeclared,
        ensureAssignments,
        formStep,
        getAccountingConcepts,
        groupValues,
        isEditing,
        isRestCatchAll,
        lineItemTypes,
        loadExistingAssignments,
        priceIntervals,
        priceRates,
        priceVariables,
        resetIbanPaymentScope,
        resetInvoiceScope,
        resetPaymentScope,
        selectAddSubtotal,
        selectAddTaxes,
        selectedAccountingConcept,
        selectedBanks,
        selectedCategory,
        selectedCostCenter,
        selectedInvoiceCategory,
        selectedLineItemTypes,
        selectedPaymentCategory,
        selectedPaymentTypes,
        selectedPriceIntervals,
        selectedPriceRates,
        selectedPriceVariables,
        selectedProducts,
        t,
        toast,
        valueAssignments,
    } = ctx;

    const relationsReady = computed(() => {
        if (!selectedCategory.value || !selectedAccountingConcept.value) return false;
        if (selectedCategory.value === 'invoice') return !!selectedInvoiceCategory.value;
        if (selectedCategory.value === 'payment') {
            if (!selectedPaymentCategory.value) return false;
            return isRestCatchAll.value || selectedPaymentTypes.value.length > 0;
        }
        if (selectedCategory.value === 'lineitem') {
            return isRestCatchAll.value || selectedProducts.value.length > 0;
        }
        return false;
    });

    const canGoToValuesStep = computed(() => relationsReady.value);

    const goToValuesStep = async () => {
        attemptedSave.value = true;
        if (!canGoToValuesStep.value) {
            toast.error(t('common.required_fields'));
            return;
        }
        ensureAssignments();
        applyCompanyFromExploitation();
        attemptedSave.value = false;
        formStep.value = 'values';
        await loadExistingAssignments();
    };

    const goToRelationsStep = () => {
        formStep.value = 'relations';
        attemptedSave.value = false;
        clearExistingLookup();
    };

    const clearCategoryRelations = () => {
        selectedAccountingConcept.value = null;
        selectedPaymentTypes.value = [];
        selectedBanks.value = [];
        selectedProducts.value = [];
        selectedPriceRates.value = [];
        selectedLineItemTypes.value = [];
        selectedPriceIntervals.value = [];
        selectedPriceVariables.value = [];
        selectedCostCenter.value = null;
        priceRates.value = [];
        lineItemTypes.value = [];
        priceIntervals.value = [];
        priceVariables.value = [];
        valueAssignments.value = {};
        groupValues.value = true;
        coversUndeclared.value = false;
        resetIbanPaymentScope();
        resetInvoiceScope();
        resetPaymentScope();
        clearExistingLookup();
    };

    const selectCategory = async (categoryToken) => {
        if (isEditing.value) return;
        if (selectedCategory.value === categoryToken) return;
        selectedCategory.value = categoryToken;
        selectAddTaxes.value = false;
        selectAddSubtotal.value = false;
        formStep.value = 'relations';
        clearCategoryRelations();
        await getAccountingConcepts();
    };

    return {
        relationsReady,
        canGoToValuesStep,
        goToValuesStep,
        goToRelationsStep,
        clearCategoryRelations,
        selectCategory,
    };
}
