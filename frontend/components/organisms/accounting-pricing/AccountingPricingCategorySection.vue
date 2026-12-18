<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';

const {
    attemptedSave,
    categories,
    conceptOptions,
    isEditing,
    loadingConcepts,
    selectAddSubtotal,
    selectAddTaxes,
    selectCategory,
    selectedAccountingConcept,
    selectedCategory,
    t,
} = useAccountingPricingContext();
</script>

<template>
    <section class="flex flex-col gap-3 border-b border-sky-300/45 px-4 py-3.5 last:border-b-0 [&>*]:!my-0">
        <div class="flex items-center gap-2">
            <h3 class="flex items-center gap-2 text-[0.8125rem] font-bold text-sky-950 [counter-increment:ap-sec] before:inline-flex before:size-[18px] before:flex-none before:items-center before:justify-center before:rounded-full before:bg-sky-300/45 before:text-[10px] before:font-bold before:text-sky-700 before:content-[counter(ap-sec)]">
                {{ t('contract_block.category') }}
            </h3>
        </div>

        <div class="flex flex-wrap gap-1.5" :class="{ 'rounded-lg border border-red-300 p-1.5': attemptedSave && !selectedCategory }">
            <button v-for="category in categories" :key="category.token" type="button"
                class="rounded-full border border-sky-300 bg-white px-3 py-1 text-[12px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/35"
                :class="selectedCategory === category.token
                    ? 'border-sky-700 bg-sky-700 text-white shadow-sm enabled:hover:bg-sky-700 disabled:cursor-default disabled:opacity-100'
                    : isEditing
                        ? 'cursor-not-allowed opacity-55'
                        : ''
                    " :disabled="isEditing" @click="selectCategory(category.token)">
                {{ category.name }}
            </button>
        </div>

        <template v-if="selectedCategory">
            <div class="mb-3 flex flex-wrap items-center gap-3">
                <label class="inline-flex items-center gap-2 text-[12px] text-sky-950"
                    :class="isEditing ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'">
                    <input v-model="selectAddTaxes" type="checkbox" class="checkbox"
                        :disabled="isEditing" />
                    <span>{{ t('taxes') }}</span>
                </label>
                <label class="inline-flex items-center gap-2 text-[12px] text-sky-950"
                    :class="isEditing ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'">
                    <input v-model="selectAddSubtotal" type="checkbox" class="checkbox"
                        :disabled="isEditing" />
                    <span>{{ t('subtotal') }}</span>
                </label>
            </div>
            <p class="mb-3 text-[11px] leading-[1.35] text-slate-500">
                {{ t('pricing_block.accounting_concept_type_filters_hint') }}
            </p>

            <label
                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                {{ t('pricing_block.accounting_concept') }} *
                <span v-if="loadingConcepts"
                    class="ml-1 normal-case tracking-normal text-slate-400">…</span>
            </label>
            <v-select v-model="selectedAccountingConcept" :options="conceptOptions"
                :disabled="loadingConcepts || isEditing" class="block w-full"
                :class="{ invalid: attemptedSave && !selectedAccountingConcept }">
                <template #no-options>
                    {{ t('common.no_records') }}
                </template>
            </v-select>
        </template>
    </section>
</template>
