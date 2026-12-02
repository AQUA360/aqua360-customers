<script setup>
// Avís en anul·lar o abonar una factura que és dins una gestió d'impagats oberta:
// diu quina gestió és i ofereix treure-la'n (v-model: si s'ha de treure).
// Mentre comprova la gestió emet `busy` perquè el pare no deixi desar sense l'avís.
import { ref, watch, onBeforeUnmount } from 'vue';

const props = defineProps({
  invoiceId: {
    type: [Number, String],
    default: null,
  },
  modelValue: {
    type: Boolean,
    default: false,
  },
});

const emit = defineEmits(['update:modelValue', 'busy']);

const { $InvoiceApiService } = useNuxtApp();
const { t } = useI18n();

const claims = ref([]);
const loading = ref(false);
const failed = ref(false);
let requestId = 0;

const fetchClaims = async () => {
  const currentRequest = ++requestId;
  claims.value = [];
  failed.value = false;
  emit('update:modelValue', false);
  if (!props.invoiceId) {
    loading.value = false;
    emit('busy', false);
    return;
  }
  loading.value = true;
  emit('busy', true);
  try {
    const results = await $InvoiceApiService.getOpenClaims(props.invoiceId);
    if (currentRequest !== requestId) return;
    claims.value = results;
    // Per defecte es treu de la gestió: una factura anul·lada ja no s'ha de reclamar
    emit('update:modelValue', results.length > 0);
  } catch (error) {
    if (currentRequest !== requestId) return;
    console.error(error);
    failed.value = true;
  } finally {
    if (currentRequest === requestId) {
      loading.value = false;
      emit('busy', false);
    }
  }
};

watch(() => props.invoiceId, fetchClaims, { immediate: true });
// Si l'avís desapareix (p. ex. es tria un altre estat), el pare no s'ha de quedar bloquejat
onBeforeUnmount(() => {
  requestId++;
  emit('busy', false);
});
</script>

<template>
  <div v-if="loading" class="mt-4 text-sm text-slate-500 flex items-center gap-2">
    <Icon name="fa6-solid:spinner" class="animate-spin" />
    {{ t('claim_block.checking_open_claims') }}
  </div>
  <div v-else-if="failed" class="mt-4 rounded bg-red-50 border border-red-200 p-2 text-sm text-red-600">
    {{ t('claim_block.open_claims_error') }}
    <button type="button" class="ml-2 underline font-semibold" @click="fetchClaims">{{ t('common.retry') }}</button>
  </div>
  <div v-else-if="claims.length" class="mt-4 rounded bg-orange-50 border border-orange-200 p-3 text-sm">
    <p class="font-semibold text-orange-600">
      <Icon name="fa6-solid:triangle-exclamation" class="mr-1" />
      {{ t('claim_block.invoice_in_open_claim') }}
      {{ claims.map((claim) => claim.token).join(', ') }}
    </p>
    <label class="mt-2 flex items-center gap-2 text-slate-700 cursor-pointer">
      <input type="checkbox" :checked="modelValue" @change="emit('update:modelValue', $event.target.checked)" />
      {{ t('claim_block.exclude_invoice_from_claim') }}
    </label>
    <ul class="mt-2 list-disc ml-5 text-slate-600">
      <li v-if="claims.some((claim) => claim.has_expenses)">{{ t('claim_block.claim_expenses_stay') }}</li>
      <li v-else-if="claims.some((claim) => claim.has_other_payments)">{{ t('claim_block.contract_stays_in_claim') }}</li>
      <li>{{ t('claim_block.redone_invoice_not_in_claim') }}</li>
    </ul>
  </div>
</template>
