<script setup>
// Abans de generar la factura definitiva d'una refacturació, pregunta si cal abonar la factura original
// (si encara no és abonada ni anul·lada). L'abonament és opcional: es pot generar la factura sense abonar,
// amb un avís. Ús: `const ok = await ref.value.ensureReturned(originalInvoiceToken)`; si `ok` és false
// l'usuari ha cancel·lat i no s'ha de generar res.
import { ref, computed, watch, onBeforeUnmount } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';
import BankDetail from '~/components/molecules/BankDetail.vue';
import ButtonSeleccio from '~/components/atoms/ButtonSeleccio.vue';
import SelectPaymentType from '~/components/molecules/SelectPaymentType.vue';
import PersonBankSelect from '~/components/molecules/PersonBankSelect.vue';
import InvoiceClaimExclusionNotice from '~/components/molecules/InvoiceClaimExclusionNotice.vue';

const props = defineProps({
  // Persones per triar l'IBAN en retornar el cobrat a saldo; si no arriben, es carrega el client de la factura
  persons: {
    type: Array,
    default: () => [],
  },
});

const { t } = useI18n();
const toast = useToast();
const { $InvoiceApiService, $ConfiglistApiService, $PersonApiService } = useNuxtApp();

const paymentTypeExcludeTokens = [
  'BALANCE',
  'DIRECT_DEBIT',
  'ELECTRONIC_INVOICE',
  'CONFIRMING60',
  'CONFIRMING180',
  'TPV_ONLINE',
];

// 'ask' (volem abonar?) -> 'reason' (motiu i opcions) -> 'bank' (triar IBAN)
const step = ref(null);
const invoice = ref(null);
const checking = ref(false);
const returning = ref(false);
let resolver = null;

const liquidation_reasons = ref([]);
const selected_liquidation_reason = ref(null);
const return_paid_total = ref(true);
const return_paid_total_balance = ref(false);
const return_paid_total_balance_type = ref(null);
const selected_payment_bank = ref(null);
const paymentTypeOptionsById = ref({});
const exclude_from_claims = ref(false);
const checking_claims = ref(false);
const bankPersons = ref([]);

watch(return_paid_total, (value) => {
  if (value) return_paid_total_balance.value = false;
});
watch(return_paid_total_balance, (value) => {
  if (value) return_paid_total.value = false;
});

const isBankTransfer = computed(() => paymentTypeOptionsById.value[return_paid_total_balance_type.value]?.token == 'BANK_TRANSFER');
const canReturn = computed(() => {
  if (!selected_liquidation_reason.value || returning.value || checking_claims.value) return false;
  if (return_paid_total_balance.value) {
    if (!return_paid_total_balance_type.value) return false;
    if (isBankTransfer.value && !selected_payment_bank.value) return false;
  }
  return true;
});

const reset = () => {
  step.value = null;
  invoice.value = null;
  selected_liquidation_reason.value = null;
  return_paid_total.value = true;
  return_paid_total_balance.value = false;
  return_paid_total_balance_type.value = null;
  selected_payment_bank.value = null;
  exclude_from_claims.value = false;
  checking_claims.value = false;
  bankPersons.value = [];
};

const finish = (proceed) => {
  const resolve = resolver;
  resolver = null;
  reset();
  if (resolve) resolve(proceed);
};

const onPaymentTypesLoaded = ({ byId }) => {
  paymentTypeOptionsById.value = byId;
};

const selectReason = (id) => {
  selected_liquidation_reason.value = selected_liquidation_reason.value === id ? null : id;
};

const ensureReturned = async (invoiceToken) => {
  console.debug('[InvoiceReturnBeforeRedoModal] ensureReturned', invoiceToken);
  if (!invoiceToken || checking.value || resolver) return false;
  checking.value = true;
  try {
    const status = await $InvoiceApiService.getReturnStatus(invoiceToken);
    console.debug('[InvoiceReturnBeforeRedoModal] return-status', status);
    // Ja abonada o anul·lada: es continua sense preguntar
    if (status.is_returned) return true;
    invoice.value = status;
  } catch (error) {
    // Si no es pot comprovar l'estat, no es genera res en silenci: s'avisa i es cancel·la
    console.error('[InvoiceReturnBeforeRedoModal] return-status failed', error);
    toast.error(error?.message || t('common.error'));
    return false;
  } finally {
    checking.value = false;
  }
  return new Promise((resolve) => {
    resolver = resolve;
    step.value = 'ask';
  });
};

