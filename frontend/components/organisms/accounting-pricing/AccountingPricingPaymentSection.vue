<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';
import { placeDropdown } from '~/composables/accounting-pricing/accountingPricingUtils';

const {
    attemptedSave,
    bankPaymentOriginExclusive,
    counterpartPricingSelectOptions,
    existingSelection,
    ibanScopeHint,
    isEditing,
    isRestCatchAll,
    loadingCounterpartPricings,
    movementScopeHint,
    onPaymentTypesChange,
    paymentCategoryHint,
    paymentCategoryOptions,
    paymentOriginHint,
    paymentOriginOptions,
    paymentTypes,
    selectAllPaymentTypes,
    selectPaymentCategory,
    selectPaymentOrigin,
    selectedCounterpartPricing,
    selectedForeignIban,
    selectedIncomingPayments,
    selectedNationalIban,
    selectedOutgoingPayments,
    selectedPaymentCategory,
    selectedPaymentOrigin,
    selectedPaymentTypes,
    showsBankPaymentOrigin,
    showsIbanPaymentScope,
    t,
} = useAccountingPricingContext();
</script>

<template>
    <section class="flex flex-col gap-3 border-b border-sky-300/45 px-4 py-3.5 last:border-b-0 [&>*]:!my-0">
        <div class="flex flex-col gap-2">
            <div class="flex items-center gap-2">
                <h3 class="flex items-center gap-2 text-[0.8125rem] font-bold text-sky-950 [counter-increment:ap-sec] before:inline-flex before:size-[18px] before:flex-none before:items-center before:justify-center before:rounded-full before:bg-sky-300/45 before:text-[10px] before:font-bold before:text-sky-700 before:content-[counter(ap-sec)]">{{ t('pricing_block.accounting_pricing_payment_category') }}</h3>
            </div>
            <div class="flex flex-wrap gap-1.5" :class="{ 'rounded-lg border border-red-300 p-1.5': attemptedSave && !selectedPaymentCategory }">
                <button v-for="paymentCategory in paymentCategoryOptions" :key="paymentCategory.token"
                    type="button"
                    class="rounded-full border border-sky-300 bg-white px-3 py-1 text-[12px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/35"
                    :class="selectedPaymentCategory === paymentCategory.token
                        ? 'border-sky-700 bg-sky-700 text-white shadow-sm enabled:hover:bg-sky-700 disabled:cursor-default disabled:opacity-100'
                        : isEditing
                            ? 'cursor-not-allowed opacity-55'
                            : ''
                        " :disabled="isEditing"
                    :aria-pressed="selectedPaymentCategory === paymentCategory.token"
                    @click="selectPaymentCategory(paymentCategory.token)">
                    {{ paymentCategory.name }}
                </button>
            </div>
            <p class="mt-2 text-[11px] leading-[1.35] text-slate-500">
                {{ paymentCategoryHint }}
            </p>
        </div>

        <div class="mb-3 flex items-center justify-between gap-2">
            <div class="flex items-center gap-2">
                <h3 class="flex items-center gap-2 text-[0.8125rem] font-bold text-sky-950 [counter-increment:ap-sec] before:inline-flex before:size-[18px] before:flex-none before:items-center before:justify-center before:rounded-full before:bg-sky-300/45 before:text-[10px] before:font-bold before:text-sky-700 before:content-[counter(ap-sec)]">
                    {{ t('payment_types') }}
                    <span v-if="!isRestCatchAll">*</span>
                    <span v-else class="font-normal text-slate-400">
                        ({{ t('common.optional') }})
                    </span>
                </h3>
            </div>
            <button type="button"
                class="rounded px-1.5 text-[11px] font-semibold text-sky-700 transition enabled:hover:bg-sky-300/40 disabled:opacity-40"
                :disabled="!paymentTypes.length" @click="selectAllPaymentTypes">
                {{ t('common.select_all') }}
            </button>
        </div>
        <!-- <p v-if="isRestCatchAll" class="mb-2 text-[11px] leading-[1.35] text-slate-500">
            {{ t('pricing_block.accounting_pricing_rest_relations_optional_hint') }}
        </p> -->
        <v-select :model-value="selectedPaymentTypes" :options="paymentTypes" multiple append-to-body :calculate-position="placeDropdown"
            class="block w-full"
            :class="{ invalid: attemptedSave && !isRestCatchAll && !selectedPaymentTypes.length }"
            @update:model-value="onPaymentTypesChange">
            <template #no-options>
                {{ t('common.no_records') }}
            </template>
        </v-select>

        <div v-if="showsIbanPaymentScope" class="flex flex-col gap-2 rounded-lg border border-sky-300/45 bg-sky-50 px-3 py-2.5 mt-4">
            <div>
                <p class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                    IBAN
                </p>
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
                <p class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                    {{ t('payments') }}
                </p>
                <div class="flex flex-wrap gap-4">
                    <label
                        class="inline-flex items-center gap-2 text-[12px] text-sky-950">
                        <input v-model="selectedOutgoingPayments" type="checkbox" class="checkbox" />
                        <span>{{ t('pricing_block.accounting_pricing_outgoing_payments') }}</span>
                    </label>
                    <label
                        class="inline-flex items-center gap-2 text-[12px] text-sky-950">
                        <input v-model="selectedIncomingPayments" type="checkbox" class="checkbox" />
                        <span>{{ t('pricing_block.accounting_pricing_incoming_payments') }}</span>
                    </label>
                </div>
                <p class="mt-1.5 text-[11px] leading-[1.35] text-slate-500">
                    {{ movementScopeHint }}
                </p>
            </div>
        </div>

        <div v-if="showsBankPaymentOrigin" class="flex flex-col gap-2 rounded-lg border border-sky-300/45 bg-sky-50 px-3 py-2.5 mt-4">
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
                <button v-for="origin in paymentOriginOptions" :key="origin.token" type="button"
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

        <div class="mt-4">
            <label
                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                {{ t('pricing_block.accounting_pricing_counterpart') }}
                <span class="font-normal text-slate-400">({{ t('common.optional') }})</span>
            </label>
            <v-select v-model="selectedCounterpartPricing"
                :options="counterpartPricingSelectOptions" label="label" class="block w-full"
                :loading="loadingCounterpartPricings" :clearable="true"
                :disabled="loadingCounterpartPricings" append-to-body :calculate-position="placeDropdown">
                <template #no-options>
                    {{ t('common.no_records') }}
                </template>
            </v-select>
            <p class="mt-1.5 text-[11px] leading-[1.35] text-slate-500">
                {{ t('pricing_block.accounting_pricing_counterpart_hint') }}
            </p>
        </div>
    </section>
</template>
