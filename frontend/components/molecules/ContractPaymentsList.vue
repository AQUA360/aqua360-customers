<script setup>
import { ref, onMounted, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { formatDate } from '~/utils/date';
import { formatMoneyWithCurrency } from '~/utils/money';
import AppLoading from '~/components/atoms/AppLoading.vue';

const props = defineProps({
  contract_id: { type: [Number, String], required: true },
});
const emit = defineEmits(['show-detail', 'update:count']);

const { t } = useI18n();
const { $JoinedPaymentApiService } = useNuxtApp();

const loading = ref(true);
const grouped = ref([]);
const alone = ref([]);
const groupedOpen = ref(true);
const aloneOpen = ref(true);
const loadError = ref(false);

const load = async () => {
  loading.value = true;
  loadError.value = false;
  try {
    const data = await $JoinedPaymentApiService.getContractPayments(props.contract_id);
    grouped.value = data?.grouped || [];
    alone.value = data?.alone || [];
    const groupedCount = grouped.value.reduce((acc, group) => acc + group.payments.length, 0);
    emit('update:count', groupedCount + alone.value.length);
  } catch (err) {
    console.error(err);
    grouped.value = [];
    alone.value = [];
    loadError.value = true;
  } finally {
    loading.value = false;
  }
};

const getOriginType = (payment) => {
  if (payment.is_budget) return t('contract_block.payments_budget');
  if (payment.invoice) return t('invoice');
  if (payment.commitment_deposit) return t('claim_block.pay_commitments');
  return '-';
};
const getInvoiceToken = (payment) => payment.invoice?.serie_final || payment.invoice?.token || '-';

const openPayment = (payment) => {
  emit('show-detail', 'PaymentRegion', payment.id);
};

const openInvoice = (payment) => {
  if (payment.invoice) emit('show-detail', 'InvoiceRegion', payment.invoice.id);
};

onMounted(load);
watch(() => props.contract_id, load);
</script>

<template>
  <AppLoading v-if="loading" />
  <div v-else-if="loadError" class="rounded-lg border border-dashed border-red-300 p-4 text-sm text-slate-600">
    <p>{{ t('common.error') }}</p>
    <button type="button" class="mt-1 text-sky-500 underline hover:no-underline" @click="load">
      {{ t('common.load_again') }}
    </button>
  </div>
  <div v-else class="space-y-6">
    <!-- Agrupats -->
    <div>
      <button type="button" class="flex items-center gap-2 mb-2 text-sm font-semibold text-slate-700"
        @click="groupedOpen = !groupedOpen">
        <Icon name="fa6-solid:angle-down" class="text-slate-500 transition-transform duration-200"
          :class="{ '-rotate-90': !groupedOpen }" />
        {{ t('contract_block.payments_grouped') }}
        <span class="font-normal text-slate-500">({{ grouped.length }})</span>
      </button>
      <template v-if="groupedOpen">
        <div v-if="grouped.length === 0" class="rounded-lg border border-dashed border-slate-300 p-4 text-sm text-slate-500">
          {{ t('contract_block.payments_no_grouped') }}
        </div>
        <div v-for="group in grouped" :key="group.joined_payment.id" class="mb-4 border border-slate-200 rounded">
          <div class="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 bg-slate-50 text-sm">
            <span class="font-semibold text-slate-900">{{ group.joined_payment.token }}</span>
            <AtomsRedirectButton :id="group.joined_payment.id" :path="'/billing/joined-payments/'" />
            <span class="text-slate-500">{{ group.payments.length }} {{ t('contract_block.payments_tab').toLowerCase() }}</span>
            <span class="font-semibold text-slate-700">{{ formatMoneyWithCurrency(group.joined_payment.total_final) }}</span>
            <AtomsColorBadge :value="group.joined_payment.status || '-'" :color="group.joined_payment.status_color" />
            <span class="text-slate-500">{{ t('common.due_date') }}: {{ group.joined_payment.due_date ? formatDate(group.joined_payment.due_date) : '-' }}</span>
          </div>
          <div class="px-2 pb-2">
          <div class="mt-2 overflow-hidden rounded">
          <table class="min-w-full table-fixed text-sm text-slate-800">
            <thead>
              <tr class="bg-gray-100 border-b text-left">
              <th class="p-2 w-[14%]">{{ t('common.due_date') }}</th>
              <th class="p-2 w-[18%]">{{ t('common.identification') }}</th>
              <th class="p-2 w-[22%]">{{ t('invoice') }}</th>
              <th class="p-2 w-[18%]">{{ t('common.type') }}</th>
              <th class="p-2 w-[14%]">{{ t('common.status') }}</th>
              <th class="p-2 w-[14%] text-right">{{ t('common.total') }}</th>
            </tr>
            </thead>
            <tbody>
              <tr v-for="payment in group.payments" :key="payment.id" class="border-b last:border-b-0">
                <td class="p-2">{{ payment.due_date ? formatDate(payment.due_date) : '-' }}</td>
                <td class="p-2">
                    <button v-if="payment.token" type="button" class="text-start text-sky-500 underline whitespace-nowrap"
                      @click="openPayment(payment)">{{ payment.token }}</button>
                    <span v-else>-</span>
                  </td>
                <td class="p-2">
                  <div v-if="payment.invoice" class="flex items-center gap-2">
                    <button type="button" class="text-start text-sky-500 underline whitespace-nowrap"
                      @click="openInvoice(payment)">{{ getInvoiceToken(payment) }}</button>
                    <AtomsRedirectButton :id="payment.invoice.id" :path="'/billing/invoice/'" />
                  </div>
                  <span v-else>-</span>
                </td>
                <td class="p-2">{{ getOriginType(payment) }}</td>
                <td class="p-2"><AtomsColorBadge :value="payment.status?.name || '-'" :color="payment.status?.color" /></td>
                <td class="p-2 text-right">{{ formatMoneyWithCurrency(payment.amount) }}</td>
              </tr>
            </tbody>
          </table>
          </div>
          </div>
        </div>
      </template>
    </div>

    <!-- Sols -->
    <div>
      <button type="button" class="flex items-center gap-2 mb-2 text-sm font-semibold text-slate-700"
        @click="aloneOpen = !aloneOpen">
        <Icon name="fa6-solid:angle-down" class="text-slate-500 transition-transform duration-200"
          :class="{ '-rotate-90': !aloneOpen }" />
        {{ t('contract_block.payments_single') }}
        <span class="font-normal text-slate-500">({{ alone.length }})</span>
      </button>
      <template v-if="aloneOpen">
        <div v-if="alone.length === 0" class="rounded-lg border border-dashed border-slate-300 p-4 text-sm text-slate-500">
          {{ t('contract_block.payments_no_single') }}
        </div>
        <div v-else class="overflow-hidden rounded border border-slate-200">
        <table class="min-w-full table-fixed text-sm text-slate-800">
          <thead>
            <tr class="bg-gray-100 border-b text-left">
              <th class="p-2 w-[14%]">{{ t('common.due_date') }}</th>
              <th class="p-2 w-[18%]">{{ t('common.identification') }}</th>
              <th class="p-2 w-[22%]">{{ t('invoice') }}</th>
              <th class="p-2 w-[18%]">{{ t('common.type') }}</th>
              <th class="p-2 w-[14%]">{{ t('common.status') }}</th>
              <th class="p-2 w-[14%] text-right">{{ t('common.total') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="payment in alone" :key="payment.id" class="border-b last:border-b-0">
              <td class="p-2">{{ payment.due_date ? formatDate(payment.due_date) : '-' }}</td>
              <td class="p-2">
                    <button v-if="payment.token" type="button" class="text-start text-sky-500 underline whitespace-nowrap"
                      @click="openPayment(payment)">{{ payment.token }}</button>
                    <span v-else>-</span>
                  </td>
              <td class="p-2">
                <div v-if="payment.invoice" class="flex items-center gap-2">
                  <button type="button" class="text-start text-sky-500 underline whitespace-nowrap"
                    @click="openInvoice(payment)">{{ getInvoiceToken(payment) }}</button>
                  <AtomsRedirectButton :id="payment.invoice.id" :path="'/billing/invoice/'" />
                </div>
                <span v-else>-</span>
              </td>
              <td class="p-2">{{ getOriginType(payment) }}</td>
              <td class="p-2"><AtomsColorBadge :value="payment.status?.name || '-'" :color="payment.status?.color" /></td>
              <td class="p-2 text-right">{{ formatMoneyWithCurrency(payment.amount) }}</td>
            </tr>
          </tbody>
        </table>
        </div>
      </template>
    </div>
  </div>
</template>
