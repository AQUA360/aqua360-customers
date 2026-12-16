<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';
import AccountingPricingContextSummary from './AccountingPricingContextSummary.vue';
import AccountingPricingDefaultsSection from './AccountingPricingDefaultsSection.vue';
import AccountingPricingScopeSection from './AccountingPricingScopeSection.vue';
import AccountingPricingAssignmentsSection from './AccountingPricingAssignmentsSection.vue';
import AccountingPricingAdditionalLinesSection from './AccountingPricingAdditionalLinesSection.vue';

const {
    hasAssignmentRows,
    loadingExisting,
    saving,
    t,
} = useAccountingPricingContext();
</script>

<template>
    <div class="flex flex-col">
        <AccountingPricingContextSummary />

        <AccountingPricingScopeSection />

        <AccountingPricingDefaultsSection />

        <section v-if="loadingExisting" class="flex flex-col gap-3 border-b border-sky-300/45 px-4 py-3.5 last:border-b-0 [&>*]:!my-0 items-center text-[12px] text-slate-500">
            <span>
                <Icon name="fa6-solid:spinner" class="mr-1.5 animate-spin" />
                {{ t('common.loading') }}
            </span>
        </section>

        <AccountingPricingAssignmentsSection v-else-if="hasAssignmentRows" />

        <AccountingPricingAdditionalLinesSection />

        <div class="sticky bottom-0 z-[2] flex flex-row-reverse items-center gap-2 rounded-b-lg border-t border-sky-300/45 bg-sky-300/15 px-4 py-2.5 backdrop-blur-sm">
            <button type="submit" class="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-semibold transition disabled:cursor-not-allowed disabled:opacity-50 bg-sky-700 text-white shadow-sm enabled:hover:bg-sky-800" :disabled="saving || loadingExisting">
                <Icon :name="saving || loadingExisting ? 'fa6-solid:spinner' : 'fa6-solid:floppy-disk'" class="size-3"
                    :class="{ 'animate-spin': saving || loadingExisting }" />
                {{ saving || loadingExisting ? t('common.loading') : t('common.save') }}
            </button>
        </div>
    </div>
</template>
