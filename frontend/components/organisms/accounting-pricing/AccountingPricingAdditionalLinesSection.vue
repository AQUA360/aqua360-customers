<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';

const {
    activeAdditionalLines,
    additionalDeclareSummary,
    deactivateAdditionalLine,
    isEditing,
    loadingAdditionalLines,
    openAdditionalLinePanel,
    t,
} = useAccountingPricingContext();
</script>

<template>
    <section class="flex flex-col gap-3 border-b border-sky-300/45 px-4 py-3.5 last:border-b-0 [&>*]:!my-0">
        <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="min-w-0 space-y-1">
                <div class="flex items-center gap-2">
                    <h3 class="flex items-center gap-2 text-[0.8125rem] font-bold text-sky-950 [counter-increment:ap-sec] before:inline-flex before:size-[18px] before:flex-none before:items-center before:justify-center before:rounded-full before:bg-sky-300/45 before:text-[10px] before:font-bold before:text-sky-700 before:content-[counter(ap-sec)]">
                        {{ t('pricing_block.accounting_pricing_additional_lines_title') }}
                    </h3>
                </div>
                <p class="text-[11px] leading-[1.35] text-slate-500">
                    {{ t('pricing_block.accounting_pricing_additional_lines_hint') }}
                </p>
            </div>
            <button type="button"
                class="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-semibold transition disabled:cursor-not-allowed disabled:opacity-50 bg-sky-300/40 text-sky-700 enabled:hover:bg-sky-700 enabled:hover:text-white shrink-0 !py-1 !text-[11px]"
                :disabled="!isEditing || loadingAdditionalLines" @click="openAdditionalLinePanel()">
                <Icon name="fa6-solid:plus" class="size-3" />
                {{ t('pricing_block.accounting_pricing_additional_lines_add') }}
            </button>
        </div>

        <p v-if="!isEditing" class="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[12px] text-amber-800">
            {{ t('pricing_block.accounting_pricing_additional_lines_save_first') }}
        </p>

        <div v-else-if="loadingAdditionalLines" class="text-center text-[12px] text-slate-500">
            <Icon name="fa6-solid:spinner" class="mr-1.5 animate-spin" />
            {{ t('common.loading') }}
        </div>

        <ul v-else-if="activeAdditionalLines.length"
            class="divide-y overflow-hidden rounded-lg border bg-white border-sky-300/45">
            <li v-for="line in activeAdditionalLines" :key="line.id"
                class="flex items-start justify-between gap-3 px-3 py-2.5 transition-colors hover:bg-sky-50/40">
                <button type="button" class="min-w-0 flex-1 text-left"
                    @click="openAdditionalLinePanel(line)">
                    <p class="truncate text-[13px] font-bold text-sky-950">
                        {{ line.declared_as || line.name || '—' }}
                        <template v-if="line.declared_as_return">
                            · <span class="font-normal text-slate-500">{{ line.declared_as_return }}</span>
                        </template>
                    </p>
                    <p class="mt-0.5 font-mono text-[11px] tracking-wide text-slate-500">
                        {{ line.token || '—' }}
                        <template v-if="line.token_return"> · 
                            <span class="font-bold"> {{ line.token_return }} </span>
                        </template>
                        <template class="font-bold" v-if="line.accounting_concept">
                            · <span class="font-bold"> {{ line.accounting_concept.token }} </span>
                            {{ line.accounting_concept.name }}
                        </template>
                    </p>
                    <span v-if="line.is_negative"
                        class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-orange-50 text-orange-700 mt-1 mr-1">
                        {{ t('pricing_block.accounting_pricing_additional_line_is_negative') }}
                    </span>
                    <span v-if="line.accounting_cost_center"
                        class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-slate-100 text-slate-500 mt-1 mr-1">
                        {{ line.accounting_cost_center.token || '—' }}
                        · {{ line.accounting_cost_center.name || t('pricing_block.accounting_cost_center') }}
                    </span>
                    <span
                        class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-sky-300/50 text-sky-700 mt-1">
                        {{ additionalDeclareSummary(line.declare_as, line.declare_sign) }}
                        /
                        {{ additionalDeclareSummary(line.return_declare_as, line.return_sign) }}
                        /
                        {{
                            additionalDeclareSummary(
                                line.return_declare_as_payment ?? line.return_declare_as,
                                line.return_sign_payment ?? line.return_sign,
                            )
                        }}
                    </span>
                </button>
                <button type="button"
                    class="inline-flex shrink-0 items-center justify-center rounded-md border border-transparent p-1.5 text-slate-400 transition-colors hover:border-rose-200 hover:bg-rose-50 hover:text-rose-600"
                    :title="t('common.delete')" @click="deactivateAdditionalLine(line)">
                    <Icon name="fa6-solid:trash-can" class="size-3.5" />
                </button>
            </li>
        </ul>

        <p v-else class="text-[12px] text-slate-500">
            {{ t('pricing_block.accounting_pricing_additional_lines_empty') }}
        </p>
    </section>
</template>
