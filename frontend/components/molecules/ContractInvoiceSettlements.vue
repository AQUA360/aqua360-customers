<script setup>
// Liquidacions de facturació d'un contracte, amb les seves factures.
import { ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { formatDate } from '~/utils/date';
import { formatMoneyWithCurrency } from '~/utils/money';
import Pagination from '~/components/molecules/Pagination.vue';

const props = defineProps({
  contractId: { type: Number, required: true },
});

const emit = defineEmits(['show-detail', 'update:count']);

const { t } = useI18n();
const { $apiManager } = useNuxtApp();
const config = useRuntimeConfig();

const items = ref([]);
const loading = ref(true);
const failed = ref(false);
const pagination = ref({ page: 1, perPage: 50, total: 0, totalPages: 0, previous: null, next: null });

const getData = async () => {
  loading.value = true;
  failed.value = false;
  const params = new URLSearchParams({ contract: props.contractId, page: pagination.value.page });
  try {
    const data = await $apiManager.fetch(`${config.public.apiHost}/billing/invoice-settlement/?${params}`, 'GET');
    items.value = data.results;
    Object.assign(pagination.value, {
      total: data.count,
      totalPages: Math.ceil(data.count / pagination.value.perPage),
      previous: data.previous,
      next: data.next,
    });
    emit('update:count', data.count);
  } catch (error) {
    console.error(error);
    failed.value = true;
  } finally {
    loading.value = false;
  }
};

const handlePageChange = (page) => {
  pagination.value.page = page;
  getData();
};

watch(() => props.contractId, () => {
  pagination.value.page = 1;
  getData();
}, { immediate: true });
</script>

<template>
  <div>
    <div v-if="loading" class="flex justify-center items-center my-5">
      <Icon name="fa6-solid:spinner" class="animate-spin text-2xl text-slate-500" />
      <span class="ml-2">{{ t('common.loading') }}...</span>
    </div>
    <button v-else-if="failed" type="button" class="button-default-xs" @click="getData">
      <Icon name="fa6-solid:rotate-right" />
    </button>
    <div v-else-if="!items.length" class="footering text-slate-500 p-2">{{ t('common.no_records') }}</div>

    <template v-else>
      <div v-for="settlement in items" :key="settlement.id" class="mb-3 border border-slate-200 rounded">
        <div class="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 bg-slate-50 text-sm">
          <button type="button" class="font-semibold text-sky-500"
            @click="emit('show-detail', 'InvoiceSettlementRegion', settlement.id)">
            {{ settlement.serie_final || `#${settlement.id}` }}
          </button>
          <span v-if="settlement.issue_date" class="text-slate-500">{{ formatDate(settlement.issue_date) }}</span>
          <span class="grow truncate text-slate-500">{{ settlement.billing_name }}</span>
          <AtomsColorBadge v-if="settlement.status_name" :value="settlement.status_name"
            :color="settlement.status_color" />
          <span class="font-semibold text-slate-700">{{ formatMoneyWithCurrency(settlement.total_final) }}</span>
          <span class="text-slate-500">{{ t('billing_block.total_to_pay') }}:
            {{ formatMoneyWithCurrency(settlement.left_to_pay) }}</span>
        </div>
        <ul class="divide-y divide-slate-100 px-3 text-sm">
          <li v-for="invoice in settlement.invoices" :key="invoice.id" class="flex justify-between gap-3 py-1">
            <button type="button" class="text-sky-500 text-left" @click="emit('show-detail', 'InvoiceRegion', invoice.id)">
              {{ invoice.serie_final || invoice.token }}
            </button>
            <span class="grow truncate">{{ invoice.company_name }}</span>
            <span>{{ formatMoneyWithCurrency(invoice.total_final) }}</span>
          </li>
        </ul>
      </div>
      <Pagination v-if="pagination.totalPages > 1" :pagination="pagination" @update:page="handlePageChange" />
    </template>
  </div>
</template>
