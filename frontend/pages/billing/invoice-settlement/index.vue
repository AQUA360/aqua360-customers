<script setup>
import { ref, computed, onMounted } from 'vue';
import { useRoute } from 'vue-router';
import debounce from 'lodash.debounce';
import { useI18n } from 'vue-i18n';
import { formatDate } from '~/utils/date';
import { formatMoneyWithCurrency } from '~/utils/money';
import H1 from '~/components/atoms/H1.vue';
import FilterSelect from '~/components/atoms/FilterSelect.vue';
import Pagination from '~/components/molecules/Pagination.vue';
import DataTable from '~/components/organisms/DataTable.vue';
import { useConfigStore } from '~/stores/useConfigStore';

const { t } = useI18n();
const route = useRoute();
const configStore = useConfigStore();
const { $apiManager } = useNuxtApp();
const config = useRuntimeConfig();
const apiUrl = `${config.public.apiHost}/billing/invoice-settlement/`;

const items = ref([]);
const pending = ref(true);
const error = ref(null);
const searchInput = ref('');
const sortBy = ref(null);
const sortDesc = ref(false);

const billingOptions = ref([]);
const selectedBilling = ref([]);
const billingsLoaded = ref(false);
const selectedIssueDate = ref([]);
const issueDate = ref({});

const selected = ref(null);
const showRegion = ref(false);

const pagination = ref({ page: 1, perPage: 50, total: 0, totalPages: 0, previous: null, next: null });

const getData = async () => {
  pending.value = true;
  error.value = null;
  const params = new URLSearchParams({ page: pagination.value.page });
  if (searchInput.value) params.set('search', searchInput.value);
  if (selectedBilling.value[0]) params.set('billing', selectedBilling.value[0].id);
  if (issueDate.value?.start_date) params.set('start_issue_date', issueDate.value.start_date);
  if (issueDate.value?.end_date) params.set('end_issue_date', issueDate.value.end_date);
  if (sortBy.value) params.set('ordering', `${sortDesc.value ? '-' : ''}${sortBy.value}`);
  try {
    const data = await $apiManager.fetch(`${apiUrl}?${params}`, 'GET');
    items.value = data.results;
    Object.assign(pagination.value, {
      total: data.count,
      totalPages: Math.ceil(data.count / pagination.value.perPage),
      previous: data.previous,
      next: data.next,
    });
  } catch (err) {
    error.value = err;
  } finally {
    pending.value = false;
  }
};

const getBillings = async () => {
  try {
    billingOptions.value = await $apiManager.fetch(`${apiUrl}billings/`, 'GET');
  } catch (err) {
    console.error(err);
  }
};

const reload = () => {
  pagination.value.page = 1;
  getData();
};

const handleSearch = debounce(reload, 300);

const handleBillingChange = (value) => {
  selectedBilling.value = value;
  reload();
};

const handleIssueDateChange = (value) => {
  issueDate.value = value;
  reload();
};

const handlePageChange = (page) => {
  pagination.value.page = page;
  getData();
};

const handleSort = (key) => {
  sortDesc.value = sortBy.value === key ? !sortDesc.value : false;
  sortBy.value = key;
  getData();
};

const resetFilters = () => {
  searchInput.value = '';
  selectedBilling.value = [];
  selectedIssueDate.value = [];
  issueDate.value = {};
  reload();
};

const showDetail = (item) => {
  selected.value = item;
  showRegion.value = true;
};

const invoiceNumbers = (item) => item.invoices.map((invoice) => invoice.serie_final || invoice.token).join(', ');

const tableColumns = computed(() => [
  { key: 'serie', label: t('common.identification'), sortKey: 'serie_final', width: 130, min: 110, priority: 1, removable: false },
  { key: 'issue_date', label: t('common.date'), sortKey: 'issue_date', width: 82, min: 78, priority: 2 },
  { key: 'holder', label: t('contract_block.holder'), sortKey: 'customer_token_final', width: 180, grow: 3, min: 130, priority: 1 },
  { key: 'contract', label: t('contract'), width: 95, min: 80, priority: 2 },
  { key: 'billing', label: t('billing'), width: 180, grow: 2, min: 120, priority: 3 },
  { key: 'invoices', label: t('invoices'), width: 180, grow: 2, min: 120, priority: 3 },
  { key: 'total_final', label: t('billing_block.total_invoice'), sortKey: 'total_final', width: 100, min: 85, priority: 2 },
  { key: 'left_to_pay', label: t('billing_block.total_to_pay'), sortKey: 'left_to_pay', width: 100, min: 85, priority: 1 },
  { key: 'payment_type', label: t('payment_types'), width: 110, min: 80, grow: 1, priority: 3 },
  { key: 'status', label: t('common.status'), width: 110, min: 90, priority: 1 },
  { key: 'due_date', label: t('common.due_date'), sortKey: 'due_date', width: 82, min: 78, priority: 2 },
]);

const rowClass = (item) => ({ 'bg-yellow-50': showRegion.value && item.id === selected.value?.id });

onMounted(async () => {
  await configStore.fetchInvoiceSettlementEnabled();
  if (!configStore.invoiceSettlementEnabled) return navigateTo('/');
  await getBillings();
  // Enllaç des d'una facturació: ?billing=ID
  const fromRoute = billingOptions.value.find((billing) => String(billing.id) === String(route.query.billing));
  if (fromRoute) selectedBilling.value = [fromRoute];
  billingsLoaded.value = true;
  await getData();
});
</script>

