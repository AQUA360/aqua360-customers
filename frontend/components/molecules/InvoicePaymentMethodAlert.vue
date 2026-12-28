<script setup>
import { computed } from 'vue';
import { formatDate } from '~/utils/date';

// Avís de mètode de pagament canviat pel sistema: retorn SEPA de compte invàlid, retorns SEPA
// acumulats o domiciliació bloquejada perquè el contracte tenia factures pendents de cobrar.
// `alert` ve del camp `payment_method_alert` de la factura.
const props = defineProps({
    alert: { type: Object, default: null },
});

const TEXTS = {
    invalid_account_return: 'invalid_account',
    accumulated_returns: 'accumulated',
    remittance_blocked_unpaid: 'blocked',
};
const textKey = computed(() => TEXTS[props.alert?.reason] || 'blocked');
// Els canvis provocats per retorns del banc es mostren en vermell
const isReturn = computed(() => textKey.value !== 'blocked');
</script>

<template>
    <div v-if="alert" role="alert" class="mb-2">
        <div class="flex items-start gap-3 w-full rounded-lg border px-3 py-1.5 shadow-sm"
            :class="isReturn ? 'border-rose-300 bg-rose-50' : 'border-amber-300 bg-amber-50'">
            <div class="flex h-4 w-4 mt-0.5 shrink-0 items-center justify-center"
                :class="isReturn ? 'text-rose-700' : 'text-amber-700'">
                <Icon :name="isReturn ? 'fa6-solid:building-columns' : 'fa6-solid:triangle-exclamation'" class="text-sm" />
            </div>
            <div class="min-w-0 flex-1 flex flex-wrap items-center gap-x-2 gap-y-1"
                :class="isReturn ? 'text-rose-800' : 'text-amber-800'">
                <span class="text-sm font-semibold leading-snug"
                    :class="isReturn ? 'text-rose-900' : 'text-amber-900'">
                    {{ $t(`billing_block.payment_method_alert_${textKey}_title`) }}
                </span>
                <span class="text-sm leading-snug">
                    {{ $t(`billing_block.payment_method_alert_${textKey}_detail`, { type: alert.current_payment_type }) }}
                </span>
                <span class="text-xs leading-snug">
                    <template v-if="alert.motive_token">
                        {{ alert.motive_token }}<template v-if="alert.motive_name"> · {{ alert.motive_name }}</template> ·
                    </template>
                    <template v-if="alert.date">{{ formatDate(alert.date) }}</template>
                    <template v-if="alert.previous_payment_type"> · {{ $t('billing_block.payment_method_alert_previous') }}: {{ alert.previous_payment_type }}</template>
                    <template v-if="alert.previous_iban"> · {{ $t('contract_block.invalid_account_alert_previous_iban') }}: {{ alert.previous_iban }}</template>
                </span>
            </div>
        </div>
    </div>
</template>
