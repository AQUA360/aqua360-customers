<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';
import { placeDropdown } from '~/composables/accounting-pricing/accountingPricingUtils';

const {
    declareAs,
    declareAsOptions,
    declareSettingsSummaryChips,
    declareSign,
    existingSelection,
    optionalDeclareAsOptions,
    optionalSignOptions,
    returnCategoryOverrideCount,
    returnDeclareAs,
    returnDeclareAsInvoice,
    returnDeclareAsLineitem,
    returnDeclareAsPayment,
    returnSign,
    returnSignInvoice,
    returnSignLineitem,
    returnSignPayment,
    signOptions,
    t,
} = useAccountingPricingContext();
</script>

<template>
    <details class="group/declare sm:col-span-2 overflow-hidden rounded-lg border border-sky-300/45 bg-white transition-shadow open:border-sky-300 open:shadow-sm">
        <summary
            class="flex cursor-pointer list-none items-start justify-between gap-3 bg-sky-50 px-3 py-2 transition-colors hover:bg-sky-300/25 [&::-webkit-details-marker]:hidden">
            <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2">
                    <span
                        class="inline-flex size-5 items-center justify-center rounded-md bg-sky-700/10 font-mono text-[11px] font-bold text-sky-700">
                        ±
                    </span>
                    <span class="text-[12px] font-bold text-sky-950">
                        {{ t('pricing_block.accounting_pricing_declare_settings') }}
                    </span>
                </div>
                <div class="mt-2 flex flex-wrap gap-1.5">
                    <span v-for="chip in declareSettingsSummaryChips" :key="chip.key"
                        class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-white text-sky-700 ring-1 ring-inset ring-sky-300 [&>span:first-child]:text-slate-400">
                        <span class="text-slate-400">{{ chip.label }}</span>
                        <span class="truncate font-mono">{{ chip.value }}</span>
                    </span>
                    <span v-if="returnCategoryOverrideCount"
                        class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-amber-50 text-amber-700">
                        {{ t('pricing_block.accounting_pricing_return_overrides_count', {
                            count: returnCategoryOverrideCount,
                        }) }}
                    </span>
                </div>
            </div>
            <Icon name="fa6-solid:chevron-down"
                class="mt-0.5 size-3.5 shrink-0 text-slate-400 transition-transform duration-200 group-open/declare:rotate-180" />
        </summary>

        <div class="flex flex-col gap-3 border-t border-sky-300/45 p-3">
            <p class="text-[11px] leading-[1.35] text-slate-500">
                {{ t('pricing_block.accounting_pricing_declare_settings_hint') }}
            </p>

            <div class="grid gap-3 sm:grid-cols-2">
                <div class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2">
                    <p class="mb-2 text-[11px] font-bold text-sky-950">
                        {{ t('pricing_block.accounting_pricing_value_section') }}
                    </p>
                    <div class="space-y-2.5">
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('pricing_block.accounting_pricing_value_declare_as') }}
                            </label>
                            <v-select v-model="declareAs" :options="declareAsOptions"
                                :reduce="(option) => option.token" label="name"
                                class="block w-full" :clearable="false" append-to-body :calculate-position="placeDropdown"
                                :disabled="!!existingSelection" />
                        </div>
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('pricing_block.accounting_pricing_value_sign') }}
                            </label>
                            <v-select v-model="declareSign" :options="signOptions"
                                :reduce="(option) => option.token" label="name"
                                class="block w-full" :clearable="false" append-to-body :calculate-position="placeDropdown"
                                :disabled="!!existingSelection" />
                        </div>
                    </div>
                </div>

                <div class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2">
                    <p class="mb-2 text-[11px] font-bold text-sky-950">
                        {{ t('pricing_block.accounting_pricing_return_section') }}
                    </p>
                    <div class="space-y-2.5">
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('pricing_block.accounting_pricing_return_declare_as') }}
                            </label>
                            <v-select v-model="returnDeclareAs" :options="declareAsOptions"
                                :reduce="(option) => option.token" label="name"
                                class="block w-full" :clearable="false" append-to-body :calculate-position="placeDropdown"
                                :disabled="!!existingSelection" />
                        </div>
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('pricing_block.accounting_pricing_return_sign') }}
                            </label>
                            <v-select v-model="returnSign" :options="signOptions"
                                :reduce="(option) => option.token" label="name"
                                class="block w-full" :clearable="false" append-to-body :calculate-position="placeDropdown"
                                :disabled="!!existingSelection" />
                        </div>
                    </div>
                </div>
            </div>

            <details class="group/cat overflow-hidden rounded-lg border border-sky-300/45 bg-white transition-shadow open:border-sky-300 open:shadow-sm">
                <summary
                    class="flex cursor-pointer list-none items-start justify-between gap-3 bg-sky-50 px-3 py-2 transition-colors hover:bg-sky-300/25 [&::-webkit-details-marker]:hidden !items-center">
                    <div class="min-w-0">
                        <p class="text-[12px] font-semibold text-sky-950">
                            {{ t('pricing_block.accounting_pricing_return_by_category') }}
                        </p>
                        <p class="mt-0.5 text-[11px] leading-[1.35] text-slate-500">
                            {{
                                returnCategoryOverrideCount
                                    ? t('pricing_block.accounting_pricing_return_overrides_count', {
                                        count: returnCategoryOverrideCount,
                                    })
                                    : t('pricing_block.accounting_pricing_return_by_category_hint')
                            }}
                        </p>
                    </div>
                    <Icon name="fa6-solid:chevron-down"
                        class="size-3 shrink-0 text-slate-400 transition-transform duration-200 group-open/cat:rotate-180" />
                </summary>
                <div class="flex flex-col gap-3 border-t border-sky-300/45 p-3">
                    <div class="grid gap-3 sm:grid-cols-2">
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('invoice') }} · {{ t('pricing_block.movement_declare_as') }}
                            </label>
                            <v-select v-model="returnDeclareAsInvoice"
                                :options="optionalDeclareAsOptions"
                                :reduce="(option) => option.token" label="name"
                                class="block w-full" :clearable="false" append-to-body :calculate-position="placeDropdown"
                                :disabled="!!existingSelection" />
                        </div>
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('invoice') }} · {{ t('pricing_block.movement_sign') }}
                            </label>
                            <v-select v-model="returnSignInvoice" :options="optionalSignOptions"
                                :reduce="(option) => option.token" label="name"
                                class="block w-full" :clearable="false" append-to-body :calculate-position="placeDropdown"
                                :disabled="!!existingSelection" />
                        </div>
                    </div>
                    <div class="grid gap-3 sm:grid-cols-2">
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('payments') }} · {{ t('pricing_block.movement_declare_as') }}
                            </label>
                            <v-select v-model="returnDeclareAsPayment"
                                :options="optionalDeclareAsOptions"
                                :reduce="(option) => option.token" label="name"
                                class="block w-full" :clearable="false" append-to-body :calculate-position="placeDropdown"
                                :disabled="!!existingSelection" />
                        </div>
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('payments') }} · {{ t('pricing_block.movement_sign') }}
                            </label>
                            <v-select v-model="returnSignPayment" :options="optionalSignOptions"
                                :reduce="(option) => option.token" label="name"
                                class="block w-full" :clearable="false" append-to-body :calculate-position="placeDropdown"
                                :disabled="!!existingSelection" />
                        </div>
                    </div>
                    <div class="grid gap-3 sm:grid-cols-2">
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('pricing_block.line_items') }} ·
                                {{ t('pricing_block.movement_declare_as') }}
                            </label>
                            <v-select v-model="returnDeclareAsLineitem"
                                :options="optionalDeclareAsOptions"
                                :reduce="(option) => option.token" label="name"
                                class="block w-full" :clearable="false" append-to-body :calculate-position="placeDropdown"
                                :disabled="!!existingSelection" />
                        </div>
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('pricing_block.line_items') }} ·
                                {{ t('pricing_block.movement_sign') }}
                            </label>
                            <v-select v-model="returnSignLineitem" :options="optionalSignOptions"
                                :reduce="(option) => option.token" label="name"
                                class="block w-full" :clearable="false" append-to-body :calculate-position="placeDropdown"
                                :disabled="!!existingSelection" />
                        </div>
                    </div>
                </div>
            </details>
        </div>
    </details>
</template>
