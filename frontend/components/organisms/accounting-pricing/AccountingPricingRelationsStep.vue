<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';
import AccountingPricingCategorySection from './AccountingPricingCategorySection.vue';
import AccountingPricingInvoiceSection from './AccountingPricingInvoiceSection.vue';
import AccountingPricingPaymentSection from './AccountingPricingPaymentSection.vue';
import AccountingPricingLineItemSection from './AccountingPricingLineItemSection.vue';

const {
    canGoToValuesStep,
    goToValuesStep,
    selectedAccountingConcept,
    selectedCategory,
    t,
} = useAccountingPricingContext();
</script>

<template>
    <div class="flex flex-col">
        <AccountingPricingCategorySection />
        <AccountingPricingInvoiceSection v-if="selectedCategory === 'invoice' && selectedAccountingConcept" />
        <AccountingPricingPaymentSection v-if="selectedCategory === 'payment'" />
        <AccountingPricingLineItemSection v-if="selectedCategory === 'lineitem'" />

        <div class="sticky bottom-0 z-[2] flex flex-row-reverse items-center gap-2 rounded-b-lg border-t border-sky-300/45 bg-sky-300/15 px-4 py-2.5 backdrop-blur-sm">
            <button type="button" class="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-semibold transition disabled:cursor-not-allowed disabled:opacity-50 bg-sky-700 text-white shadow-sm enabled:hover:bg-sky-800" :disabled="!canGoToValuesStep"
                @click="goToValuesStep">
                {{ t('common.next') }}
                <Icon name="fa6-solid:arrow-right" class="size-3" />
            </button>
        </div>
    </div>
</template>
