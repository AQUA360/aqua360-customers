<script setup>
// Finestra de cobrament manual d'una factura. Es fa servir des del detall de la
// factura, des de la vista de factura i des de la generació de factures/pressupostos.
// Rep l'id i, per estalviar una petició, opcionalment el detall ja carregat.
import { ref, computed, watch } from 'vue';
import { format } from 'date-fns';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';
import { formatMoneyWithCurrency } from '~/utils/money';

const { t } = useI18n();
const toast = useToast();
const { $InvoiceApiService, $ConfiglistApiService, $PaymentApiService, $ConfigProjectApiService } = useNuxtApp();

const props = defineProps({
  invoiceId: { type: Number, default: null },
  data: { type: Object, default: null }
});

const emit = defineEmits(['paid', 'close']);

const isOpen = ref(false);
const loading = ref(false);
const paying = ref(false);
const invoice = ref(null);

const paymentDate = ref(null);
const paymentMethod = ref(null);
const paymentTypes = ref([]);
const skippedPaymentStatusTokens = ref([]);
let dateCheckTimeout = null;

// Rebuts que es cobraran (els mateixos que envia pay()): el pendent real. Sense
// la llista, es fa servir l'import pendent de la factura.
const pendingPayments = ref(null);
const leftToPay = computed(() => {
  if (pendingPayments.value) {
    return Math.round(pendingPayments.value.reduce((sum, payment) => sum + Number(payment.amount || 0), 0) * 100) / 100;
  }
  return Number(invoice.value?.left_to_pay ?? 0);
});

// Factures de la mateixa liquidació que es cobren juntament amb aquesta
const settlementInvoices = computed(() =>
  (invoice.value?.settlement_siblings || []).filter((other) => Number(other.left_to_pay) !== 0));
const settlementTotal = computed(() => Math.round(
  (leftToPay.value + settlementInvoices.value.reduce((sum, other) => sum + Number(other.left_to_pay || 0), 0)) * 100) / 100);

const availableBalance = computed(() => {
  return invoice.value?.contract_piggy_bank || invoice.value?.person_piggy_bank || 0;
});

const isPiggyContract = computed(() => Number(invoice.value?.contract_piggy_bank || 0) > 0);

// «Saldo» es mostra sempre que hi hagi saldo, com a la regió de pagament.
const hasBalance = computed(() => Number(availableBalance.value) > 0);

// El saldo no pot pagar només una part de la factura: si no cobreix l'import,
// no es deixa guardar i es proposa un compromís de pagament.
const insufficientBalance = computed(() =>
  selectedPaymentType.value?.token == 'BALANCE'
  && Number(availableBalance.value) < leftToPay.value);

// Mateixes condicions que l'opció «Nou compromís de pagament» del detall de la factura.
const commitmentBlockedStatusTokens = ref([]);
const canCreateCommitment = computed(() => {
  const statusToken = invoice.value?.status?.token;
  return !!statusToken && !commitmentBlockedStatusTokens.value.includes(statusToken);
});

const selectedPaymentType = computed(() => {
  return paymentTypes.value.find((paymentType) => paymentType.id == paymentMethod.value) || null;
});

// Cobrament en efectiu: s'indica l'efectiu lliurat pel client i es calcula el
// canvi a tornar. És només una ajuda a la finestra: no es desa enlloc.
const isCash = computed(() => selectedPaymentType.value?.token == 'CASH');
const cashDelivered = ref(null);
const cashDeliveredAmount = computed(() => {
  const value = Number(String(cashDelivered.value ?? '').replace(',', '.'));
  return cashDelivered.value === null || cashDelivered.value === '' || Number.isNaN(value) ? null : value;
});
const cashChange = computed(() => {
  if (cashDeliveredAmount.value === null) return null;
  return Math.round((cashDeliveredAmount.value - leftToPay.value) * 100) / 100;
});
// L'efectiu lliurat no pot ser inferior a l'import: el cobrament és sempre per l'import sencer.
// Es compara l'efectiu directament amb l'import (sense arrodonir): el canvi
// arrodonit només serveix per mostrar-lo.
const insufficientCash = computed(() =>
  isCash.value && cashDeliveredAmount.value !== null && cashDeliveredAmount.value < leftToPay.value);

