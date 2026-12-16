<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';

const {
    canGoToValuesStep,
    formStep,
    goToRelationsStep,
    goToValuesStep,
    t,
} = useAccountingPricingContext();
</script>

<template>
    <div class="flex items-end gap-1.5 overflow-x-auto scrollbar-hide">
        <button type="button"
            class="relative inline-flex shrink-0 items-center gap-2 rounded-t-md px-4 py-2 text-[12px] font-semibold transition-colors"
            :class="formStep === 'relations'
                ? 'border border-sky-700 bg-sky-700 text-white'
                : 'border border-b-0 border-sky-300 bg-sky-300/40 text-sky-700 hover:bg-sky-300'"
            :disabled="formStep === 'relations'" @click="goToRelationsStep">
            <span class="flex size-4 items-center justify-center rounded-full text-[10px] font-bold"
                :class="formStep === 'relations' ? 'bg-white/25' : 'bg-sky-100'">1</span>
            {{ t('contract_block.category') }}
        </button>
        <button type="button"
            class="relative inline-flex shrink-0 items-center gap-2 rounded-t-md px-4 py-2 text-[12px] font-semibold transition-colors"
            :class="formStep === 'values'
                ? 'border border-sky-700 bg-sky-700 text-white'
                : canGoToValuesStep
                    ? 'border border-b-0 border-sky-300 bg-sky-300/40 text-sky-700 hover:bg-sky-300'
                    : 'cursor-not-allowed border border-b-0 border-slate-200 bg-slate-50 text-slate-400'"
            :disabled="formStep === 'values' || !canGoToValuesStep" @click="goToValuesStep">
            <span class="flex size-4 items-center justify-center rounded-full text-[10px] font-bold"
                :class="formStep === 'values' ? 'bg-white/25' : 'bg-sky-100'">2</span>
            {{ t('pricing_block.accounting_pricing_assign_values_title') }}
        </button>
    </div>
</template>
