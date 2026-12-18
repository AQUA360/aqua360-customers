<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';
import AccountingPricingDeclareSettings from './AccountingPricingDeclareSettings.vue';
import AccountingPricingTokenReturn from './AccountingPricingTokenReturn.vue';
import AccountingPricingConceptTokenRules from './AccountingPricingConceptTokenRules.vue';
import AccountingPricingGroupingOptions from './AccountingPricingGroupingOptions.vue';

const {
    attemptedSave,
    declaredAs,
    declaredAsOnCounterpart,
    declaredAsReturn,
    existingSelection,
    name,
    t,
    token,
    useRegisterDate,
} = useAccountingPricingContext();
</script>

<template>
    <section class="flex flex-col gap-3 border-b border-sky-300/45 px-4 py-3.5 last:border-b-0 [&>*]:!my-0">
        <div class="flex items-center gap-2">
            <h3 class="flex items-center gap-2 text-[0.8125rem] font-bold text-sky-950 [counter-increment:ap-sec] before:inline-flex before:size-[18px] before:flex-none before:items-center before:justify-center before:rounded-full before:bg-sky-300/45 before:text-[10px] before:font-bold before:text-sky-700 before:content-[counter(ap-sec)]">
                {{ t('pricing_block.accounting_pricing_default_values') }}
            </h3>
        </div>
        <p class="mb-3 text-[11px] leading-[1.35] text-slate-500">
            {{ t('pricing_block.accounting_pricing_default_values_hint') }}
            {{ t('pricing_block.accounting_pricing_default_scope_hint') }}
        </p>

        <div v-if="existingSelection"
            class="mb-3 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-[12px] text-amber-800">
            {{ t('pricing_block.accounting_pricing_already_exists_will_not_save') }}
            <span v-if="existingSelection.token || existingSelection.name" class="font-medium">
                ({{ existingSelection.token }}
                <template v-if="existingSelection.tokenReturn"> · {{ existingSelection.tokenReturn
                    }}</template>
                {{ existingSelection.token && existingSelection.name ? ' · ' : '' }}
                {{ existingSelection.name }}
                <template v-if="existingSelection.declaredAs"> · {{ existingSelection.declaredAs
                    }}</template>)
            </span>
        </div>

        <div class="grid gap-3 sm:grid-cols-2">
            <div>
                <label
                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                    {{ t('common.identificator') }} / {{ t('common.code') }} *
                </label>
                <input v-model="token" type="text" class="input" :disabled="!!existingSelection"
                    :class="{ invalid: attemptedSave && !token?.trim() }" />
            </div>

            <div>
                <label
                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                    {{ t('common.name') }} *
                </label>
                <input v-model="name" type="text" class="input" :disabled="!!existingSelection"
                    :class="{ invalid: attemptedSave && !name?.trim() }" />
            </div>

            <div>
                <label
                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                    {{ t('pricing_block.accounting_pricing_declared_as') }}
                    <span class="font-normal text-slate-400">({{ t('common.optional')
                        }})</span>
                </label>
                <input v-model="declaredAs" type="text" class="input" :disabled="!!existingSelection"
                    :placeholder="t('pricing_block.accounting_pricing_declared_as')" />
                <p class="mt-1 text-[11px] leading-[1.35] text-slate-500">
                    {{ t('pricing_block.accounting_pricing_declared_as_hint') }}
                </p>
                <label
                    class="mt-2 inline-flex items-center gap-2 text-[12px] text-sky-950"
                    :class="existingSelection ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'">
                    <input v-model="declaredAsOnCounterpart" type="checkbox" class="checkbox"
                        :disabled="!!existingSelection" />
                    <span>{{ t('pricing_block.accounting_pricing_declared_as_on_counterpart') }}</span>
                </label>
                <p class="mt-1 text-[11px] leading-[1.35] text-slate-500">
                    {{ t('pricing_block.accounting_pricing_declared_as_on_counterpart_hint') }}
                </p>
                <label class="mt-2 inline-flex items-center gap-2 text-[12px] text-sky-950">
                    <input v-model="useRegisterDate" type="checkbox" class="checkbox" />
                    <span>{{ t('pricing_block.accounting_pricing_use_register_date') }}</span>
                </label>
                <p class="mt-1 text-[11px] leading-[1.35] text-slate-500">
                    {{ t('pricing_block.accounting_pricing_use_register_date_hint') }}
                </p>
            </div>

            <div>
                <label
                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                    {{ t('pricing_block.accounting_pricing_declared_as_return') }}
                    <span class="font-normal text-slate-400">({{ t('common.optional')
                        }})</span>
                </label>
                <input v-model="declaredAsReturn" type="text" class="input"
                    :disabled="!!existingSelection"
                    :placeholder="declaredAs || t('pricing_block.accounting_pricing_declared_as_return')" />
                <p class="mt-1 text-[11px] leading-[1.35] text-slate-500">
                    {{ t('pricing_block.accounting_pricing_declared_as_return_hint') }}
                </p>
            </div>

        </div>
    </section>

    <section class="flex flex-col gap-3 border-b border-sky-300/45 px-4 py-3.5 last:border-b-0 [&>*]:!my-0">
        <div class="flex items-center gap-2">
            <h3 class="flex items-center gap-2 text-[0.8125rem] font-bold text-sky-950 [counter-increment:ap-sec] before:inline-flex before:size-[18px] before:flex-none before:items-center before:justify-center before:rounded-full before:bg-sky-300/45 before:text-[10px] before:font-bold before:text-sky-700 before:content-[counter(ap-sec)]">
                {{ t('pricing_block.accounting_pricing_advanced_title') }}
            </h3>
        </div>
        <div class="grid gap-3 sm:grid-cols-2">
            <AccountingPricingDeclareSettings />

            <AccountingPricingTokenReturn />

            <AccountingPricingConceptTokenRules />

            <AccountingPricingGroupingOptions />
        </div>
    </section>
</template>
