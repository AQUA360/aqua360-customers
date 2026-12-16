<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';
import { placeDropdown } from '~/composables/accounting-pricing/accountingPricingUtils';

const {
    attemptedSave,
    contractTypes,
    declareAsOptions,
    invoiceCategoryHint,
    invoiceCategoryOptions,
    isEditing,
    loadingContractTypes,
    loadingOrigins,
    onContractTypesChange,
    onOriginsChange,
    origins,
    restorePreviousOnPayment,
    selectAllContractTypes,
    selectAllOrigins,
    selectInvoiceCategory,
    selectedContractTypes,
    selectedInvoiceCategory,
    selectedOrigins,
    showsInvoiceContractTypes,
    showsInvoiceOrigins,
    showsUndeclarePrevious,
    signOptions,
    t,
    undeclareDeclareAs,
    undeclarePrevious,
    undeclarePreviousHint,
    undeclareSign,
} = useAccountingPricingContext();
</script>

<template>
    <section class="flex flex-col gap-3 border-b border-sky-300/45 px-4 py-3.5 last:border-b-0 [&>*]:!my-0">
        <div class="flex items-center gap-2">
            <h3 class="flex items-center gap-2 text-[0.8125rem] font-bold text-sky-950 [counter-increment:ap-sec] before:inline-flex before:size-[18px] before:flex-none before:items-center before:justify-center before:rounded-full before:bg-sky-300/45 before:text-[10px] before:font-bold before:text-sky-700 before:content-[counter(ap-sec)]">
                {{ t('pricing_block.accounting_pricing_invoice_category') }} {{ selectedInvoiceCategory }}
            </h3>
        </div>

        <div>
            <div class="flex flex-wrap gap-1.5" :class="{ 'rounded-lg border border-red-300 p-1.5': attemptedSave && !selectedInvoiceCategory }">
                <button v-for="invoiceCategory in invoiceCategoryOptions" :key="invoiceCategory.token"
                    type="button"
                    class="rounded-full border border-sky-300 bg-white px-3 py-1 text-[12px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/35"
                    :class="selectedInvoiceCategory === invoiceCategory.token
                        ? 'border-sky-700 bg-sky-700 text-white shadow-sm enabled:hover:bg-sky-700 disabled:cursor-default disabled:opacity-100'
                        : isEditing
                            ? 'cursor-not-allowed opacity-55'
                            : ''
                        " :disabled="isEditing"
                    :aria-pressed="selectedInvoiceCategory === invoiceCategory.token"
                    @click="selectInvoiceCategory(invoiceCategory.token)">
                    {{ invoiceCategory.name }}
                </button>
            </div>
            <p class="mt-2 text-[11px] leading-[1.35] text-slate-500">
                {{ invoiceCategoryHint }}
            </p>
        </div>

        <div v-if="showsInvoiceOrigins">
            <div class="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                <label class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600 !mb-0">
                    {{ t('common.origins') }}
                    <span class="font-normal text-slate-400">({{
                        t('common.optional') }})</span>
                    <span v-if="loadingOrigins" class="ml-1">…</span>
                </label>
                <button type="button"
                    class="rounded px-1.5 text-[11px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/40 disabled:opacity-40"
                    :disabled="!origins.length" @click="selectAllOrigins">
                    {{ t('common.select_all') }}
                </button>
            </div>
            <v-select :model-value="selectedOrigins" :options="origins" multiple class="block w-full"
                :loading="loadingOrigins" :disabled="loadingOrigins"
                @update:model-value="onOriginsChange">
                <template #no-options>
                    {{ t('common.no_records') }}
                </template>
            </v-select>
            <p class="mt-1.5 text-[11px] leading-[1.35] text-slate-500">
                {{ t('pricing_block.accounting_pricing_invoice_origins_hint') }}
            </p>
        </div>

        <div v-if="showsInvoiceContractTypes">
            <div class="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                <label class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600 !mb-0">
                    {{ t('common.usage_type') }}
                    <span class="font-normal text-slate-400">({{
                        t('common.optional') }})</span>
                    <span v-if="loadingContractTypes" class="ml-1">…</span>
                </label>
                <button type="button"
                    class="rounded px-1.5 text-[11px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/40 disabled:opacity-40"
                    :disabled="!contractTypes.length" @click="selectAllContractTypes">
                    {{ t('common.select_all') }}
                </button>
            </div>
            <v-select :model-value="selectedContractTypes" :options="contractTypes" multiple
                class="block w-full" :loading="loadingContractTypes" :disabled="loadingContractTypes"
                @update:model-value="onContractTypesChange">
                <template #no-options>
                    {{ t('common.no_records') }}
                </template>
            </v-select>
            <p class="mt-1.5 text-[11px] leading-[1.35] text-slate-500">
                {{ t('pricing_block.accounting_pricing_invoice_contract_types_hint') }}
            </p>
        </div>

        <div v-if="showsUndeclarePrevious" class="flex flex-col gap-2 rounded-lg border border-sky-300/45 bg-sky-50 px-3 py-2.5">
            <label class="inline-flex items-center gap-2 text-[12px] text-sky-950">
                <input v-model="undeclarePrevious" type="checkbox" class="checkbox" />
                <span>{{ t('pricing_block.accounting_pricing_undeclare_previous') }}</span>
            </label>
            <p class="mt-1.5 text-[11px] leading-[1.35] text-slate-500">
                {{ undeclarePreviousHint }}
            </p>
            <div v-if="undeclarePrevious" class="mt-3 grid gap-3 border-t pt-3 sm:grid-cols-2 border-sky-300/55">
                <div>
                    <label
                        class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                        {{ t('pricing_block.accounting_pricing_undeclare_declare_as') }}
                    </label>
                    <v-select v-model="undeclareDeclareAs" :options="declareAsOptions"
                        :reduce="(option) => option.token" label="name" class="block w-full"
                        :clearable="false" append-to-body :calculate-position="placeDropdown" />
                </div>
                <div>
                    <label
                        class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                        {{ t('pricing_block.accounting_pricing_undeclare_sign') }}
                    </label>
                    <v-select v-model="undeclareSign" :options="signOptions"
                        :reduce="(option) => option.token" label="name" class="block w-full"
                        :clearable="false" append-to-body :calculate-position="placeDropdown" />
                </div>
                <p class="sm:col-span-2 text-[11px] leading-[1.35] text-slate-500">
                    {{ t('pricing_block.accounting_pricing_undeclare_declare_hint') }}
                </p>
            </div>
            <label class="mt-3 inline-flex cursor-pointer items-center gap-2 border-t pt-3 text-[13px] text-sky-950 border-sky-300/55">
                <input v-model="restorePreviousOnPayment" type="checkbox" class="checkbox" />
                <span>{{ t('pricing_block.accounting_pricing_restore_previous_on_payment') }}</span>
            </label>
            <p class="mt-1.5 text-[11px] leading-[1.35] text-slate-500">
                {{ t('pricing_block.accounting_pricing_restore_previous_on_payment_hint') }}
            </p>
        </div>
    </section>
</template>
