<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';
import { placeDropdown } from '~/composables/accounting-pricing/accountingPricingUtils';

const {
    attemptedSave,
    costCenters,
    declaredAs,
    groupValues,
    loadingCostCenters,
    name,
    selectedCostCenter,
    setAssignmentCostCenter,
    setAssignmentDeclaredAs,
    setAssignmentGroupValues,
    setAssignmentName,
    setAssignmentToken,
    setAssignmentTokenReturn,
    setAssignmentUseDefault,
    showsCostCenter,
    t,
    token,
    tokenReturn,
    valueAssignmentGroups,
} = useAccountingPricingContext();
</script>

<template>
    <section class="flex flex-col gap-3 border-b border-sky-300/45 px-4 py-3.5 last:border-b-0 [&>*]:!my-0">
        <div class="flex items-center gap-2">
            <h3 class="flex items-center gap-2 text-[0.8125rem] font-bold text-sky-950 [counter-increment:ap-sec] before:inline-flex before:size-[18px] before:flex-none before:items-center before:justify-center before:rounded-full before:bg-sky-300/45 before:text-[10px] before:font-bold before:text-sky-700 before:content-[counter(ap-sec)]">
                {{ t('pricing_block.accounting_pricing_assign_values_title') }}
            </h3>
        </div>
        <p class="text-[11px] leading-[1.35] text-slate-500 -mt-1">
            {{ t('pricing_block.accounting_pricing_assign_values_hint') }}
        </p>

        <div class="flex flex-col gap-2">
            <details v-for="group in valueAssignmentGroups" :key="group.kind"
                class="group/details overflow-hidden rounded-lg border border-sky-300/45 bg-white transition-shadow open:border-sky-300 open:shadow-sm"
                v-bind="attemptedSave && group.summary.isEmpty > 0 ? { open: true } : {}">
                <summary
                    class="flex cursor-pointer list-none items-start justify-between gap-3 bg-sky-50 px-3 py-2 transition-colors hover:bg-sky-300/25 [&::-webkit-details-marker]:hidden !items-center">
                    <div class="min-w-0 flex-1">
                        <div class="flex flex-wrap items-center gap-2">
                            <span class="text-[12px] font-bold text-sky-950">
                                {{ group.title }}
                            </span>
                            <span class="font-mono text-[10px] tracking-wider text-slate-400">
                                {{ String(group.summary.total).padStart(2, '0') }}
                            </span>
                        </div>
                        <div class="mt-1 flex flex-wrap gap-1">
                            <span
                                class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-amber-50 text-amber-700">
                                {{ t('pricing_block.accounting_pricing_group_keeping_default', {
                                    count: group.summary.keepingDefault,
                                }) }}
                            </span>
                            <span
                                class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-slate-100 text-slate-500" :class="{ 'ap-badge--accent': group.summary.hasCustom }">
                                {{ t('pricing_block.accounting_pricing_group_has_custom', {
                                    count: group.summary.hasCustom,
                                }) }}
                            </span>
                            <span
                                class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-slate-100 text-slate-500" :class="{ 'ap-badge--alert': group.summary.isEmpty }">
                                {{ t('pricing_block.accounting_pricing_group_is_empty', {
                                    count: group.summary.isEmpty,
                                }) }}
                            </span>
                            <span v-if="group.summary.alreadyExists"
                                class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-amber-50 text-amber-700">
                                {{ t('pricing_block.accounting_pricing_group_already_exists', {
                                    count: group.summary.alreadyExists,
                                }) }}
                            </span>
                        </div>
                    </div>
                    <Icon name="fa6-solid:chevron-down"
                        class="size-3 shrink-0 text-slate-400 transition-transform group-open/details:rotate-180" />
                </summary>

                <ul class="max-h-[50vh] divide-y overflow-y-auto border-t border-sky-300/50">
                    <li v-for="(row, rowIndex) in group.rows" :key="row.key"
                        class="flex items-stretch border-sky-300/40 transition-colors hover:bg-sky-50/40"
                        :class="{ 'bg-amber-50/40': row.alreadyExists }">
                        <div class="flex w-8 shrink-0 items-start justify-center border-r px-1 py-2.5 border-sky-300/40 bg-sky-50">
                            <span class="mt-0.5 font-mono text-[10px] text-slate-400">
                                {{ String(rowIndex + 1).padStart(2, '0') }}
                            </span>
                        </div>
                        <div class="min-w-0 flex-1 px-3 py-2">
                            <div class="mb-1.5 min-w-0">
                                <div class="flex flex-wrap items-center gap-1.5">
                                    <p class="truncate text-[13px] font-bold text-sky-950">
                                        {{ row.label }}
                                    </p>
                                    <span v-if="row.alreadyExists"
                                        class="inline-flex max-w-full items-center gap-1 rounded-full px-2 py-px text-[10px] font-semibold bg-amber-50 text-amber-700">
                                        {{ t('pricing_block.accounting_pricing_already_exists_tag') }}
                                    </span>
                                </div>
                                <p v-if="row.hint" class="mt-0.5 text-[11px] text-slate-500">
                                    {{ row.hint }}
                                </p>
                                <p v-if="row.alreadyExists" class="mt-1 text-[11px] text-amber-700">
                                    {{
                                        t('pricing_block.accounting_pricing_already_exists_will_not_save')
                                    }}
                                    <template v-if="row.existing?.token || row.existing?.name">
                                        · {{ row.existing.token }}{{ row.existing.token &&
                                            row.existing.name
                                            ? ' · ' : '' }}{{ row.existing.name }}
                                    </template>
                                </p>
                            </div>

                            <div class="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center">
                                <label
                                    class="inline-flex shrink-0 items-center gap-1.5 text-[11px] text-slate-600"
                                    :class="row.alreadyExists ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'">
                                    <input type="checkbox" class="checkbox"
                                        :checked="row.alreadyExists ? true : row.useDefault"
                                        :disabled="row.alreadyExists"
                                        @change="setAssignmentUseDefault(row.key, $event.target.checked)" />
                                    <span>{{ t('pricing_block.accounting_pricing_use_default_values')
                                        }}</span>
                                </label>

                                <input type="text" class="input w-full sm:w-24"
                                    :disabled="row.alreadyExists || row.useDefault"
                                    :placeholder="token || t('common.code')" :value="row.alreadyExists
                                        ? (row.existing?.token || '')
                                        : (row.useDefault ? token : row.customToken)" :class="{
                                            invalid:
                                                attemptedSave &&
                                                !row.alreadyExists &&
                                                !row.useDefault &&
                                                !(row.customToken || '').trim(),
                                        }" @input="setAssignmentToken(row.key, $event.target.value)" />

                                <input type="text" class="input w-full sm:w-28"
                                    :disabled="row.alreadyExists || row.useDefault"
                                    :title="t('pricing_block.accounting_pricing_token_return_hint')"
                                    :placeholder="tokenReturn || t('pricing_block.accounting_pricing_token_return')"
                                    :value="row.alreadyExists
                                        ? (row.existing?.tokenReturn || '')
                                        : (row.useDefault ? tokenReturn : row.customTokenReturn)"
                                    @input="setAssignmentTokenReturn(row.key, $event.target.value)" />

                                <input type="text" class="input w-full sm:flex-1 sm:min-w-[8rem]"
                                    :disabled="row.alreadyExists || row.useDefault"
                                    :placeholder="name || t('common.name')" :value="row.alreadyExists
                                        ? (row.existing?.name || '')
                                        : (row.useDefault ? name : row.customName)" :class="{
                                            invalid:
                                                attemptedSave &&
                                                !row.alreadyExists &&
                                                !row.useDefault &&
                                                !(row.customName || '').trim(),
                                        }" @input="setAssignmentName(row.key, $event.target.value)" />

                                <input type="text" class="input w-full sm:flex-1 sm:min-w-[8rem]"
                                    :disabled="row.alreadyExists || row.useDefault"
                                    :title="t('pricing_block.accounting_pricing_declared_as_hint')"
                                    :placeholder="declaredAs || t('pricing_block.accounting_pricing_declared_as')"
                                    :value="row.alreadyExists
                                        ? (row.existing?.declaredAs || '')
                                        : (row.useDefault ? declaredAs : row.customDeclaredAs)"
                                    @input="setAssignmentDeclaredAs(row.key, $event.target.value)" />

                                <v-select v-if="showsCostCenter"
                                    class="block w-full sm:min-w-[12rem] sm:flex-1" :model-value="row.alreadyExists
                                        ? null
                                        : (row.useDefault ? selectedCostCenter : row.customCostCenter)"
                                    :options="costCenters" :clearable="true" append-to-body :calculate-position="placeDropdown"
                                    :disabled="row.alreadyExists || row.useDefault || loadingCostCenters"
                                    :placeholder="t('pricing_block.accounting_cost_center')"
                                    @update:model-value="setAssignmentCostCenter(row.key, $event)">
                                    <template #no-options>
                                        {{ t('common.no_records') }}
                                    </template>
                                </v-select>

                                <label
                                    class="inline-flex shrink-0 items-center gap-1.5 text-[11px] text-slate-600"
                                    :class="row.alreadyExists || row.useDefault ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'">
                                    <input type="checkbox" class="checkbox" :checked="row.alreadyExists
                                        ? true
                                        : (row.useDefault ? groupValues : row.customGroupValues)"
                                        :disabled="row.alreadyExists || row.useDefault"
                                        @change="setAssignmentGroupValues(row.key, $event.target.checked)" />
                                    <span>{{ t('pricing_block.accounting_pricing_group_values')
                                    }}</span>
                                </label>
                            </div>
                        </div>
                    </li>
                </ul>
            </details>
        </div>
    </section>
</template>