watch(paymentMethod, () => { cashDelivered.value = null; });

const invoiceIssueDate = computed(() => {
  const issueDate = invoice.value?.issue_date;
  if (!issueDate) return null;
  try {
    return format(new Date(issueDate), 'yyyy-MM-dd');
  } catch {
    return String(issueDate).slice(0, 10);
  }
});

const loadSkippedPaymentStatusTokens = async () => {
  const tokens = [
    'payment_status_paid_token',
    'payment_status_cancelled_token',
    'payment_status_payoff_token',
    'payment_status_dropped_token',
    'payment_status_piggy_token',
    'payment_status_commitment_token',
  ];
  const values = await Promise.all(tokens.map(async (token) => {
    try {
      return await $ConfigProjectApiService.get(token);
    } catch (err) {
      console.error(err);
      return null;
    }
  }));
  // Sense l'estat «cobrat» no es poden distingir els pagaments ja cobrats i es
  // tornarien a registrar: si no es pot llegir, no s'obre el modal.
  if (!values[0]) throw new Error('payment_status_paid_token not available');
  skippedPaymentStatusTokens.value = values.filter(Boolean);
};

const loadCommitmentBlockedStatusTokens = async () => {
  const values = await Promise.all(
    ['invoice_status_endowment_token', 'invoice_status_commitment_token'].map(async (token) => {
      try {
        return await $ConfigProjectApiService.get(token);
      } catch (err) {
        console.error(err);
        return null;
      }
    }));
  commitmentBlockedStatusTokens.value = values.filter(Boolean);
};

const createCommitment = () => {
  const invoiceId = props.invoiceId;
  close();
  return navigateTo({
    path: '/billing/commitment-deposits/add',
    query: { invoice_id: invoiceId },
  });
};

const loadPaymentTypes = async () => {
  try {
    const response = await $ConfiglistApiService.getAll('contract/contract-payment-type');
    paymentTypes.value = [];
    (response.results || []).forEach((paymentType) => {
      if (paymentType.token != 'DIRECT_DEBIT' && paymentType.token != 'ELECTRONIC_INVOICE') {
        paymentTypes.value.push({
          id: paymentType.id,
          name: paymentType.name,
          token: paymentType.token,
        });
      }
    });
    if (!hasBalance.value) {
      paymentTypes.value = paymentTypes.value.filter((paymentType) => paymentType.token != 'BALANCE');
    }
  } catch (err) {
    console.error(err);
  }
};

const close = () => {
  isOpen.value = false;
  paymentDate.value = null;
  paymentMethod.value = null;
  cashDelivered.value = null;
  paymentTypes.value = [];
  invoice.value = null;
  pendingPayments.value = null;
  emit('close');
};

const open = async () => {
  if (loading.value) return;
  loading.value = true;
  try {
    // Si el detall rebut no porta l'import pendent (p. ex. ve d'una llista),
    // es torna a llegir.
    invoice.value = props.data?.left_to_pay !== undefined
      ? props.data
      : await $InvoiceApiService.getDetail(props.invoiceId);
    paymentMethod.value = null;
    paymentDate.value = format(new Date(), 'yyyy-MM-dd');
    await loadSkippedPaymentStatusTokens();
    await loadCommitmentBlockedStatusTokens();
    await loadPaymentTypes();
    try {
      pendingPayments.value = await getUnpaidPayments();
    } catch (err) {
      console.error(err);
      pendingPayments.value = null;
    }
    isOpen.value = true;
  } catch (err) {
    console.error(err);
    toast.error(t('common.error'));
  } finally {
    loading.value = false;
  }
};

const getUnpaidPayments = async () => {
  const response = await $PaymentApiService.getAll('', [], 1, null, false, props.invoiceId);
  const payments = response.results || [];
  return payments.filter((payment) => {
    if (payment.is_excluded) return false;
    if (payment.is_active === false) return false;
    const statusToken = payment.status?.token;
    if (statusToken && skippedPaymentStatusTokens.value.includes(statusToken)) return false;
    return true;
  });
};

