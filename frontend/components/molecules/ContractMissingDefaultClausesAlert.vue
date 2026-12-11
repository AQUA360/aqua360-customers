<script setup>
// Avís de clàusules per defecte del tipus de contracte que el contracte ja no té.
// `clauses` ve del camp `missing_default_clauses` del contracte (llista buida si no en falta cap).
defineProps({
    clauses: { type: Array, default: () => [] },
});
</script>

<template>
    <div v-if="clauses && clauses.length" role="alert" class="mb-2">
        <div class="flex items-start gap-3 w-full rounded-lg border border-amber-300 bg-amber-50 px-3 py-1.5 shadow-sm">
            <div class="flex h-4 w-4 mt-0.5 shrink-0 items-center justify-center text-amber-700">
                <Icon name="fa6-solid:triangle-exclamation" class="text-sm" />
            </div>
            <div class="min-w-0 flex-1 flex flex-wrap items-center gap-x-2 gap-y-1">
                <span class="text-sm text-amber-800 leading-snug">
                    {{ $t('contract_block.missing_default_clauses_alert_detail') }}
                </span>
                <span class="text-xs text-amber-700 leading-snug">
                    {{ $t('contract_block.missing_default_clauses_alert_list') }}:
                    {{ clauses.map(c => c.title || c.token).join(', ') }}
                </span>
            </div>
        </div>
    </div>
</template>
