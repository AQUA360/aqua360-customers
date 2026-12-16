<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';
import { placeDropdown } from '~/composables/accounting-pricing/accountingPricingUtils';

const {
    attemptedSave,
    bankPaymentOriginExclusive,
    banks,
    companies,
    costCenterOnCounterpart,
    costCenters,
    counterpartPricingSelectOptions,
    declareAsOptions,
    existingSelection,
    exploitations,
    ibanScopeHint,
    loadingBanks,
    loadingCostCenters,
    loadingCounterpartPricings,
    movementScopeHint,
    onBanksChange,
    paymentOriginHint,
    paymentOriginOptions,
    restorePreviousOnPayment,
    selectAllBanks,
    selectPaymentOrigin,
    selectedBanks,
    selectedCategory,
    selectedCompany,
    selectedCostCenter,
    selectedCounterpartPricing,
    selectedExploitation,
    selectedForeignIban,
    selectedIncomingPayments,
    selectedNationalIban,
    selectedOutgoingPayments,
    selectedPaymentOrigin,
    showExploitation,
    showsBankPaymentOrigin,
    showsCostCenter,
    showsIbanPaymentScope,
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
                {{ t('pricing_block.accounting_pricing_scope_title') }}
            </h3>
        </div>

        <div class="grid gap-3 sm:grid-cols-2">
            <div v-if="showExploitation">
                <label
                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                    {{ t('exploitation') }} *
                </label>
                <v-select v-model="selectedExploitation" :options="exploitations" class="block w-full"
                    :disabled="!!existingSelection"
                    :class="{ invalid: attemptedSave && !selectedExploitation }">
                    <template #no-options>
                        {{ t('common.no_records') }}
                    </template>
                </v-select>
            </div>

            <div>
                <label
                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                    {{ t('company') }} *
                </label>
                <v-select v-model="selectedCompany" :options="companies"
                    class="block w-full [&_.vs__dropdown-toggle]:flex-nowrap [&_.vs__selected-options]:flex-nowrap [&_.vs__selected-options]:overflow-hidden [&_.vs__selected]:block [&_.vs__selected]:max-w-full [&_.vs__selected]:truncate" :disabled="!!existingSelection"
                    :class="{ invalid: attemptedSave && !selectedCompany }">
                    <template #no-options>
                        {{ t('common.no_records') }}
                    </template>
                </v-select>
            </div>

            <div v-if="showsCostCenter" class="space-y-2">
                <label
                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                    {{ t('pricing_block.accounting_cost_center') }}
                    <span class="font-normal text-slate-400">({{ t('common.optional')
                        }})</span>
                    <span v-if="loadingCostCenters" class="ml-1">…</span>
                </label>
                <v-select v-model="selectedCostCenter" :options="costCenters" :clearable="true"
                    class="block w-full" :loading="loadingCostCenters"
                    :disabled="loadingCostCenters || !!existingSelection">
                    <template #no-options>
                        {{ t('common.no_records') }}
                    </template>
                </v-select>
                <template v-if="selectedCategory === 'payment'">
                    <label
                        class="inline-flex items-center gap-2 text-[12px] text-sky-950"
                        :class="existingSelection || !selectedCostCenter
                            ? 'cursor-not-allowed opacity-60'
                            : 'cursor-pointer'">
                        <input v-model="costCenterOnCounterpart" type="checkbox" class="checkbox"
                            :disabled="!!existingSelection || !selectedCostCenter" />
                        <span>{{ t('pricing_block.accounting_pricing_cost_center_on_counterpart') }}</span>
                    </label>
                    <!-- <p class="text-[11px] leading-[1.35] text-slate-500">
                        {{ t('pricing_block.accounting_pricing_cost_center_on_counterpart_hint') }}
                    </p>-->
                </template>
            </div>

            <div v-if="showsIbanPaymentScope"
                class="flex flex-col gap-2 rounded-lg border border-sky-300/45 bg-sky-50 px-3 py-2.5 sm:col-span-2">
                <div>
                    <div class="flex flex-wrap gap-4">
                        <label
                            class="inline-flex items-center gap-2 text-[12px] text-sky-950">
                            <input v-model="selectedForeignIban" type="checkbox" class="checkbox" />
                            <span>{{ t('pricing_block.accounting_pricing_foreign_iban') }}</span>
                        </label>
                        <label
                            class="inline-flex items-center gap-2 text-[12px] text-sky-950">
                            <input v-model="selectedNationalIban" type="checkbox" class="checkbox" />
                            <span>{{ t('pricing_block.accounting_pricing_national_iban') }}</span>
                        </label>
                    </div>
                    <p class="mt-1.5 text-[11px] leading-[1.35] text-slate-500">
                        {{ ibanScopeHint }}
                    </p>
                </div>
                <div>
                    <div class="flex flex-wrap gap-4">
                        <label
                            class="inline-flex items-center gap-2 text-[12px] text-sky-950">
                            <input v-model="selectedOutgoingPayments" type="checkbox"
                                class="checkbox" />
                            <span>{{ t('pricing_block.accounting_pricing_outgoing_payments') }}</span>
                        </label>
                        <label
                            class="inline-flex items-center gap-2 text-[12px] text-sky-950">
                            <input v-model="selectedIncomingPayments" type="checkbox"
                                class="checkbox" />
                            <span>{{ t('pricing_block.accounting_pricing_incoming_payments') }}</span>
                        </label>
                    </div>
                    <p class="mt-1.5 text-[11px] leading-[1.35] text-slate-500">
                        {{ movementScopeHint }}
                    </p>
                </div>
            </div>

            <div v-if="showsBankPaymentOrigin" class="flex flex-col gap-2 rounded-lg border border-sky-300/45 bg-sky-50 px-3 py-2.5 sm:col-span-2">
                <p class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                    {{ t('billing_block.payment_origin') }}
                </p>
                <div class="flex flex-wrap gap-1.5">
                    <button type="button"
                        class="rounded-full border border-sky-300 bg-white px-3 py-1 text-[12px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/35"
                        :class="!selectedPaymentOrigin
                            ? 'border-sky-700 bg-sky-700 text-white shadow-sm enabled:hover:bg-sky-700 disabled:cursor-default disabled:opacity-100'
                            : existingSelection
                                ? 'cursor-not-allowed opacity-55'
                                : ''"
                        :disabled="!!existingSelection"
                        :aria-pressed="!selectedPaymentOrigin"
                        @click="selectPaymentOrigin(null)">
                        {{ t('pricing_block.accounting_pricing_payment_origin_all') }}
                    </button>
                    <button v-for="origin in paymentOriginOptions" :key="`values-${origin.token}`"
                        type="button"
                        class="rounded-full border border-sky-300 bg-white px-3 py-1 text-[12px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/35"
                        :class="selectedPaymentOrigin === origin.token
                            ? 'border-sky-700 bg-sky-700 text-white shadow-sm enabled:hover:bg-sky-700 disabled:cursor-default disabled:opacity-100'
                            : existingSelection || !bankPaymentOriginExclusive
                                ? 'cursor-not-allowed opacity-55'
                                : ''"
                        :disabled="!!existingSelection || !bankPaymentOriginExclusive"
                        :aria-pressed="selectedPaymentOrigin === origin.token"
                        @click="selectPaymentOrigin(origin.token)">
                        {{ origin.name }}
                    </button>
                </div>
                <p class="mt-1.5 text-[11px] leading-[1.35] text-slate-500">
                    {{ paymentOriginHint }}
                </p>
            </div>

            <div v-if="showsUndeclarePrevious" class="flex flex-col gap-2 rounded-lg border border-sky-300/45 bg-sky-50 px-3 py-2.5 sm:col-span-2">
                <label class="inline-flex items-center gap-2 text-[12px] text-sky-950"
                    :class="existingSelection ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'">
                    <input v-model="undeclarePrevious" type="checkbox" class="checkbox"
                        :disabled="!!existingSelection" />
                    <span>{{ t('pricing_block.accounting_pricing_undeclare_previous') }}</span>
                </label>
                <p class="mt-1 text-[11px] leading-[1.35] text-slate-500">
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
                            :clearable="false" append-to-body :calculate-position="placeDropdown" :disabled="!!existingSelection" />
                    </div>
                    <div>
                        <label
                            class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                            {{ t('pricing_block.accounting_pricing_undeclare_sign') }}
                        </label>
                        <v-select v-model="undeclareSign" :options="signOptions"
                            :reduce="(option) => option.token" label="name" class="block w-full"
                            :clearable="false" append-to-body :calculate-position="placeDropdown" :disabled="!!existingSelection" />
                    </div>
                    <p class="sm:col-span-2 text-[11px] leading-[1.35] text-slate-500">
                        {{ t('pricing_block.accounting_pricing_undeclare_declare_hint') }}
                    </p>
                </div>
                <label class="mt-3 inline-flex items-center gap-2 border-t pt-3 text-[12px] text-sky-950 border-sky-300/55"
                    :class="existingSelection ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'">
                    <input v-model="restorePreviousOnPayment" type="checkbox" class="checkbox"
                        :disabled="!!existingSelection" />
                    <span>{{ t('pricing_block.accounting_pricing_restore_previous_on_payment') }}</span>
                </label>
                <p class="mt-1 text-[11px] leading-[1.35] text-slate-500">
                    {{ t('pricing_block.accounting_pricing_restore_previous_on_payment_hint') }}
                </p>
            </div>

            <div v-if="selectedCategory === 'payment'" class="sm:col-span-2">
                <div class="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                    <label class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600 !mb-0">
                        {{ t('common.banks') }}
                        <span class="font-normal text-slate-400">({{ t('common.optional')
                            }})</span>
                        <span v-if="loadingBanks" class="ml-1">…</span>
                    </label>
                    <button type="button"
                        class="rounded px-1.5 text-[11px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/40 disabled:opacity-40"
                        :disabled="!banks.length || !!existingSelection" @click="selectAllBanks">
                        {{ t('common.select_all') }}
                    </button>
                </div>
                <v-select :model-value="selectedBanks" :options="banks" multiple class="block w-full"
                    :loading="loadingBanks" :disabled="loadingBanks || !!existingSelection"
                    @update:model-value="onBanksChange">
                    <template #no-options>
                        {{ t('common.no_records') }}
                    </template>
                </v-select>
            </div>

            <div v-if="selectedCategory === 'payment'" class="sm:col-span-2">
                <label
                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                    {{ t('pricing_block.accounting_pricing_counterpart') }}
                    <span class="font-normal text-slate-400">({{ t('common.optional') }})</span>
                </label>
                <v-select v-model="selectedCounterpartPricing"
                    :options="counterpartPricingSelectOptions" label="label" class="block w-full"
                    :loading="loadingCounterpartPricings" :clearable="true"
                    :disabled="loadingCounterpartPricings || !!existingSelection" append-to-body :calculate-position="placeDropdown">
                    <template #no-options>
                        {{ t('common.no_records') }}
                    </template>
                </v-select>
                <p class="mt-1 text-[11px] leading-[1.35] text-slate-500">
                    {{ t('pricing_block.accounting_pricing_counterpart_hint') }}
                </p>
            </div>
        </div>
    </section>
</template>