<template>
  <div id="wrapper" class="text-base">
    <H1 class="mb-2">{{ t('invoice_settlements') }}</H1>

    <form role="search" class="mb-3 text-base border-b border-gray-400 flex gap-4 items-center"
      @submit.prevent="reload">
      <span class="input-group flex items-center gap-2 w-60">
        <Icon name="fa6-solid:magnifying-glass" class="text-slate-500" />
        <input v-model="searchInput" @input="handleSearch" type="text" name="search"
          :placeholder="t('dashboard.search')" class="w-full p-1 rounded-md focus:outline-none" autocomplete="off" />
      </span>

      <div class="h-8 w-px bg-gray-300"></div>

      <FilterSelect v-if="billingsLoaded" :plain="true" :options="billingOptions" :filters="selectedBilling"
        :multiple="false" :placeholder="t('all_billings')" @update:modelValue="handleBillingChange">
        <template #icon>
          <Icon name="fa6-solid:clipboard" class="text-md ml-2 mr-1" size="10px" />
        </template>
      </FilterSelect>

      <FilterSelect :plain="true" :datePick="true" :filters="selectedIssueDate"
        :placeholder="t('billing_block.sel_issue_date')" @update:modelValue="handleIssueDateChange">
        <template #icon>
          <Icon name="fa6-solid:calendar" class="text-md ml-2 mr-1" size="10px" />
        </template>
      </FilterSelect>

      <button type="button" class="px-2 py-1 hover:bg-slate-300 rounded" title="reset" @click="resetFilters">
        <Icon name="fa6-solid:rotate-right" class="text-slate-500" />
      </button>
    </form>

    <DataTable table-key="invoice-settlements" :columns="tableColumns" :items="items" :row-class="rowClass"
      :current-sort-by="sortBy" :sort-desc="sortDesc" :height-offset="240" :pending="pending" :error="error"
      :is-empty="items.length === 0" @sort="handleSort" @retry="getData">
      <template #cell-serie="{ item }">
        <button class="text-sky-500 text-nowrap text-left w-full truncate" @click="showDetail(item)">
          {{ item.serie_final || `#${item.id}` }}
        </button>
      </template>
      <template #cell-issue_date="{ item }">{{ item.issue_date ? formatDate(item.issue_date) : '' }}</template>
      <template #cell-holder="{ item }">
        <span class="truncate" :title="item.customer_token_final">{{ item.customer_final }}</span>
      </template>
      <template #cell-contract="{ item }">{{ item.contract_token || '-' }}</template>
      <template #cell-billing="{ item }">
        <span class="truncate" :title="item.billing_name">{{ item.billing_name || '-' }}</span>
      </template>
      <template #cell-invoices="{ item }">
        <span class="truncate" :title="invoiceNumbers(item)">{{ invoiceNumbers(item) }}</span>
      </template>
      <template #cell-total_final="{ item }">{{ formatMoneyWithCurrency(item.total_final) }}</template>
      <template #cell-left_to_pay="{ item }">{{ formatMoneyWithCurrency(item.left_to_pay) }}</template>
      <template #cell-payment_type="{ item }">
        <span class="truncate text-sm">{{ item.payment_type_final }}</span>
      </template>
      <template #cell-status="{ item }">
        <AtomsColorBadge v-if="item.status_name" :value="item.status_name" :color="item.status_color" />
      </template>
      <template #cell-due_date="{ item }">{{ item.due_date ? formatDate(item.due_date) : '' }}</template>
    </DataTable>
    <div id="list__footer">
      <Pagination v-if="items.length > 0" :pagination="pagination" @update:page="handlePageChange" />
    </div>
  </div>

  <div role="region" id="right_page"
    class="fixed h-full w-[55%] border-l border-gray-100 top-0 right-0 transition-all duration-500 ease py-2 text-base bg-white overflow-y-auto"
    :class="showRegion ? 'translate-x-0' : 'translate-x-full'">
    <div class="mb-3 px-3">
      <button @click="showRegion = false" class="px-2 py-1 text-sky-500 hover:bg-slate-200 active:bg-slate-300">
        <Icon name="fa6-solid:angles-right" class="text-slate-500" />
      </button>
    </div>
    <div v-if="selected" class="px-10">
      <H1 class="mb-2">{{ t('invoice_settlement') }} {{ selected.serie_final || `#${selected.id}` }}</H1>
      <dl class="grid grid-cols-2 gap-2 mb-4">
        <dt class="text-slate-500">{{ t('contract_block.holder') }}</dt>
        <dd>{{ selected.customer_final }} {{ selected.customer_token_final }}</dd>
        <dt class="text-slate-500">{{ t('contract') }}</dt>
        <dd>{{ selected.contract_token || '-' }}</dd>
        <dt class="text-slate-500">{{ t('billing') }}</dt>
        <dd>{{ selected.billing_name || '-' }}</dd>
        <dt class="text-slate-500">{{ t('billing_block.total_invoice') }}</dt>
        <dd>{{ formatMoneyWithCurrency(selected.total_final) }}</dd>
        <dt class="text-slate-500">{{ t('billing_block.total_to_pay') }}</dt>
        <dd>{{ formatMoneyWithCurrency(selected.left_to_pay) }}</dd>
      </dl>

      <h2 class="font-semibold mb-1">{{ t('invoices') }}</h2>
      <ul class="divide-y border-y">
        <li v-for="invoice in selected.invoices" :key="invoice.id" class="flex justify-between gap-3 py-1">
          <NuxtLink :to="`/billing/invoice/?id=${invoice.id}`" class="text-sky-500">
            {{ invoice.serie_final || invoice.token }}
          </NuxtLink>
          <span class="grow truncate">{{ invoice.company_name }}</span>
          <span>{{ formatMoneyWithCurrency(invoice.total_final) }}</span>
        </li>
      </ul>
    </div>
  </div>
</template>
