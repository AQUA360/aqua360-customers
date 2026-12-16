<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';

const {
    existingSelection,
    groupValues,
    selectedCategory,
    separateByOrigin,
    separateByPaymentOrigin,
    separateBySign,
    separateByType,
    showsBankPaymentOrigin,
    t,
} = useAccountingPricingContext();
</script>

<template>
    <div class="flex flex-col gap-2 rounded-lg border border-sky-300/45 bg-sky-50 px-3 py-2.5 sm:col-span-2">
        <label class="inline-flex items-center gap-2 text-[12px] text-sky-950"
            :class="existingSelection ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'">
            <input v-model="groupValues" type="checkbox" class="checkbox"
                :disabled="!!existingSelection" />
            <span>{{ t('pricing_block.accounting_pricing_group_values') }}</span>
        </label>
        <p class="mt-1 text-[11px] leading-[1.35] text-slate-500">
            {{ t('pricing_block.accounting_pricing_group_values_hint') }}
        </p>
    </div>

    <div v-if="selectedCategory === 'invoice' && groupValues"
        class="flex flex-col gap-2 rounded-lg border border-sky-300/45 bg-sky-50 px-3 py-2.5 sm:col-span-2">
        <label class="inline-flex items-center gap-2 text-[12px] text-sky-950"
            :class="existingSelection ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'">
            <input v-model="separateByOrigin" type="checkbox" class="checkbox"
                :disabled="!!existingSelection" />
            <span>{{ t('pricing_block.accounting_pricing_separate_by_origin') }}</span>
        </label>
        <p class="mt-1 text-[11px] leading-[1.35] text-slate-500">
            {{ t('pricing_block.accounting_pricing_separate_by_origin_hint') }}
        </p>
    </div>

    <div v-if="selectedCategory === 'payment' && groupValues"
        class="flex flex-col gap-2 rounded-lg border border-sky-300/45 bg-sky-50 px-3 py-2.5 sm:col-span-2">
        <div>
            <label class="inline-flex items-center gap-2 text-[12px] text-sky-950"
                :class="existingSelection ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'">
                <input v-model="separateByType" type="checkbox" class="checkbox"
                    :disabled="!!existingSelection" />
                <span>{{ t('pricing_block.accounting_pricing_separate_by_type') }}</span>
            </label>
        </div>
        <div>
            <label class="inline-flex items-center gap-2 text-[12px] text-sky-950"
                :class="existingSelection ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'">
                <input v-model="separateBySign" type="checkbox" class="checkbox"
                    :disabled="!!existingSelection" />
                <span>{{ t('pricing_block.accounting_pricing_separate_by_sign') }}</span>
            </label>
            <p class="mt-1 text-[11px] leading-[1.35] text-slate-500">
                {{ t('pricing_block.accounting_pricing_separate_by_sign_hint') }}
            </p>
        </div>
        <div v-if="showsBankPaymentOrigin">
            <label class="inline-flex items-center gap-2 text-[12px] text-sky-950"
                :class="existingSelection ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'">
                <input v-model="separateByPaymentOrigin" type="checkbox" class="checkbox"
                    :disabled="!!existingSelection" />
                <span>{{ t('pricing_block.accounting_pricing_separate_by_payment_origin') }}</span>
            </label>
            <p class="mt-1 text-[11px] leading-[1.35] text-slate-500">
                {{ t('pricing_block.accounting_pricing_separate_by_payment_origin_hint') }}
            </p>
        </div>
    </div>
</template>
