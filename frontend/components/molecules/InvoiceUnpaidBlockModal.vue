<script setup>
// Bloqueja o desbloqueja factures per a la gestió d'impagats (una o en bloc).
// Si alguna és dins d'una gestió oberta, el servidor respon 409: s'avisa i,
// si es confirma, es bloquegen i se'n treuen.
import { ref, watch, computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';

const open = defineModel('open', { type: Boolean, default: false });

const props = defineProps({
  invoiceIds: { type: Array, default: () => [] },
  // true: bloquejar; false: desbloquejar
  blocking: { type: Boolean, default: true },
});

const emit = defineEmits(['done']);

const { $InvoiceApiService } = useNuxtApp();
const { t } = useI18n();
const toast = useToast();

const reason = ref('');
const claims = ref([]);
const saving = ref(false);

const claimTokens = computed(() => [...new Set(claims.value.map((claim) => claim.token))].join(', '));
const invoiceNumbers = computed(() => [...new Set(claims.value.map((claim) => claim.invoice))].join(', '));

watch(open, (isOpen) => {
  if (!isOpen) return;
  reason.value = '';
  claims.value = [];
});

const submit = async () => {
  saving.value = true;
  try {
    const response = await $InvoiceApiService.setUnpaidBlock(
      props.invoiceIds, props.blocking, reason.value.trim(), claims.value.length > 0,
    );
    toast.success(t(props.blocking ? 'unpaid_block.blocked_done' : 'unpaid_block.unblocked_done',
      { count: response.updated }));
    open.value = false;
    emit('done');
  } catch (error) {
    if (error?.response?.status === 409) {
      claims.value = error.response._data.claims;
    } else {
      console.error(error);
      toast.error(t('common.error'));
    }
  } finally {
    saving.value = false;
  }
};
</script>

<template>
  <Teleport to="body">
    <div v-if="open">
      <div class="fixed inset-0 bg-black bg-opacity-50 z-[120]" />
      <div class="fixed inset-0 z-[130] flex items-center justify-center overflow-y-auto p-4" role="dialog"
        aria-modal="true" @click="saving || (open = false)">
        <div class="bg-white rounded-lg shadow-xl p-6 max-w-lg w-full" @click.stop>
          <p class="font-medium text-slate-700">
            {{ t(blocking ? 'unpaid_block.block_title' : 'unpaid_block.unblock_title', { count: invoiceIds.length }) }}
          </p>
          <p class="mt-1 text-sm text-slate-500">
            {{ t(blocking ? 'unpaid_block.block_help' : 'unpaid_block.unblock_help') }}
          </p>

          <label v-if="blocking" class="block mt-4 text-sm text-slate-500">
            {{ t('unpaid_block.reason') }}
            <textarea v-model="reason" rows="3"
              class="mt-1 w-full rounded border border-slate-300 px-3 py-2 text-sm text-slate-700" />
          </label>

          <div v-if="claims.length" class="mt-4 rounded bg-orange-50 border border-orange-200 p-3 text-sm">
            <p class="font-semibold text-orange-600">
              <Icon name="fa6-solid:triangle-exclamation" class="mr-1" />
              {{ t('unpaid_block.in_open_claims', { claims: claimTokens }) }}
            </p>
            <p class="mt-1 text-slate-600">{{ invoiceNumbers }}</p>
            <p class="mt-1 text-slate-600">{{ t('unpaid_block.will_be_removed') }}</p>
            <p v-if="claims.some((claim) => claim.has_expenses)" class="mt-1 text-slate-600">
              {{ t('claim_block.claim_expenses_stay') }}
            </p>
          </div>

          <div class="flex justify-end gap-2 mt-6">
            <button type="button" class="button-default" :disabled="saving" @click="submit">
              {{ claims.length ? t('unpaid_block.block_and_remove') : t('common.confirm') }}
            </button>
            <button type="button" class="button-primary" :disabled="saving" @click="open = false">{{ t('common.cancel') }}</button>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>
