// Relation pickers: product -> price rate -> line item -> interval/variable cascade, payment types, banks, origins, usage types.
import { computed } from 'vue';
import {
    BANK_PAYMENT_TOKEN,
    mapLineItemTypeOption,
    mapStretchOption,
    toSelectOption,
    unselectedByCode,
} from './accountingPricingUtils';

export function useRelationSelection(ctx) {
    const {
        banks,
        canEditProductChildren,
        contractTypes,
        ensureAssignments,
        isEditing,
        lineItemTypes,
        loadingRelations,
        origins,
        paymentTypes,
        priceIntervals,
        priceRates,
        priceVariables,
        products,
        selectedAccountingConcept,
        selectedBanks,
        selectedCategory,
        selectedContractTypes,
        selectedExploitation,
        selectedLineItemTypes,
        selectedOrigins,
        selectedPaymentOrigin,
        selectedPaymentTypes,
        selectedPriceIntervals,
        selectedPriceRates,
        selectedPriceVariables,
        selectedProducts,
        separateByPaymentOrigin,
    } = ctx;
    const { $LineItemTypeApiService, $PriceIntervalStretchApiService, $PriceRateApiService, $PriceVariableIntervalStretchApiService } = useNuxtApp();

    const unselectedPriceRates = computed(() =>
        unselectedByCode(priceRates.value, selectedPriceRates.value),
    );

    const unselectedLineItemTypes = computed(() =>
        unselectedByCode(lineItemTypes.value, selectedLineItemTypes.value),
    );

    const lineitemCascadeLevel = computed(() => {
        if (selectedCategory.value !== 'lineitem') return null;
        if (selectedPriceVariables.value.length || selectedPriceIntervals.value.length) {
            return 'leaf';
        }
        if (selectedLineItemTypes.value.length) return 'line_item_type';
        if (selectedPriceRates.value.length) return 'price_rate';
        if (selectedProducts.value.length) return 'product';
        return null;
    });

    const showLineitemCascadeHint = computed(
        () => selectedCategory.value === 'lineitem' && !!selectedAccountingConcept.value,
    );

    const showStoppedAtLevelHint = computed(() => {
        if (!showLineitemCascadeHint.value || !canEditProductChildren.value) return false;
        const level = lineitemCascadeLevel.value;
        if (level === 'product') return true;
        if (level === 'price_rate' && !selectedLineItemTypes.value.length) return true;
        if (
            level === 'line_item_type' &&
            !selectedPriceIntervals.value.length &&
            !selectedPriceVariables.value.length &&
            (priceIntervals.value.length > 0 || priceVariables.value.length > 0)
        ) {
            return true;
        }
        return false;
    });

    const showPartialPriceRatesHint = computed(
        () =>
            selectedCategory.value === 'lineitem' &&
            selectedProducts.value.length > 0 &&
            priceRates.value.length > 0 &&
            selectedPriceRates.value.length > 0 &&
            unselectedPriceRates.value.length > 0,
    );

    const showPartialLineItemsHint = computed(
        () =>
            selectedCategory.value === 'lineitem' &&
            lineItemTypes.value.length > 0 &&
            selectedLineItemTypes.value.length > 0 &&
            unselectedLineItemTypes.value.length > 0,
    );

    /** Saved line items can exist without price rates (scoped save omits parent levels). */
    const showLineItemTypesSection = computed(
        () => selectedPriceRates.value.length > 0 || selectedLineItemTypes.value.length > 0,
    );

    const showPriceIntervalsSection = computed(
        () =>
            selectedPriceIntervals.value.length > 0 ||
            (selectedLineItemTypes.value.length > 0 && priceIntervals.value.length > 0),
    );

    const showPriceVariablesSection = computed(
        () =>
            selectedPriceVariables.value.length > 0 ||
            (selectedLineItemTypes.value.length > 0 && priceVariables.value.length > 0),
    );

    const getPriceRatesForProducts = async () => {
        priceRates.value = [];
        selectedPriceRates.value = [];
        selectedLineItemTypes.value = [];
        selectedPriceIntervals.value = [];
        selectedPriceVariables.value = [];
        lineItemTypes.value = [];
        priceIntervals.value = [];
        priceVariables.value = [];

        if (!selectedProducts.value.length) return;

        loadingRelations.value = true;
        try {
            const productIds = selectedProducts.value.map((p) => p.code).join(',');
            const result = await $PriceRateApiService.getAll(
                '',
                [],
                1,
                null,
                false,
                productIds,
                null,
                false,
                selectedExploitation.value?.code ?? null,
            );
            priceRates.value = (result.results || []).map((item) => ({
                ...toSelectOption(item, (i) => `${i.product?.name || ''} · ${i.name}`),
                br_id: item?.billing_range_active?.id || null,
                product_id: item?.product?.id || null,
            }));
        } catch (error) {
            console.error(error);
        } finally {
            loadingRelations.value = false;
        }
    };

    const getLineItemTypesForRates = async (sourceRates = null) => {
        lineItemTypes.value = [];
        selectedLineItemTypes.value = [];
        selectedPriceIntervals.value = [];
        selectedPriceVariables.value = [];
        priceIntervals.value = [];
        priceVariables.value = [];

        const rates = sourceRates || selectedPriceRates.value;
        if (!rates.length) return;

        loadingRelations.value = true;
        try {
            const brIds = rates
                .map((rate) => rate.br_id)
                .filter(Boolean)
                .join(',');
            if (!brIds) return;

            const result = await $LineItemTypeApiService.getAll(
                '',
                [],
                1,
                null,
                false,
                brIds,
            );
            lineItemTypes.value = (result.results || []).map(mapLineItemTypeOption);
        } catch (error) {
            console.error(error);
        } finally {
            loadingRelations.value = false;
        }
    };

    const getIntervalsAndVariables = async () => {
        priceIntervals.value = [];
        priceVariables.value = [];
        selectedPriceIntervals.value = [];
        selectedPriceVariables.value = [];

        if (!selectedLineItemTypes.value.length) return;

        loadingRelations.value = true;
        try {
            const lineItemTypeIds = selectedLineItemTypes.value
                .map((item) => item.code)
                .join(',');

            const [intervalsResponse, variablesResponse] = await Promise.all([
                $PriceIntervalStretchApiService.getAll('', [], 1, null, false, null, lineItemTypeIds),
                $PriceVariableIntervalStretchApiService.getAll('', [], 1, null, false, null, lineItemTypeIds),
            ]);

            priceIntervals.value = (intervalsResponse.results || []).map(mapStretchOption);
            priceVariables.value = (variablesResponse.results || []).map(mapStretchOption);
        } catch (error) {
            console.error(error);
        } finally {
            loadingRelations.value = false;
        }
    };

    const onProductsChange = async (value) => {
        if (isEditing.value) return;
        selectedProducts.value = value || [];
        await getPriceRatesForProducts();
        ensureAssignments();
    };

    const onPriceRatesChange = async (value) => {
        if (!canEditProductChildren.value) return;
        selectedPriceRates.value = value || [];
        await getLineItemTypesForRates();
        ensureAssignments();
    };

    const onLineItemTypesChange = async (value) => {
        if (!canEditProductChildren.value) return;
        selectedLineItemTypes.value = value || [];
        await getIntervalsAndVariables();
        ensureAssignments();
    };

    const onPaymentTypesChange = (value) => {
        selectedPaymentTypes.value = value || [];
        const onlyBank =
            selectedPaymentTypes.value.length > 0 &&
            selectedPaymentTypes.value.every((item) => item?.token === BANK_PAYMENT_TOKEN);
        if (!onlyBank) selectedPaymentOrigin.value = null;
        if (!selectedPaymentTypes.value.some((item) => item?.token === BANK_PAYMENT_TOKEN)) {
            separateByPaymentOrigin.value = false;
        }
        ensureAssignments();
    };

    const onBanksChange = (value) => {
        selectedBanks.value = value || [];
    };

    const selectAllBanks = () => {
        onBanksChange([...banks.value]);
    };

    const onPriceIntervalsChange = (value) => {
        if (!canEditProductChildren.value) return;
        selectedPriceIntervals.value = value || [];
        ensureAssignments();
    };

    const onPriceVariablesChange = (value) => {
        if (!canEditProductChildren.value) return;
        selectedPriceVariables.value = value || [];
        ensureAssignments();
    };

    const onOriginsChange = (value) => {
        selectedOrigins.value = value || [];
        ensureAssignments();
    };

    const selectAllOrigins = () => {
        onOriginsChange([...origins.value]);
    };

    const onContractTypesChange = (value) => {
        selectedContractTypes.value = value || [];
        ensureAssignments();
    };

    const selectAllContractTypes = () => {
        onContractTypesChange([...contractTypes.value]);
    };

    const selectAllPaymentTypes = () => {
        onPaymentTypesChange([...paymentTypes.value]);
    };

    const selectAllProducts = async () => {
        await onProductsChange([...products.value]);
    };

    const selectAllPriceRates = async () => {
        await onPriceRatesChange([...priceRates.value]);
    };

    const selectAllLineItemTypes = async () => {
        await onLineItemTypesChange([...lineItemTypes.value]);
    };

    const selectAllPriceIntervals = () => {
        onPriceIntervalsChange([...priceIntervals.value]);
    };

    const selectAllPriceVariables = () => {
        onPriceVariablesChange([...priceVariables.value]);
    };

    return {
        unselectedPriceRates,
        unselectedLineItemTypes,
        lineitemCascadeLevel,
        showLineitemCascadeHint,
        showStoppedAtLevelHint,
        showPartialPriceRatesHint,
        showPartialLineItemsHint,
        showLineItemTypesSection,
        showPriceIntervalsSection,
        showPriceVariablesSection,
        getPriceRatesForProducts,
        getLineItemTypesForRates,
        getIntervalsAndVariables,
        onProductsChange,
        onPriceRatesChange,
        onLineItemTypesChange,
        onPaymentTypesChange,
        onBanksChange,
        selectAllBanks,
        onPriceIntervalsChange,
        onPriceVariablesChange,
        onOriginsChange,
        selectAllOrigins,
        onContractTypesChange,
        selectAllContractTypes,
        selectAllPaymentTypes,
        selectAllProducts,
        selectAllPriceRates,
        selectAllLineItemTypes,
        selectAllPriceIntervals,
        selectAllPriceVariables,
    };
}
