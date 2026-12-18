<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';

const {
    categories,
    goToRelationsStep,
    invoiceCategoryOptions,
    paymentCategoryOptions,
    selectedAccountingConcept,
    selectedCategory,
    selectedInvoiceCategory,
    selectedPaymentCategory,
    t,
} = useAccountingPricingContext();
</script>

<template>
    <div class="flex items-center gap-3 border-b px-4 py-2.5 border-sky-300/45 bg-sky-50">
        <button type="button" class="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-semibold transition disabled:cursor-not-allowed disabled:opacity-50 border border-slate-200 bg-white text-slate-600 enabled:hover:bg-slate-50 !px-2.5 !py-1 !text-[11px] shrink-0 !text-sky-700"
            @click="goToRelationsStep">
            <Icon name="fa6-solid:arrow-left" class="size-3" />
            {{ t('common.go_back') }}
        </button>
        <div class="min-w-0">
            <p class="truncate text-[13px] font-bold text-sky-950">
                {{categories.find((c) => c.token === selectedCategory)?.name}}
                <template v-if="selectedCategory === 'invoice' && selectedInvoiceCategory">
                    · {{invoiceCategoryOptions.find((c) => c.token === selectedInvoiceCategory)?.name}}
                </template>
                <template v-if="selectedCategory === 'payment' && selectedPaymentCategory">
                    · {{paymentCategoryOptions.find((c) => c.token === selectedPaymentCategory)?.name}}
                </template>
            </p>
            <p v-if="selectedAccountingConcept" class="truncate font-mono text-[10px] tracking-wide text-slate-500">
                {{ selectedAccountingConcept.label || selectedAccountingConcept.name }}
            </p>
        </div>
    </div>
</template>