const pay = async () => {
  if (paying.value || insufficientBalance.value || insufficientCash.value) return;

  if (paymentDate.value && invoiceIssueDate.value && paymentDate.value < invoiceIssueDate.value) {
    toast.error(t('warning_block.warning_payment_date_before_invoice_issue_date'));
    paymentDate.value = invoiceIssueDate.value;
    return;
  }

  if (!confirm(t('confirmation_text_block.confirm_short_pay_payment'))) return;

  // Es capturen les dades abans de la primera espera: si es tanca o es torna a
  // obrir el modal mentre es cobra, l'operació en curs segueix amb aquestes.
  const operation = {
    paymentDate: paymentDate.value,
    paymentMethod: paymentMethod.value,
    isPiggyContract: isPiggyContract.value,
    isBalance: selectedPaymentType.value?.token == 'BALANCE',
  };

  paying.value = true;
  // Rebuts ja cobrats en aquesta operació: cada cobrament és una petició i una
  // transacció pròpia, així que un 409 posterior no desfà els anteriors.
  let collectedCount = 0;
  try {
    const unpaidPayments = await getUnpaidPayments();
    if (!unpaidPayments.length) {
      toast.warning(t('common.no_records'));
      return;
    }

    for (const payment of unpaidPayments) {
      await $PaymentApiService.manualPayment({
        id: payment.id,
        payment_date: operation.paymentDate,
        is_piggy_contract: operation.isPiggyContract,
        payment_method: operation.paymentMethod,
        amount: operation.isBalance ? payment.amount : null,
      });
      collectedCount += 1;
    }

    toast.success(t('common.correct_save'));
    close();
    emit('paid');
  } catch (err) {
    console.error(err);
    if (err?.data?.code === 'payment_already_settled' || err?.status === 409 || err?.response?.status === 409) {
      // El rebut ja no es pot cobrar (l'OV o una altra pantalla l'ha cobrat, o
      // és anul·lat). Si abans ja se n'havia cobrat algun, es diu que cal revisar el pendent.
      toast.warning(collectedCount > 0
        ? t('warning_block.warning_payment_partially_settled', { count: collectedCount })
        : t('warning_block.warning_payment_already_settled'));
      close();
      emit('paid');
    } else {
      // Si ja s'havien cobrat rebuts, es torna a llegir el pendent perquè el
      // canvi i l'efectiu es calculin sobre el que queda realment per cobrar.
      if (collectedCount > 0) {
        try {
          pendingPayments.value = await getUnpaidPayments();
        } catch (reloadErr) {
          console.error(reloadErr);
        }
      }
      toast.error(err?.data?.error || t('common.error'));
    }
  } finally {
    paying.value = false;
  }
};

watch(paymentDate, () => {
  if (dateCheckTimeout) clearTimeout(dateCheckTimeout);
  dateCheckTimeout = setTimeout(() => {
    if (paymentDate.value && invoiceIssueDate.value && paymentDate.value < invoiceIssueDate.value) {
      toast.warning(t('warning_block.warning_payment_date_before_invoice_issue_date'));
      paymentDate.value = invoiceIssueDate.value;
    }
    dateCheckTimeout = null;
  }, 1000);
});

defineExpose({ open, loading });
</script>

