<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';
import { AP_FIELD_THEME, placeDropdown } from '~/composables/accounting-pricing/accountingPricingUtils';

const {
    additionalDeclareAsOptions,
    additionalLineAttemptedSave,
    additionalLineConceptOptions,
    additionalLineForm,
    closeAdditionalLinePanel,
    costCenters,
    loadingAdditionalLineConcepts,
    loadingCostCenters,
    saveAdditionalLine,
    savingAdditionalLine,
    showAdditionalLinePanel,
    signOptions,
    t,
} = useAccountingPricingContext();
</script>

<template>
    <Teleport to="body">
        <div v-if="showAdditionalLinePanel"
            class="fixed inset-0 z-[10000] flex items-center justify-center bg-slate-900/50 p-4 backdrop-blur-[2px]"
            :class="AP_FIELD_THEME" @click.self="closeAdditionalLinePanel">
            <div class="w-full max-w-lg max-h-[calc(100vh-2rem)] overflow-y-auto rounded-xl border bg-white shadow-2xl border-sky-300" @click.stop>
                <div class="flex items-center justify-between border-b px-4 py-2.5 border-sky-300/45 bg-sky-50">
                    <h3 class="flex items-center gap-2 text-[0.8125rem] font-bold text-sky-950 before:h-3.5 before:w-[3px] before:rounded-sm before:bg-sky-700 before:content-['']">
                        {{
                            additionalLineForm.id
                                ? t('pricing_block.accounting_pricing_additional_lines_edit')
                                : t('pricing_block.accounting_pricing_additional_lines_add')
                        }}
                    </h3>
                    <button type="button"
                        class="rounded-md p-1 text-slate-400 transition-colors hover:bg-white hover:text-sky-950"
                        @click="closeAdditionalLinePanel">
                        <Icon name="fa6-solid:xmark" class="size-4" />
                    </button>
                </div>

                <div class="px-4 py-3">
                    <div class="grid gap-x-3 gap-y-2.5 sm:grid-cols-2">
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('common.identificator') }} / {{ t('common.code') }} *
                            </label>
                            <input v-model="additionalLineForm.token" type="text" class="input"
                                :class="{ invalid: additionalLineAttemptedSave && !additionalLineForm.token?.trim() }" />
                        </div>
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('pricing_block.accounting_pricing_token_return') }}
                                <span class="font-normal text-slate-400">({{ t('common.optional')
                                    }})</span>
                            </label>
                            <input v-model="additionalLineForm.tokenReturn" type="text" class="input"
                                :placeholder="t('pricing_block.accounting_pricing_token_return')" />
                        </div>
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('common.name') }} *
                            </label>
                            <input v-model="additionalLineForm.name" type="text" class="input"
                                :class="{ invalid: additionalLineAttemptedSave && !additionalLineForm.name?.trim() }" />
                        </div>
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('pricing_block.accounting_pricing_declared_as') }}
                                <span class="font-normal text-slate-400">({{ t('common.optional')
                                    }})</span>
                            </label>
                            <input v-model="additionalLineForm.declaredAs" type="text" class="input"
                                :placeholder="t('pricing_block.accounting_pricing_declared_as')" />
                        </div>
                        <div>
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('pricing_block.accounting_pricing_declared_as_return') }}
                                <span class="font-normal text-slate-400">({{ t('common.optional')
                                    }})</span>
                            </label>
                            <input v-model="additionalLineForm.declaredAsReturn" type="text" class="input"
                                :placeholder="additionalLineForm.declaredAs || t('pricing_block.accounting_pricing_declared_as_return')" />
                        </div>
                        <div class="sm:col-span-2">
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('pricing_block.accounting_concept') }} *
                                <span v-if="loadingAdditionalLineConcepts" class="ml-1">…</span>
                            </label>
                            <v-select v-model="additionalLineForm.accountingConcept"
                                :options="additionalLineConceptOptions" class="block w-full" append-to-body :calculate-position="placeDropdown"
                                :loading="loadingAdditionalLineConcepts" :disabled="loadingAdditionalLineConcepts"
                                :class="{
                                    invalid:
                                        additionalLineAttemptedSave &&
                                        !(additionalLineForm.accountingConcept?.code ??
                                            additionalLineForm.accountingConcept?.id),
                                }">
                                <template #no-options>
                                    {{ t('common.no_records') }}
                                </template>
                            </v-select>
                        </div>
                        <div class="sm:col-span-2">
                            <label
                                class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                {{ t('pricing_block.accounting_cost_center') }}
                                <span class="font-normal text-slate-400">({{ t('common.optional')
                                    }})</span>
                                <span v-if="loadingCostCenters" class="ml-1">…</span>
                            </label>
                            <v-select v-model="additionalLineForm.accountingCostCenter"
                                :options="costCenters" :clearable="true" class="block w-full"
                                append-to-body :calculate-position="placeDropdown" :loading="loadingCostCenters"
                                :disabled="loadingCostCenters"
                                :placeholder="t('pricing_block.accounting_cost_center')">
                                <template #no-options>
                                    {{ t('common.no_records') }}
                                </template>
                            </v-select>
                        </div>
                        <div class="flex flex-col gap-2 rounded-lg border border-sky-300/45 bg-sky-50 px-3 py-2.5 sm:col-span-2">
                            <label class="inline-flex items-center gap-2 text-[12px] text-sky-950">
                                <input v-model="additionalLineForm.isNegative" type="checkbox" class="checkbox" />
                                <span>{{ t('pricing_block.accounting_pricing_additional_line_is_negative') }}</span>
                            </label>
                            <p class="mt-1 text-[11px] leading-[1.35] text-slate-500">
                                {{ t('pricing_block.accounting_pricing_additional_line_is_negative_hint') }}
                            </p>
                        </div>
                        <div class="sm:col-span-2 grid gap-x-3 gap-y-2.5 sm:grid-cols-2">
                            <div>
                                <label
                                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                    {{ t('pricing_block.accounting_pricing_value_declare_as') }}
                                </label>
                                <v-select v-model="additionalLineForm.declareAs"
                                    :options="additionalDeclareAsOptions"
                                    :reduce="(option) => option.token" label="name" class="block w-full"
                                    :clearable="false" append-to-body :calculate-position="placeDropdown" />
                            </div>
                            <div>
                                <label
                                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                    {{ t('pricing_block.accounting_pricing_value_sign') }}
                                </label>
                                <v-select v-model="additionalLineForm.declareSign" :options="signOptions"
                                    :reduce="(option) => option.token" label="name" class="block w-full"
                                    :clearable="false" append-to-body :calculate-position="placeDropdown"
                                    :disabled="additionalLineForm.declareAs === 'none'" />
                            </div>
                            <div>
                                <label
                                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                    {{ t('pricing_block.accounting_pricing_return_declare_as') }}
                                </label>
                                <v-select v-model="additionalLineForm.returnDeclareAs"
                                    :options="additionalDeclareAsOptions"
                                    :reduce="(option) => option.token" label="name" class="block w-full"
                                    :clearable="false" append-to-body :calculate-position="placeDropdown" />
                            </div>
                            <div>
                                <label
                                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                    {{ t('pricing_block.accounting_pricing_return_sign') }}
                                </label>
                                <v-select v-model="additionalLineForm.returnSign" :options="signOptions"
                                    :reduce="(option) => option.token" label="name" class="block w-full"
                                    :clearable="false" append-to-body :calculate-position="placeDropdown"
                                    :disabled="additionalLineForm.returnDeclareAs === 'none'" />
                            </div>
                            <div class="sm:col-span-2">
                                <p class="text-[11px] leading-[1.35] text-slate-500">
                                    {{ t('pricing_block.accounting_pricing_additional_line_declare_none_hint') }}
                                </p>
                            </div>
                            <div>
                                <label
                                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                    {{ t('pricing_block.accounting_pricing_additional_line_payment_declare_as') }}
                                </label>
                                <v-select v-model="additionalLineForm.returnDeclareAsPayment"
                                    :options="additionalDeclareAsOptions"
                                    :reduce="(option) => option.token" label="name" class="block w-full"
                                    :clearable="false" append-to-body :calculate-position="placeDropdown" />
                            </div>
                            <div>
                                <label
                                    class="mb-1 block text-[11px] font-semibold tracking-[0.02em] text-slate-600">
                                    {{ t('pricing_block.accounting_pricing_additional_line_payment_sign') }}
                                </label>
                                <v-select v-model="additionalLineForm.returnSignPayment" :options="signOptions"
                                    :reduce="(option) => option.token" label="name" class="block w-full"
                                    :clearable="false" append-to-body :calculate-position="placeDropdown"
                                    :disabled="additionalLineForm.returnDeclareAsPayment === 'none'" />
                            </div>
                            <div class="sm:col-span-2">
                                <p class="text-[11px] leading-[1.35] text-slate-500">
                                    {{ t('pricing_block.accounting_pricing_additional_line_payment_declare_hint') }}
                                </p>
                            </div>
                        </div>
                    </div>
                </div>

                <div class="sticky bottom-0 z-[2] flex flex-row-reverse items-center gap-2 rounded-b-lg border-t border-sky-300/45 bg-sky-300/15 px-4 py-2.5 backdrop-blur-sm !rounded-b-xl">
                    <button type="button"
                        class="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-semibold transition disabled:cursor-not-allowed disabled:opacity-50 bg-sky-700 text-white shadow-sm enabled:hover:bg-sky-800"
                        :disabled="savingAdditionalLine" @click="saveAdditionalLine">
                        <Icon :name="savingAdditionalLine ? 'fa6-solid:spinner' : 'fa6-solid:floppy-disk'"
                            class="size-3" :class="{ 'animate-spin': savingAdditionalLine }" />
                        {{ savingAdditionalLine ? t('common.loading') : t('common.save') }}
                    </button>
                    <button type="button"
                        class="inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[12px] font-semibold transition disabled:cursor-not-allowed disabled:opacity-50 border border-slate-200 bg-white text-slate-600 enabled:hover:bg-slate-50"
                        :disabled="savingAdditionalLine" @click="closeAdditionalLinePanel">
                        {{ t('common.cancel') }}
                    </button>
                </div>
            </div>
        </div>
    </Teleport>
</template>
