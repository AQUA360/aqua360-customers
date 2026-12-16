<script setup>
import { useAccountingPricingContext } from '~/composables/accounting-pricing/context';
import H1Region from '~/components/atoms/H1Region.vue';

const {
    coversUndeclared,
    isEditing,
    is_active,
    is_default,
    props,
    showsCoversUndeclared,
    t,
} = useAccountingPricingContext();

const toggleBase = 'inline-flex items-center gap-[0.4rem] rounded-full border py-[0.2rem] pl-2 pr-[0.65rem] text-[11px] font-semibold transition';
const toggleClass = (on) => [
    toggleBase,
    on
        ? 'border-sky-300 bg-sky-300/30 text-sky-700'
        : 'border-slate-200 bg-white text-slate-500 hover:bg-slate-50',
];
const dotClass = (on) => [
    'size-2 rounded-full transition-colors',
    on ? 'bg-sky-700 shadow-[0_0_0_3px_rgb(3_105_161/0.18)]' : 'bg-slate-300',
];
</script>

<template>
    <header class="mb-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div class="flex min-w-0 items-center gap-2.5">
            <div class="relative flex size-9 shrink-0 items-center justify-center">
                <span class="absolute left-0 top-0 h-2 w-2 border-l border-t border-sky-200" />
                <span class="absolute right-0 top-0 h-2 w-2 border-r border-t border-sky-200" />
                <span class="absolute bottom-0 left-0 h-2 w-2 border-b border-l border-sky-200" />
                <span class="absolute bottom-0 right-0 h-2 w-2 border-b border-r border-sky-200" />
                <Icon :name="isEditing ? 'fa6-solid:pencil' : 'fa6-solid:plus'" class="size-3.5 text-sky-700" />
            </div>
            <H1Region class="!mb-0 truncate !text-sm !font-bold !text-sky-950">
                {{
                    props.id
                        ? t('pricing_block.edit_accounting_pricing')
                        : t('pricing_block.new_accounting_pricing')
                }}
            </H1Region>
        </div>

        <div class="flex shrink-0 flex-wrap items-center gap-1.5">
            <button type="button" :class="toggleClass(is_default)" :aria-pressed="is_default"
                @click="is_default = !is_default">
                <span :class="dotClass(is_default)" />
                {{ t('default') }}
            </button>
            <button v-if="showsCoversUndeclared" type="button" :class="toggleClass(coversUndeclared)"
                :aria-pressed="coversUndeclared" @click="coversUndeclared = !coversUndeclared">
                <span :class="dotClass(coversUndeclared)" />
                {{ t('pricing_block.accounting_pricing_covers_undeclared') }}
            </button>
            <button type="button" :class="toggleClass(is_active)" :aria-pressed="is_active"
                @click="is_active = !is_active">
                <span :class="dotClass(is_active)" />
                {{ t('common.active') }}
            </button>
        </div>
    </header>
</template>
