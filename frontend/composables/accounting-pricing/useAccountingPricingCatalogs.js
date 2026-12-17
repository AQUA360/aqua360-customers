// Loaders for the option lists (exploitations, companies, concepts, banks, cost centers, products, ...).
import { computed } from 'vue';
import {
    bankListFromResponse,
    bankOptionLabel,
    companyIdOf,
    mapCostCenterOption,
    toCounterpartPricingOption,
    toSelectOption,
} from './accountingPricingUtils';

export function useAccountingPricingCatalogs(ctx) {
    const {
        accountingConcepts,
        accountingTypes,
        banks,
        companies,
        contractTypes,
        costCenterOnCounterpart,
        costCenters,
        counterpartPricingOptions,
        exploitations,
        isEditing,
        loadingBanks,
        loadingConcepts,
        loadingContractTypes,
        loadingCostCenters,
        loadingCounterpartPricings,
        loadingOrigins,
        origins,
        paymentTypes,
        products,
        props,
        selectAddSubtotal,
        selectAddTaxes,
        selectedAccountingConcept,
        selectedCategory,
        selectedCompany,
        selectedCostCenter,
        selectedCounterpartPricing,
        selectedExploitation,
        showsCostCenter,
    } = ctx;
    const { $AccountingConceptApiService, $AccountingCostCenterApiService, $AccountingPricingApiService, $AccountingTypeApiService, $AddressApiService, $ConfiglistApiService, $ExploitationApiService, $ProductApiService } = useNuxtApp();

    const conceptOptions = computed(() =>
        accountingConcepts.value.map((c) => ({
            ...c,
            label: `${c.token || '—'} · ${c.name}`,
            code: c.id,
        })),
    );

    const counterpartPricingSelectOptions = computed(() =>
        counterpartPricingOptions.value.filter(
            (item) => !props.id || String(item.id) !== String(props.id),
        ),
    );

    const hydrateCounterpartPricing = (saved) => {
        if (!saved) {
            selectedCounterpartPricing.value = null;
            return;
        }
        const savedId = typeof saved === 'object' ? saved.id : saved;
        if (!savedId) {
            selectedCounterpartPricing.value = null;
            return;
        }
        const found = counterpartPricingOptions.value.find(
            (item) => String(item.id) === String(savedId),
        );
        if (found) {
            selectedCounterpartPricing.value = found;
            return;
        }
        const option = toCounterpartPricingOption(
            typeof saved === 'object' ? saved : { id: savedId },
        );
        counterpartPricingOptions.value = [...counterpartPricingOptions.value, option];
        selectedCounterpartPricing.value = option;
    };

    const loadCounterpartPricingOptions = async () => {
        loadingCounterpartPricings.value = true;
        try {
            const response = await $AccountingPricingApiService.getAll(
                '', 1, null, false, false, null, null, null, null, 200,
            );
            const list = Array.isArray(response?.results) ? response.results : [];
            counterpartPricingOptions.value = list.map(toCounterpartPricingOption);
        } catch (error) {
            console.error(error);
            counterpartPricingOptions.value = [];
        } finally {
            loadingCounterpartPricings.value = false;
        }
    };

    const loadExploitations = async () => {
        const response = await $ExploitationApiService.getData();
        let list = Array.isArray(response.results) ? response.results : [];
        try {
            const exploitation_id = localStorage.getItem('exploitation');
            if (exploitation_id) {
                const filtered = list.filter((e) => String(e.id) === String(exploitation_id));
                if (filtered.length) list = filtered;
            }
        } catch (error) {
            console.error(error);
        }
        exploitations.value = list.map((e) =>
            toSelectOption(e, (item) => `${item.token}${item.name ? ` · ${item.name}` : ''}`),
        );
        if (exploitations.value.length === 1) {
            selectedExploitation.value = exploitations.value[0];
        }
    };

    const applyCompanyFromExploitation = ({ overwrite = false } = {}) => {
        if (!overwrite && selectedCompany.value) return;

        const companyId = companyIdOf(selectedExploitation.value?.company);
        if (companyId != null) {
            const option = companies.value.find((c) => String(c.code) === String(companyId));
            if (option) {
                selectedCompany.value = option;
                return;
            }
        }

        if (!selectedCompany.value && companies.value.length === 1) {
            selectedCompany.value = companies.value[0];
        }
    };

    const loadCompanies = async () => {
        try {
            const response = await $ExploitationApiService.getCompanies();
            const list = Array.isArray(response.results) ? response.results : [];
            companies.value = list.map((c) =>
                toSelectOption(c, (item) => {
                    if (item.alias && item.name && item.alias !== item.name) {
                        return `${item.alias} · ${item.name}`;
                    }
                    return item.alias || item.name || String(item.id);
                }),
            );
            applyCompanyFromExploitation();
        } catch (error) {
            console.error(error);
            companies.value = [];
        }
    };

    const hydrateSelectedCostCenter = (response) => {
        if (!showsCostCenter.value) {
            selectedCostCenter.value = null;
            costCenterOnCounterpart.value = false;
            return;
        }

        const savedCostCenter =
            response?.accounting_cost_center ?? response?.cost_center ?? null;
        const savedCostCenterId =
            savedCostCenter != null && typeof savedCostCenter === 'object'
                ? savedCostCenter.id
                : savedCostCenter;

        if (savedCostCenterId != null) {
            selectedCostCenter.value =
                costCenters.value.find(
                    (c) => String(c.code ?? c.id) === String(savedCostCenterId),
                ) ||
                (typeof savedCostCenter === 'object'
                    ? mapCostCenterOption(savedCostCenter)
                    : null);
            return;
        }

        selectedCostCenter.value = null;
        costCenterOnCounterpart.value = false;
    };

    const loadCostCenters = async () => {
        loadingCostCenters.value = true;
        try {
            const response = await $AccountingCostCenterApiService.getAll();
            const list = Array.isArray(response) ? response : (response?.results ?? []);
            costCenters.value = list.map(mapCostCenterOption);
        } catch (error) {
            console.error(error);
            costCenters.value = [];
        } finally {
            loadingCostCenters.value = false;
        }
    };

    const getAccountingTypes = async () => {
        try {
            const response = await $AccountingTypeApiService.getAll();
            accountingTypes.value = response.results || [];
        } catch (error) {
            console.error(error);
        }
    };

    const getAccountingConcepts = async () => {
        if (!selectedCategory.value) {
            accountingConcepts.value = [];
            return;
        }

        loadingConcepts.value = true;
        try {
            const response = await $AccountingConceptApiService.getAll(
                '', 1, null, false,
                selectedCategory.value, selectedExploitation.value?.code || null,
                selectAddTaxes.value || selectAddSubtotal.value ? selectAddTaxes.value : null,
                selectAddTaxes.value || selectAddSubtotal.value ? selectAddSubtotal.value : null,
            );
            accountingConcepts.value = response.results;

            if (selectedAccountingConcept.value) {
                const stillValid = accountingConcepts.value.some(
                    (c) => c.id === selectedAccountingConcept.value.code,
                );
                if (!stillValid && !isEditing.value) selectedAccountingConcept.value = null;
            }
        } catch (error) {
            console.error(error);
            accountingConcepts.value = [];
        } finally {
            loadingConcepts.value = false;
        }
    };

    const getPaymentTypes = async () => {
        try {
            const response = await $ConfiglistApiService.getAll('contract/contract-payment-type');
            paymentTypes.value = (response.results || [])
                .filter((item) => item.token !== 'BALANCE')
                .map((item) => toSelectOption(item, (i) => `${i.token || ''} · ${i.name}`));
        } catch (error) {
            console.error(error);
            paymentTypes.value = [];
        }
    };

    const loadBanks = async () => {
        loadingBanks.value = true;
        try {
            const collected = [];
            let page = 1;
            let hasNext = true;
            while (hasNext && page <= 50) {
                const response = await $AddressApiService.getBanks(page);
                collected.push(...bankListFromResponse(response));
                hasNext = !Array.isArray(response) && !!response?.next;
                page += 1;
            }
            banks.value = collected
                .filter((bank) => bank && (bank.id != null || bank.token || bank.name))
                .map((bank) => toSelectOption(bank, bankOptionLabel));
        } catch (error) {
            console.error(error);
            banks.value = [];
        } finally {
            loadingBanks.value = false;
        }
    };

    const getProducts = async () => {
        try {
            const exploitationId = selectedExploitation.value?.code ?? null;
            const response = await $ProductApiService.getAll(
                '', [], 1, null, false, null, [], true, exploitationId,
            );
            const list = Array.isArray(response) ? response : response?.results ?? [];
            products.value = list.map((item) =>
                toSelectOption(
                    item,
                    (i) =>
                        `${i.name}${i.exploitation?.name ? ` (${i.exploitation.name})` : ''}`,
                ),
            );
        } catch (error) {
            console.error(error);
            products.value = [];
        }
    };

    const loadContractTypes = async () => {
        loadingContractTypes.value = true;
        try {
            const list = [];
            let page = 1;
            let hasNext = true;
            while (hasNext && page <= 50) {
                const response = await $ConfiglistApiService.getAll(
                    'contract/contract-use-type',
                    page,
                );
                list.push(...(response?.results || []));
                hasNext = !!response?.next;
                page += 1;
            }
            contractTypes.value = list.map((item) => toSelectOption(item));
        } catch (error) {
            console.error(error);
            contractTypes.value = [];
        } finally {
            loadingContractTypes.value = false;
        }
    };

    const loadOrigins = async () => {
        loadingOrigins.value = true;
        try {
            const response = await $ProductApiService.getOrigins();
            const list = Array.isArray(response?.results)
                ? response.results
                : Array.isArray(response)
                    ? response
                    : [];
            origins.value = list.map((item) => toSelectOption(item));
        } catch (error) {
            console.error(error);
            origins.value = [];
        } finally {
            loadingOrigins.value = false;
        }
    };

    return {
        conceptOptions,
        counterpartPricingSelectOptions,
        hydrateCounterpartPricing,
        loadCounterpartPricingOptions,
        loadExploitations,
        applyCompanyFromExploitation,
        loadCompanies,
        hydrateSelectedCostCenter,
        loadCostCenters,
        getAccountingTypes,
        getAccountingConcepts,
        getPaymentTypes,
        loadBanks,
        getProducts,
        loadContractTypes,
        loadOrigins,
    };
}
