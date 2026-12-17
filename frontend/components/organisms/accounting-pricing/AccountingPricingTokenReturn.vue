<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';

const {
    existingSelection,
    t,
    tokenReturn,
    tokenReturnInvoice,
    tokenReturnLineitem,
    tokenReturnPayment,
    tokenReturnSummaryChips,
} = useAccountingPricingContext();
</script>

<template>
    <details class="group/token sm:col-span-2 overflow-hidden rounded-lg border border-sky-300/45 bg-white transition-shadow open:border-sky-300 open:shadow-sm">
        <summary
            class="flex cursor-pointer list-none items-start justify-between gap-3 bg-sky-50 px-3 py-2 transition-colors hover:bg-sky-300/25 [&::-webkit-details-marker]:hidden">
            <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2">
                    <span
                        class="inline-flex size-5 items-center justify-center rounded-md bg-sky-700/10 font-mono text-[11px] font-bold text-sky-700">
                        #
                    </span>
                    <span class="text-[12px] font-bold text-sky-950">
                        {{ t('pricing_block.accounting_pricing_token_return') }}
                    </span>
                    <span
                        class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-slate-50 text-slate-400 ring-1 ring-inset ring-slate-200">
                        {{ t('common.optional') }}
                    </span>
                </div>
                <div class="mt-2 flex flex-wrap gap-1.5">
                    <template v-if="tokenReturnSummaryChips.length">
                        <span v-for="chip in tokenReturnSummaryChips" :key="chip.key"
                            class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-white text-sky-700 ring-1 ring-inset ring-sky-300 [&>span:first-child]:text-slate-400">
                            <span class="text-slate-400">{{ chip.label }}</span>
                            <span class="truncate font-mono">{{ chip.value }}</span>
                        </span>
                    </template>
                    <span v-else
                        class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-slate-50 text-slate-400 ring-1 ring-inset ring-slate-200">
                        {{ t('pricing_block.accounting_pricing_token_return_empty') }}
                    </span>
                </div>
            </div>
            <Icon name="fa6-solid:chevron-down"
                class="mt-0.5 size-3.5 shrink-0 text-slate-400 transition-transform duration-200 group-open/token:rotate-180" />
        </summary>

        <div class="flex flex-col gap-3 border-t border-sky-300/45 p-3">
            <p class="text-[11px] leading-[1.35] text-slate-500">
                {{ t('pricing_block.accounting_pricing_token_return_by_category_hint') }}
            </p>
            <div class="grid gap-3 sm:grid-cols-2">
                <div>
                    <label
                        class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                        {{ t('pricing_block.accounting_pricing_token_return_default') }}
                    </label>
                    <input v-model="tokenReturn" type="text" class="input"
                        :disabled="!!existingSelection"
                        :placeholder="t('pricing_block.accounting_pricing_token_return_default')" />
                </div>
                <div>
                    <label
                        class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                        {{ t('invoice') }}
                    </label>
                    <input v-model="tokenReturnInvoice" type="text" class="input"
                        :disabled="!!existingSelection"
                        :placeholder="tokenReturn || t('pricing_block.accounting_pricing_token_return_default')" />
                </div>
                <div>
                    <label
                        class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                        {{ t('payments') }}
                    </label>
                    <input v-model="tokenReturnPayment" type="text" class="input"
                        :disabled="!!existingSelection"
                        :placeholder="tokenReturn || t('pricing_block.accounting_pricing_token_return_default')" />
                </div>
                <div>
                    <label
                        class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                        {{ t('pricing_block.line_items') }}
                    </label>
                    <input v-model="tokenReturnLineitem" type="text" class="input"
                        :disabled="!!existingSelection"
                        :placeholder="tokenReturn || t('pricing_block.accounting_pricing_token_return_default')" />
                </div>
            </div>
        </div>
    </details>
</template>