<template>
  <Teleport to="body">
    <div v-if="isOpen" class="fixed inset-0 z-[120] flex items-center justify-center overflow-y-auto bg-black bg-opacity-50"
      @click="close">
      <div class="bg-white rounded-lg shadow-xl p-6 max-w-lg w-full mx-4 my-auto relative" @click.stop>
        <button @click="close" class="absolute top-4 right-4 text-gray-500 hover:text-gray-700">
          <Icon name="fa6-solid:xmark" class="text-xl" />
        </button>
        <div>
          <div v-if="settlementInvoices.length"
            class="rounded bg-orange-50 border border-orange-200 p-2 mb-3 mr-8 text-sm text-orange-600">
            {{ t('billing_block.settlement_joint_payment', {
              invoices: settlementInvoices.map((other) => other.serie_final).join(', '),
              total: formatMoneyWithCurrency(settlementTotal)
            }) }}
          </div>
          <label class="block font-medium text-slate-500">{{ t('billing_block.payment_date') }}</label>
          <div class="pb-4 rounded-lg text-left max-h-[60vh] overflow-y-auto">
            <AtomsInputDate v-model="paymentDate" label="" class="mb-2"
              :invalid="paymentDate == null || paymentDate == ''" />
          </div>
          <label class="block font-medium text-slate-500">{{ $t('common.select') }} {{ t('common.payment_method')
          }}</label>
          <div class="max-w-xl my-2">
            <select v-model="paymentMethod" class="w-full text-base border border-gray-300 rounded p-2"
              id="invoice_manual_payment_method">
              <option value="" selected="selected">-- {{ $t('common.select') }} {{ t('common.payment_method') }}
              </option>
              <option v-for="paymentType in paymentTypes" :value="paymentType.id" :key="paymentType.id">
                {{ paymentType.name }}
              </option>
            </select>
            <div v-if="selectedPaymentType?.token == 'BALANCE'" class="flex items-center justify-between gap-2 mt-2">
              <div>
                <label class="block font-medium text-slate-500 mb-2">{{ t('common.liquidate') }}</label>
                <input type="number" :disabled="true" :value="leftToPay" class="input">
              </div>
              <div class="flex self-end">
                <div class="flex items-center gap-2 p-2 rounded border border-slate-300 w-fit">
                  <Icon name="fa6-solid:piggy-bank" class="text-slate-400" />
                  <span class="text-slate-500">
                    {{ t('contract_block.available_balance') }}
                  </span>
                  <span class="text-green-600 font-bold">
                    {{ formatMoneyWithCurrency(availableBalance) }}
                  </span>
                </div>
              </div>
            </div>
            <div v-if="insufficientBalance" class="mt-3 p-3 rounded border border-amber-300 bg-amber-50 text-sm text-amber-800"
              id="invoice_manual_payment_insufficient_balance">
              <p>
                {{ t('informative_block.info_balance_does_not_cover_invoice', {
                  balance: formatMoneyWithCurrency(availableBalance),
                  amount: formatMoneyWithCurrency(leftToPay),
                }) }}
              </p>
              <button v-if="canCreateCommitment" type="button" class="button-secondary mt-2" @click="createCommitment">
                <Icon name="fa6-solid:hand-holding-dollar" class="display-inline mr-2" />
                {{ t('claim_block.new_commitment_deposit') }}
              </button>
            </div>
            <div v-if="selectedPaymentType?.token != 'BALANCE'" class="mt-2">
              <label class="block font-medium text-slate-500 mb-2">{{ t('billing_block.total_to_pay') }}</label>
              <input type="number" :disabled="true" :value="leftToPay" class="input">
            </div>
            <div v-if="isCash" class="mt-3 flex items-start gap-4" id="invoice_manual_payment_cash">
              <div>
                <label class="block font-medium text-slate-500 mb-2">{{ t('billing_block.cash_delivered') }}</label>
                <input type="number" min="0" step="0.01" v-model="cashDelivered" class="input"
                  id="invoice_manual_payment_cash_delivered">
              </div>
              <div>
                <label class="block font-medium text-slate-500 mb-2">{{ t('billing_block.cash_change_to_return') }}</label>
                <input type="text" :disabled="true" class="input" id="invoice_manual_payment_cash_change"
                  :value="cashChange === null || cashChange < 0 ? '' : formatMoneyWithCurrency(cashChange)">
              </div>
            </div>
            <p v-if="isCash && cashDeliveredAmount === null" class="mt-2 text-sm text-slate-500"
              id="invoice_manual_payment_cash_hint">
              {{ t('billing_block.cash_empty_hint') }}
            </p>
          </div>
        </div>
        <div class="flex justify-end">
          <button class="button-primary flex items-center justify-center gap-2" @click="pay"
            :disabled="paying || insufficientBalance || insufficientCash || !paymentDate || !paymentMethod || paymentMethod == ''">
            <Icon v-if="paying" name="fa6-solid:spinner" class="animate-spin" />
            <span v-if="!paying">{{ $t('common.save') }}</span>
            <span v-else>{{ $t('common.processing') }}</span>
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>
