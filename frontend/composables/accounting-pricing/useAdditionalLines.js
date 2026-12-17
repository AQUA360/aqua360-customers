// Extra declaration lines attached to the pricing (list, create/edit modal, deactivate).
import { computed } from 'vue';
import {
    costCenterIdOf,
    mapAdditionalLineConceptOption,
    mapCostCenterOption,
    normalizeAdditionalDeclareAs,
    normalizeSign,
    optionalText,
} from './accountingPricingUtils';

export function useAdditionalLines(ctx) {
    const {
        additionalLineAttemptedSave,
        additionalLineConcepts,
        additionalLineForm,
        additionalLines,
        costCenters,
        loadCostCenters,
        loadingAdditionalLineConcepts,
        loadingAdditionalLines,
        props,
        savingAdditionalLine,
        showAdditionalLinePanel,
        t,
        toast,
    } = ctx;
    const { $AccountingAdditionalLineApiService, $AccountingConceptApiService } = useNuxtApp();

    const additionalLineConceptOptions = computed(() =>
        additionalLineConcepts.value.map((c) => ({
            ...c,
            label: `${c.token || '—'} · ${c.name}`,
            code: c.id,
        })),
    );

    const activeAdditionalLines = computed(() =>
        (additionalLines.value || []).filter((line) => line.is_active !== false),
    );

    const resetAdditionalLineForm = () => {
        additionalLineForm.value = {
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
        };
        additionalLineAttemptedSave.value = false;
    };

    const mapAdditionalLineCostCenterOption = (costCenter) => {
        if (!costCenter) return null;
        const mapped = mapCostCenterOption(costCenter);
        const savedId = costCenter.id ?? costCenter.code ?? null;
        if (savedId == null) return mapped;
        return (
            costCenters.value.find(
                (c) => String(c.code ?? c.id) === String(savedId),
            ) || mapped
        );
    };

    const loadAdditionalLineConcepts = async () => {
        loadingAdditionalLineConcepts.value = true;
        try {
            const response = await $AccountingConceptApiService.getAll('', 1, null, false);
            additionalLineConcepts.value = response.results || [];
        } catch (error) {
            console.error(error);
            additionalLineConcepts.value = [];
        } finally {
            loadingAdditionalLineConcepts.value = false;
        }
    };

    const loadAdditionalLines = async () => {
        if (!props.id) {
            additionalLines.value = [];
            return;
        }
        loadingAdditionalLines.value = true;
        try {
            const response = await $AccountingAdditionalLineApiService.getAll(props.id, true);
            additionalLines.value = response.results || [];
        } catch (error) {
            console.error(error);
            // Keep nested lines from getDetail when the list endpoint is unavailable.
        } finally {
            loadingAdditionalLines.value = false;
        }
    };

    const openAdditionalLinePanel = async (line = null) => {
        if (!props.id) {
            toast.info(t('pricing_block.accounting_pricing_additional_lines_save_first'));
            return;
        }
        if (!additionalLineConcepts.value.length) {
            await loadAdditionalLineConcepts();
        }
        if (!costCenters.value.length) {
            await loadCostCenters();
        }
        if (line) {
            additionalLineForm.value = {
                id: line.id,
                token: line.token || '',
                tokenReturn: line.token_return || '',
                name: line.name || '',
                declaredAs: line.declared_as || '',
                declaredAsReturn: line.declared_as_return || '',
                accountingConcept: mapAdditionalLineConceptOption(line.accounting_concept),
                accountingCostCenter: mapAdditionalLineCostCenterOption(
                    line.accounting_cost_center,
                ),
                isNegative: !!line.is_negative,
                declareAs: normalizeAdditionalDeclareAs(line.declare_as),
                declareSign: normalizeSign(line.declare_sign),
                returnDeclareAs: normalizeAdditionalDeclareAs(line.return_declare_as),
                returnSign: normalizeSign(line.return_sign, 'negative'),
                returnDeclareAsPayment: normalizeAdditionalDeclareAs(
                    line.return_declare_as_payment,
                ),
                returnSignPayment: normalizeSign(line.return_sign_payment, 'negative'),
            };
        } else {
            resetAdditionalLineForm();
        }
        additionalLineAttemptedSave.value = false;
        showAdditionalLinePanel.value = true;
    };

    const closeAdditionalLinePanel = () => {
        showAdditionalLinePanel.value = false;
        resetAdditionalLineForm();
    };

    const canSaveAdditionalLine = computed(() => {
        const form = additionalLineForm.value;
        return !!(
            (form.token || '').trim() &&
            (form.name || '').trim() &&
            (form.accountingConcept?.code ?? form.accountingConcept?.id)
        );
    });

    const saveAdditionalLine = async () => {
        additionalLineAttemptedSave.value = true;
        if (!props.id || !canSaveAdditionalLine.value) return;

        savingAdditionalLine.value = true;
        try {
            const form = additionalLineForm.value;
            await $AccountingAdditionalLineApiService.save({
                id: form.id || null,
                accounting_pricing_id: props.id,
                accounting_concept_id: form.accountingConcept?.code ?? form.accountingConcept?.id,
                accounting_cost_center_id: costCenterIdOf(form.accountingCostCenter),
                token: (form.token || '').trim(),
                token_return: optionalText(form.tokenReturn),
                name: (form.name || '').trim(),
                declared_as: optionalText(form.declaredAs),
                declared_as_return: optionalText(form.declaredAsReturn),
                is_negative: !!form.isNegative,
                declare_as: normalizeAdditionalDeclareAs(form.declareAs),
                declare_sign: normalizeSign(form.declareSign),
                return_declare_as: normalizeAdditionalDeclareAs(form.returnDeclareAs),
                return_sign: normalizeSign(form.returnSign, 'negative'),
                return_declare_as_payment: normalizeAdditionalDeclareAs(
                    form.returnDeclareAsPayment,
                ),
                return_sign_payment: normalizeSign(form.returnSignPayment, 'negative'),
                is_active: true,
            });
            closeAdditionalLinePanel();
            await loadAdditionalLines();
            toast.success(t('common.correct_save'));
        } catch (error) {
            console.error(error);
            toast.error(t('common.error'));
        } finally {
            savingAdditionalLine.value = false;
        }
    };

    const deactivateAdditionalLine = async (line) => {
        if (!line?.id) return;
        try {
            await $AccountingAdditionalLineApiService.doDelete({ id: line.id });
            await loadAdditionalLines();
            toast.success(t('common.deactivated'));
        } catch (error) {
            console.error(error);
            toast.error(t('common.error'));
        }
    };

    return {
        additionalLineConceptOptions,
        activeAdditionalLines,
        resetAdditionalLineForm,
        mapAdditionalLineCostCenterOption,
        loadAdditionalLineConcepts,
        loadAdditionalLines,
        openAdditionalLinePanel,
        closeAdditionalLinePanel,
        canSaveAdditionalLine,
        saveAdditionalLine,
        deactivateAdditionalLine,
    };
}