const goToReason = async () => {
  try {
    const data = await $ConfiglistApiService.getAll('billing/invoice-suppression-reason');
    liquidation_reasons.value = data.results;
  } catch (error) {
    console.error(error);
  }
  step.value = 'reason';
};

const continueWithoutReturn = () => {
  if (!confirm(t('billing_block.return_before_redo_no_confirm'))) return;
  finish(true);
};

const openBankSelect = async () => {
  if (props.persons.length) {
    bankPersons.value = props.persons;
  } else if (!bankPersons.value.length && invoice.value?.customer_token_final) {
    try {
      bankPersons.value = [await $PersonApiService.getFullDetailByToken(invoice.value.customer_token_final)];
    } catch (error) {
      console.error(error);
    }
  }
  step.value = 'bank';
};

const onBankSelected = (bank) => {
  selected_payment_bank.value = bank;
  step.value = 'reason';
};

const returnInvoice = async () => {
  if (!canReturn.value) return;
  if (!confirm(t('confirmation_text_block.confirm_return_invoice'))) return;
  returning.value = true;
  try {
    console.debug('[InvoiceReturnBeforeRedoModal] returning invoice', invoice.value?.id);
    await $InvoiceApiService.returnInvoice({
      id: invoice.value.id,
      reason_id: selected_liquidation_reason.value,
      return_paid_total: return_paid_total.value || return_paid_total_balance.value,
      return_paid_total_balance: return_paid_total_balance.value,
      return_paid_total_balance_type: return_paid_total_balance.value ? return_paid_total_balance_type.value : null,
      return_paid_total_balance_type_iban: return_paid_total_balance.value ? selected_payment_bank.value : null,
      exclude_from_claims: exclude_from_claims.value,
    });
    toast.success(t('billing_block.returned_invoice_long'));
    finish(true);
  } catch (error) {
    // Si l'abonament falla no es genera la factura: l'usuari decideix què fer
    console.error(error);
    toast.error(error?.message || t('common.error_save'));
  } finally {
    returning.value = false;
  }
};

// Si el component es desmunta amb el diàleg obert, no es deixa la generació penjada
onBeforeUnmount(() => {
  if (resolver) resolver(false);
  resolver = null;
});

defineExpose({ ensureReturned });
</script>

