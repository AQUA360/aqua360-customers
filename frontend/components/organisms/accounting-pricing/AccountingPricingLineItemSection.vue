<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';

const {
    attemptedSave,
    canEditProductChildren,
    isEditing,
    isRestCatchAll,
    lineItemTypes,
    lineitemCascadeLevel,
    loadingRelations,
    onLineItemTypesChange,
    onPriceIntervalsChange,
    onPriceRatesChange,
    onPriceVariablesChange,
    onProductsChange,
    priceIntervals,
    priceRates,
    priceVariables,
    products,
    selectAllLineItemTypes,
    selectAllPriceIntervals,
    selectAllPriceRates,
    selectAllPriceVariables,
    selectAllProducts,
    selectedLineItemTypes,
    selectedPriceIntervals,
    selectedPriceRates,
    selectedPriceVariables,
    selectedProducts,
    showLineItemTypesSection,
    showLineitemCascadeHint,
    showPartialLineItemsHint,
    showPartialPriceRatesHint,
    showPriceIntervalsSection,
    showPriceVariablesSection,
    showStoppedAtLevelHint,
    t,
} = useAccountingPricingContext();
</script>

<template>
    <section class="flex flex-col gap-3 border-b border-sky-300/45 px-4 py-3.5 last:border-b-0 [&>*]:!my-0">
        <div class="flex items-center gap-2">
            <h3 class="flex items-center gap-2 text-[0.8125rem] font-bold text-sky-950 [counter-increment:ap-sec] before:inline-flex before:size-[18px] before:flex-none before:items-center before:justify-center before:rounded-full before:bg-sky-300/45 before:text-[10px] before:font-bold before:text-sky-700 before:content-[counter(ap-sec)]">
                {{ t('pricing_block.line_items') }}
            </h3>
        </div>

        <p v-if="isRestCatchAll" class="text-[11px] leading-[1.35] text-slate-500">
            {{ t('pricing_block.accounting_pricing_rest_relations_optional_hint') }}
        </p>
        <p v-else-if="showLineitemCascadeHint" class="text-[11px] leading-[1.35] text-slate-500">
            {{ t('pricing_block.accounting_pricing_lineitem_cascade_hint') }}
            {{ t('pricing_block.accounting_pricing_unselected_keep_default_hint') }}
        </p>

        <div>
            <div class="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                <label class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600 !mb-0">
                    {{ t('common.products') }}
                    <span v-if="!isRestCatchAll">*</span>
                    <span v-else class="font-normal text-slate-400">
                        ({{ t('common.optional') }})
                    </span>
                </label>
                <button type="button"
                    class="rounded px-1.5 text-[11px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/40 disabled:opacity-40"
                    :disabled="!products.length || isEditing" @click="selectAllProducts">
                    {{ t('common.select_all') }}
                </button>
            </div>
            <v-select :model-value="selectedProducts" :options="products" multiple class="block w-full"
                :disabled="isEditing"
                :class="{ invalid: attemptedSave && !isRestCatchAll && !selectedProducts.length }"
                @update:model-value="onProductsChange">
                <template #no-options>
                    {{ t('common.no_records') }}
                </template>
            </v-select>
        </div>

        <div v-if="selectedProducts.length" class="flex flex-col gap-2 rounded-lg border border-sky-300/45 bg-sky-50 px-3 py-2.5">
            <div>
                <div class="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                    <label class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600 !mb-0">
                        {{ t('common.price_rates') }}
                        <span class="font-normal text-slate-400">({{ t('common.optional')
                            }})</span>
                        <span v-if="loadingRelations" class="ml-1">…</span>
                    </label>
                    <button type="button"
                        class="rounded px-1.5 text-[11px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/40 disabled:opacity-40"
                        :disabled="!priceRates.length || !canEditProductChildren"
                        @click="selectAllPriceRates">
                        {{ t('common.select_all') }}
                    </button>
                </div>
                <v-select :model-value="selectedPriceRates" :options="priceRates" multiple
                    :disabled="!priceRates.length || !canEditProductChildren" class="block w-full"
                    @update:model-value="onPriceRatesChange">
                    <template #no-options>
                        {{ t('common.no_records') }}
                    </template>
                </v-select>
                <p v-if="showStoppedAtLevelHint && lineitemCascadeLevel === 'product'"
                    class="mt-1.5 text-[11px] leading-[1.35] text-slate-500">
                    {{ t('pricing_block.accounting_pricing_stopped_at_product_hint') }}
                </p>
                <p v-if="showPartialPriceRatesHint"
                    class="mt-1.5 text-[11px] leading-[1.35] text-slate-500">
                    {{ t('pricing_block.accounting_pricing_partial_price_rates_hint') }}
                </p>
            </div>

            <div v-if="showLineItemTypesSection">
                <div class="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                    <label class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600 !mb-0">
                        {{ t('pricing_block.line_items') }}
                        <span class="font-normal text-slate-400">({{ t('common.optional')
                            }})</span>
                    </label>
                    <button type="button"
                        class="rounded px-1.5 text-[11px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/40 disabled:opacity-40"
                        :disabled="!lineItemTypes.length || !canEditProductChildren"
                        @click="selectAllLineItemTypes">
                        {{ t('common.select_all') }}
                    </button>
                </div>
                <v-select :model-value="selectedLineItemTypes" :options="lineItemTypes" multiple
                    :disabled="!lineItemTypes.length || !canEditProductChildren" class="block w-full"
                    @update:model-value="onLineItemTypesChange">
                    <template #no-options>
                        {{ t('common.no_records') }}
                    </template>
                </v-select>
                <p v-if="showStoppedAtLevelHint && lineitemCascadeLevel === 'price_rate'"
                    class="mt-1.5 text-[11px] leading-[1.35] text-slate-500">
                    {{ t('pricing_block.accounting_pricing_stopped_at_price_rate_hint') }}
                </p>
                <p v-if="showPartialLineItemsHint"
                    class="mt-1.5 text-[11px] leading-[1.35] text-slate-500">
                    {{ t('pricing_block.accounting_pricing_partial_line_items_hint') }}
                </p>
            </div>

            <div v-if="showPriceIntervalsSection">
                <div class="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                    <label class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600 !mb-0">
                        {{ t('pricing_block.price_interval') }}
                        <span class="font-normal text-slate-400">({{ t('common.optional')
                            }})</span>
                    </label>
                    <button type="button"
                        class="rounded px-1.5 text-[11px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/40 disabled:opacity-40"
                        :disabled="!priceIntervals.length || !canEditProductChildren"
                        @click="selectAllPriceIntervals">
                        {{ t('common.select_all') }}
                    </button>
                </div>
                <v-select :model-value="selectedPriceIntervals" :options="priceIntervals" multiple
                    :disabled="!canEditProductChildren" class="block w-full"
                    @update:model-value="onPriceIntervalsChange">
                    <template #no-options>
                        {{ t('common.no_records') }}
                    </template>
                </v-select>
            </div>

            <div v-if="showPriceVariablesSection">
                <div class="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                    <label class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600 !mb-0">
                        {{ t('pricing_block.variable_price') }}
                        <span class="font-normal text-slate-400">({{ t('common.optional')
                            }})</span>
                    </label>
                    <button type="button"
                        class="rounded px-1.5 text-[11px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/40 disabled:opacity-40"
                        :disabled="!priceVariables.length || !canEditProductChildren"
                        @click="selectAllPriceVariables">
                        {{ t('common.select_all') }}
                    </button>
                </div>
                <v-select :model-value="selectedPriceVariables" :options="priceVariables" multiple
                    :disabled="!canEditProductChildren" class="block w-full"
                    @update:model-value="onPriceVariablesChange">
                    <template #no-options>
                        {{ t('common.no_records') }}
                    </template>
                </v-select>
            </div>

            <p v-if="showStoppedAtLevelHint && lineitemCascadeLevel === 'line_item_type'"
                class="text-[11px] leading-[1.35] text-slate-500">
                {{ t('pricing_block.accounting_pricing_stopped_at_line_item_hint') }}
            </p>
        </div>
    </section>
</template>
