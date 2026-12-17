<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';
import { placeDropdown } from '~/composables/accounting-pricing/accountingPricingUtils';

const {
    addConceptTokenRule,
    conceptRuleFieldOptions,
    conceptRuleOpOptionsFor,
    conceptTokenRules,
    conceptTokenRulesSummaryChips,
    existingSelection,
    moveConceptTokenRule,
    onConceptRuleFieldChange,
    removeConceptTokenRule,
    t,
} = useAccountingPricingContext();
</script>

<template>
    <details class="group/rules sm:col-span-2 overflow-hidden rounded-lg border border-sky-300/45 bg-white transition-shadow open:border-sky-300 open:shadow-sm">
        <summary
            class="flex cursor-pointer list-none items-start justify-between gap-3 bg-sky-50 px-3 py-2 transition-colors hover:bg-sky-300/25 [&::-webkit-details-marker]:hidden">
            <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2">
                    <span
                        class="inline-flex size-5 items-center justify-center rounded-md bg-sky-700/10 font-mono text-[11px] font-bold text-sky-700">
                        ?
                    </span>
                    <span class="text-[12px] font-bold text-sky-950">
                        {{ t('pricing_block.accounting_pricing_concept_token_rules') }}
                    </span>
                    <span
                        class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-slate-50 text-slate-400 ring-1 ring-inset ring-slate-200">
                        {{ t('common.optional') }}
                    </span>
                </div>
                <div class="mt-2 flex flex-wrap gap-1.5">
                    <template v-if="conceptTokenRulesSummaryChips.length">
                        <span v-for="chip in conceptTokenRulesSummaryChips" :key="chip.key"
                            class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-white text-sky-700 ring-1 ring-inset ring-sky-300 [&>span:first-child]:text-slate-400">
                            <span class="text-slate-400">{{ chip.label }}</span>
                            <span v-if="chip.value"
                                class="truncate font-mono">{{ chip.value }}</span>
                        </span>
                    </template>
                    <span v-else
                        class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-slate-50 text-slate-400 ring-1 ring-inset ring-slate-200">
                        {{ t('pricing_block.accounting_pricing_concept_token_rules_empty') }}
                    </span>
                </div>
            </div>
            <Icon name="fa6-solid:chevron-down"
                class="mt-0.5 size-3.5 shrink-0 text-slate-400 transition-transform duration-200 group-open/rules:rotate-180" />
        </summary>

        <div class="flex flex-col gap-3 border-t border-sky-300/45 p-3">
            <p class="text-[11px] leading-[1.35] text-slate-500">
                {{ t('pricing_block.accounting_pricing_concept_token_rules_hint') }}
            </p>

            <div v-if="!conceptTokenRules.length"
                class="rounded-md border border-dashed border-slate-200 px-3 py-4 text-center text-[11px] text-slate-400">
                {{ t('pricing_block.accounting_pricing_concept_token_rules_empty') }}
            </div>

            <div v-for="(rule, index) in conceptTokenRules" :key="`concept-rule-${index}`"
                class="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 flex flex-col gap-2">
                <div class="flex items-center justify-between gap-2">
                    <span class="text-[11px] font-semibold text-slate-500">
                        {{ t('pricing_block.accounting_pricing_concept_token_rule') }}
                        {{ index + 1 }}
                    </span>
                    <div class="flex items-center gap-1">
                        <button type="button"
                            class="rounded px-2 py-0.5 text-[11px] font-semibold text-slate-500 hover:bg-white disabled:opacity-40"
                            :disabled="!!existingSelection || index === 0"
                            @click="moveConceptTokenRule(index, -1)">
                            ↑
                        </button>
                        <button type="button"
                            class="rounded px-2 py-0.5 text-[11px] font-semibold text-slate-500 hover:bg-white disabled:opacity-40"
                            :disabled="!!existingSelection || index === conceptTokenRules.length - 1"
                            @click="moveConceptTokenRule(index, 1)">
                            ↓
                        </button>
                        <button type="button"
                            class="rounded px-2 py-0.5 text-[11px] font-semibold text-rose-600 hover:bg-rose-50 disabled:opacity-40"
                            :disabled="!!existingSelection"
                            @click="removeConceptTokenRule(index)">
                            {{ t('common.delete') }}
                        </button>
                    </div>
                </div>
                <div class="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                    <div>
                        <label
                            class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                            {{ t('pricing_block.accounting_pricing_concept_rule_field') }}
                        </label>
                        <v-select v-model="rule.field" :options="conceptRuleFieldOptions"
                            :reduce="(option) => option.token" label="name"
                            class="block w-full" :clearable="false" append-to-body :calculate-position="placeDropdown"
                            :disabled="!!existingSelection"
                            @update:model-value="onConceptRuleFieldChange(rule)" />
                    </div>
                    <div>
                        <label
                            class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                            {{ t('pricing_block.accounting_pricing_concept_rule_op') }}
                        </label>
                        <v-select v-model="rule.op"
                            :options="conceptRuleOpOptionsFor(rule.field)"
                            :reduce="(option) => option.token" label="name"
                            class="block w-full" :clearable="false" append-to-body :calculate-position="placeDropdown"
                            :disabled="!!existingSelection" />
                    </div>
                    <div>
                        <label
                            class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                            {{ t('pricing_block.accounting_pricing_concept_rule_value') }}
                        </label>
                        <input v-model="rule.value" type="text" class="input"
                            :disabled="!!existingSelection"
                            :placeholder="t('pricing_block.accounting_pricing_concept_rule_value')" />
                    </div>
                    <div>
                        <label
                            class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                            {{ t('pricing_block.accounting_pricing_concept_rule_concept_token') }}
                        </label>
                        <input v-model="rule.concept_token" type="text" class="input font-mono"
                            :disabled="!!existingSelection"
                            :placeholder="t('pricing_block.accounting_pricing_concept_rule_concept_token')" />
                    </div>
                </div>
                <label class="inline-flex items-center gap-2 text-[12px] text-sky-950"
                    :class="existingSelection ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'">
                    <input v-model="rule.apply_to_return" type="checkbox" class="checkbox"
                        :disabled="!!existingSelection" />
                    <span>{{ t('pricing_block.accounting_pricing_concept_rule_apply_to_return') }}</span>
                </label>
            </div>

            <button type="button"
                class="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-semibold transition disabled:cursor-not-allowed disabled:opacity-50 bg-sky-300/40 text-sky-700 enabled:hover:bg-sky-700 enabled:hover:text-white !py-1 !text-[11px] self-start"
                :disabled="!!existingSelection"
                @click="addConceptTokenRule">
                <Icon name="fa6-solid:plus" class="size-3" />
                {{ t('pricing_block.accounting_pricing_concept_token_rules_add') }}
            </button>
        </div>
    </details>
</template>