<template>
  <Teleport to="body">
    <div v-if="step" class="fixed inset-0 z-[10100] flex items-center justify-center overflow-y-auto bg-black/40">
      <div class="bg-white rounded-lg shadow-xl p-6 max-w-lg w-full mx-4 my-auto relative">
        <button v-if="!returning" @click="finish(false)" class="absolute top-4 right-4 text-gray-500 hover:text-gray-700"
          :title="t('common.cancel')">
          <Icon name="fa6-solid:xmark" class="text-xl" />
        </button>

        <!-- 1. Volem abonar la factura original? -->
        <div v-if="step === 'ask'">
          <h2 class="text-lg font-semibold text-slate-700 mb-3 pr-8">{{ t('billing_block.return_before_redo_title') }}</h2>
          <p class="text-slate-600 mb-3">
            {{ t('billing_block.return_before_redo_question', { serie: invoice?.serie_final || invoice?.token }) }}
          </p>
          <div class="flex items-start gap-2 rounded bg-orange-50 border border-orange-200 p-3 mb-5">
            <Icon name="fa6-solid:triangle-exclamation" class="text-orange-500 mt-1" />
            <span class="text-sm text-orange-700">{{ t('billing_block.return_before_redo_warning') }}</span>
          </div>
          <div class="flex flex-wrap justify-end gap-3">
            <button class="button-secondary" @click="continueWithoutReturn">
              {{ t('billing_block.return_before_redo_no') }}
            </button>
            <button class="button-primary" @click="goToReason">
              {{ t('billing_block.return_before_redo_yes') }}
            </button>
          </div>
        </div>

        <!-- 2. Motiu i opcions d'abonament (mateixes comprovacions que InvoiceRegionModals) -->
        <div v-else-if="step === 'reason'">
          <label class="block font-medium text-slate-500">{{ t('common.select') }} {{ t('common.return_reason') }}</label>
          <div class="py-4 px-1 rounded-lg text-left max-h-[40vh] overflow-y-auto">
            <ul class="space-y-2">
              <li v-for="reason in liquidation_reasons" :key="reason.id" @click="selectReason(reason.id)"
                class="text-slate-700 flex items-center gap-3 cursor-pointer border-b border-slate-200 py-1 rounded"
                :class="{ 'text-slate-800 italic bg-slate-100 ml-3': selected_liquidation_reason === reason.id }">
                <Icon name="fa6-solid:angles-right"
                  :class="selected_liquidation_reason === reason.id ? 'text-slate-600' : 'text-slate-400'" />
                {{ reason.name }}
              </li>
            </ul>
          </div>

          <div v-if="invoice?.is_paid" class="flex items-center gap-2 flex-wrap">
            <label class="block font-medium text-slate-500" for="redo_return_paid_total">{{ t('common.return_paid_total') }}</label>
            <input type="checkbox" v-model="return_paid_total" id="redo_return_paid_total" />
            <label class="block font-medium text-slate-500" for="redo_return_paid_total_balance">{{ t('common.return_paid_total_balance') }}</label>
            <input type="checkbox" v-model="return_paid_total_balance" id="redo_return_paid_total_balance" />
          </div>
          <div v-if="invoice?.is_paid && return_paid_total_balance" class="my-2">
            <SelectPaymentType v-model="return_paid_total_balance_type" :exclude-tokens="paymentTypeExcludeTokens"
              select-wrapper-class="max-w-2xl" :model-as-number="true" @loaded="onPaymentTypesLoaded">
              <template #label>
                <span class="block text-sm font-medium text-slate-500 mb-2">{{ t('billing_block.payment_method_return_balance') }}</span>
              </template>
            </SelectPaymentType>
            <div class="select_bank my-3 max-w-xl" v-if="isBankTransfer">
              <div v-if="selected_payment_bank" class="bg-green-100 p-4 rounded relative group">
                <BankDetail :item="selected_payment_bank" />
                <button @click="openBankSelect"
                  class="absolute cursor-pointer shadow-md border text-sm w-8 h-8 bg-white right-3 top-3 rounded-md text-slate-600 opacity-0 transition-all duration-300 group-hover:opacity-100">
                  <Icon name="fa6-solid:pencil" />
                </button>
              </div>
              <div v-else>
                <ButtonSeleccio @click="openBankSelect" class="py-3">
                  <Icon name="fa6-regular:hand-pointer" class="text-slate-500" />
                  {{ t('common.select') }} {{ t('common.iban') }}
                </ButtonSeleccio>
                <div class="flex items-center gap-2 rounded bg-orange-50 border border-orange-200 p-2 mt-2">
                  <span class="text-sm text-orange-500 font-bold">{{ t('billing_block.select_bank_data') }}</span>
                </div>
              </div>
            </div>
          </div>

          <InvoiceClaimExclusionNotice :invoiceId="invoice?.id" v-model="exclude_from_claims"
            @busy="checking_claims = $event" />

          <div class="flex justify-between items-center mt-4">
            <button class="text-slate-500 hover:underline" :disabled="returning" @click="step = 'ask'">
              {{ t('common.go_back') }}
            </button>
            <button class="button-primary flex items-center justify-center gap-2" :disabled="!canReturn"
              @click="returnInvoice">
              <Icon v-if="returning" name="fa6-solid:spinner" class="animate-spin" />
              <span v-if="!returning">{{ t('billing_block.return_before_redo_return_and_continue') }}</span>
              <span v-else>{{ t('common.processing') }}</span>
            </button>
          </div>
        </div>

        <!-- 3. Triar IBAN del retorn a saldo -->
        <div v-else-if="step === 'bank'">
          <button class="text-slate-500 hover:underline mb-3" @click="step = 'reason'">{{ t('common.go_back') }}</button>
          <div class="max-h-[70vh] overflow-y-auto">
            <PersonBankSelect :title="`${t('common.select')} ${t('common.iban')}`" :persons="bankPersons"
              @selected-item="onBankSelected" />
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>
