<script setup>
import { ref, reactive, computed, watch, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';
import { useNuxtApp } from '#app';
import { formatMoney } from '~/utils/money';
import Date from '~/components/atoms/Date.vue';
import ColorBadge from '~/components/atoms/ColorBadge.vue';
import Pagination from '~/components/molecules/Pagination.vue';
import ContractRegion from './ContractRegion.vue';
import InvoiceRegion from './InvoiceRegion.vue';

const props = defineProps({
  request: Object,
  contracts: {
    type: Array,
    default: () => []
  }
});

const { t } = useI18n();
const toast = useToast();
const emit = defineEmits(['close', 'show-detail', 'change']);
const { $ClaimRequestApiService, $ConfigProjectApiService } = useNuxtApp();

const PER_PAGE = 25;

const loading = ref(false);
const searchInput = ref(null);
const localContracts = ref([]);
const expandedContracts = ref(new Set());
// Per defecte es manté el comportament d'abans: sense exclosos ni vulnerables
const filters = reactive({
  search: '',
  vulnerability: 'none', // all | only | none
  exclusion: 'active', // all | active | excluded
  payments: 'all', // all | with | without
  status: '',
  holder: '',
  amountMin: '',
  amountMax: '',
  useType: '',
  clientType: '',
  category: ''
});
const clearedFilters = {
  search: '', vulnerability: 'all', exclusion: 'all', payments: 'all',
  status: '', holder: '', amountMin: '', amountMax: '', useType: '', clientType: '', category: ''
};
const clearFilters = () => Object.assign(filters, clearedFilters);
const loadingContractId = ref(null);
const page = ref(1);
const paymentStatusPaidToken = ref(null);

const showRegion = ref(false);
const isSubRegionOpen = ref(false);
const showRegionDetailComponent = ref(null);
const regionDetailId = ref(null);

const isClaimPaymentPaid = (claimPayment) =>
  Boolean(
    paymentStatusPaidToken.value
    && claimPayment?.payment?.status?.token === paymentStatusPaidToken.value
  );

const getContractPaidPayments = (contract) =>
  (contract.claim_payments || []).filter(isClaimPaymentPaid);

const getContractAmount = (contract) =>
  (contract.claim_payments || []).reduce(
    (acc, curr) => (curr.payment ? acc + parseFloat(curr.payment.amount) : acc),
    0
  );

const toggleContract = (contractId) => {
  if (expandedContracts.value.has(contractId)) {
    expandedContracts.value.delete(contractId);
  } else {
    expandedContracts.value.add(contractId);
  }
};

const isContractExpanded = (contractId) => expandedContracts.value.has(contractId);

const showDetail = (component, id) => {
  closeAllRegions();
  showRegionDetailComponent.value = component;
  regionDetailId.value = id;
  showRegion.value = true;
  emit('show-detail', true);
};

// Des del detall es pot bloquejar la factura: es recarrega la llista i la gestió
const handleInvoiceChanged = async () => {
  await loadContracts();
  emit('change', false);
};

const loadContracts = async () => {
  loading.value = true;
  try {
    const response = await $ClaimRequestApiService.getContracts(props.request.id);
    localContracts.value = response;
  } catch (error) {
    toast.error(t('common.error_load'));
    console.error(error);
  } finally {
    loading.value = false;
  }
};

const optionKey = (item) => item?.id ?? item?.name;

// Opcions dels selectors: només els valors que tenen els contractes de la gestió
const buildOptions = (field) => {
  const options = new Map();
  (localContracts.value.results || []).forEach(contract => {
    const item = contract[field];
    if (item && !options.has(optionKey(item))) options.set(optionKey(item), item.name);
  });
  return [...options].map(([value, label]) => ({ value, label })).sort((a, b) => String(a.label).localeCompare(String(b.label)));
};
const statusOptions = computed(() => buildOptions('status'));
const useTypeOptions = computed(() => buildOptions('use_type'));
const clientTypeOptions = computed(() => buildOptions('client_type'));
const categoryOptions = computed(() => buildOptions('category'));

// Els imports es comparen en cèntims enters: la suma en coma flotant (10.10 + 20.20) no dóna exactament 30.30
const toCents = (value) => Math.round(Number(value) * 100);
const toNumber = (value) => (value === '' || value === null || value === undefined ? null : Number(value));

const matchesFilters = (contract) => {
  const f = filters;

  if (f.exclusion === 'active' && contract.is_excluded) return false;
  if (f.exclusion === 'excluded' && !contract.is_excluded) return false;

  if (f.vulnerability === 'only' && !contract.holder_vulnerability_level) return false;
  if (f.vulnerability === 'none' && contract.holder_vulnerability_level) return false;

  const paid = getContractPaidPayments(contract).length > 0;
  if (f.payments === 'with' && !paid) return false;
  if (f.payments === 'without' && paid) return false;

  if (f.status !== '' && optionKey(contract.status) !== f.status) return false;
  if (f.useType !== '' && optionKey(contract.use_type) !== f.useType) return false;
  if (f.clientType !== '' && optionKey(contract.client_type) !== f.clientType) return false;
  if (f.category !== '' && optionKey(contract.category) !== f.category) return false;

  const min = toNumber(f.amountMin);
  const max = toNumber(f.amountMax);
  if (min !== null || max !== null) {
    const amount = getContractAmount(contract);
    if (min !== null && toCents(amount) < toCents(min)) return false;
    if (max !== null && toCents(amount) > toCents(max)) return false;
  }

  if (f.holder) {
    const holder = f.holder.toLowerCase();
    const holderText = `${contract.holder_name} ${contract.holder_surname} ${contract.holder_token || ''}`.toLowerCase();
    if (!holderText.includes(holder)) return false;
  }

  if (f.search) {
    const query = f.search.toLowerCase();
    const fullName = `${contract.holder_name} ${contract.holder_surname}`.toLowerCase();
    if (!(fullName.includes(query)
      || (contract.holder_token?.toLowerCase() || '').includes(query)
      || (contract.token?.toLowerCase() || '').includes(query))) return false;
  }

  return true;
};

const filteredContracts = computed(() => (localContracts.value.results || []).filter(matchesFilters));

// Resum dels filtres actius: cada un es pot treure amb la seva creu
const optionLabel = (options, value) => options.find(option => option.value === value)?.label ?? value;
const activeFilters = computed(() => {
  const f = filters;
  const list = [];
  const add = (key, label, reset) => list.push({ key, label, reset });
  if (f.search) add('search', `${t('dashboard.search')}: ${f.search}`, () => { f.search = ''; });
  if (f.exclusion !== 'all') {
    add('exclusion', `${t('claim_block.filter_exclusion')}: ${t(f.exclusion === 'active' ? 'claim_block.exclusion_active' : 'claim_block.exclusion_excluded')}`, () => { f.exclusion = 'all'; });
  }
  if (f.vulnerability !== 'all') {
    add('vulnerability', `${t('claim_block.filter_vulnerability')}: ${t(f.vulnerability === 'only' ? 'claim_block.vulnerability_only' : 'claim_block.vulnerability_none')}`, () => { f.vulnerability = 'all'; });
  }
  if (f.payments !== 'all') {
    add('payments', `${t('claim_block.filter_payments')}: ${t(f.payments === 'with' ? 'claim_block.payments_with_paid' : 'claim_block.payments_without_paid')}`, () => { f.payments = 'all'; });
  }
  if (f.status !== '') add('status', `${t('claim_block.filter_status')}: ${optionLabel(statusOptions.value, f.status)}`, () => { f.status = ''; });
  if (f.useType !== '') add('useType', `${t('claim_block.filter_use_type')}: ${optionLabel(useTypeOptions.value, f.useType)}`, () => { f.useType = ''; });
  if (f.clientType !== '') add('clientType', `${t('claim_block.filter_client_type')}: ${optionLabel(clientTypeOptions.value, f.clientType)}`, () => { f.clientType = ''; });
  if (f.category !== '') add('category', `${t('claim_block.filter_category')}: ${optionLabel(categoryOptions.value, f.category)}`, () => { f.category = ''; });
  if (f.holder) add('holder', `${t('claim_block.filter_holder')}: ${f.holder}`, () => { f.holder = ''; });
  if (toNumber(f.amountMin) !== null) add('amountMin', t('claim_block.amount_from', { value: f.amountMin }), () => { f.amountMin = ''; });
  if (toNumber(f.amountMax) !== null) add('amountMax', t('claim_block.amount_to', { value: f.amountMax }), () => { f.amountMax = ''; });
  return list;
});

const pagination = computed(() => {
  const total = filteredContracts.value.length;
  const totalPages = Math.max(1, Math.ceil(total / PER_PAGE) || 1);

  return {
    page: Math.min(page.value, totalPages),
    perPage: PER_PAGE,
    total,
    totalPages,
    isFiltered: activeFilters.value.length > 0
  };
});

const paginatedContracts = computed(() => {
  const start = (pagination.value.page - 1) * PER_PAGE;
  return filteredContracts.value.slice(start, start + PER_PAGE);
});

watch(filters, () => { page.value = 1; });

const handlePageChange = (newPage) => {
  page.value = newPage;
};

const exportFilteredContracts = () => $ClaimRequestApiService.exportContracts(
  filteredContracts.value.map(c => c.id),
  { claim_request_id: props.request.id }
);

// Tots els contractes d'un titular dins la gestió (no només els de la pàgina o el filtre)
const getHolderContracts = (holderId) =>
  (localContracts.value.results || []).filter(contract => contract.holder_id === holderId);
const getHolderActiveContracts = (holderId) => getHolderContracts(holderId).filter(contract => !contract.is_excluded);

// Contractes que surten amb el filtre, separats per si es poden excloure o tornar a incloure
const filteredActiveContracts = computed(() => filteredContracts.value.filter(contract => !contract.is_excluded));
const filteredExcludedContracts = computed(() => filteredContracts.value.filter(contract => contract.is_excluded));

// En una gestió finalitzada o cancel·lada no es pot excloure ni tornar a incloure: primer se n'ha de canviar l'estat
const closedStatusTokens = ref([]);
const isClaimClosed = computed(() => closedStatusTokens.value.includes(props.request?.status?.token));

const excluding = ref(false);

const sendExclusion = async (data, spinnerContractId = null) => {
  excluding.value = true;
  loadingContractId.value = spinnerContractId;
  try {
    const response = await $ClaimRequestApiService.excludeContract({ request_id: props.request.id, ...data });
    if (data.include && !response?.updated_count) {
      toast.warning(t('claim_block.info_nothing_to_include'));
    } else {
      toast.success(t(data.include ? 'claim_block.info_include_correct' : 'informative_block.info_exclude_correct'));
    }
    await loadContracts();
    emit('change', false);
  } catch (error) {
    toast.error(t('common.error'));
    console.error(error);
  } finally {
    excluding.value = false;
    loadingContractId.value = null;
  }
};

const excludeContract = async (contractId) => {
  if (!confirm(t('confirmation_text_block.confirm_exclude_contract'))) return;
  await sendExclusion({ contract_id: contractId }, contractId);
};

const includeContract = async (contractId) => {
  if (!confirm(t('claim_block.confirm_include_contract'))) return;
  await sendExclusion({ contract_id: contractId, include: true }, contractId);
};

// Exclou els contractes del titular que queden; si ja estan tots exclosos, els torna a incloure
const toggleHolder = async (contract) => {
  const active = getHolderActiveContracts(contract.holder_id).length;
  const include = active === 0;
  const count = include ? getHolderContracts(contract.holder_id).length : active;
  const message = include ? 'claim_block.confirm_include_holder' : 'claim_block.confirm_exclude_holder';
  if (!confirm(t(message, { count }))) return;
  await sendExclusion({ holder_ids: [contract.holder_id], include }, contract.id);
};

const toggleFiltered = async () => {
  const include = filteredActiveContracts.value.length === 0;
  const contractIds = (include ? filteredExcludedContracts.value : filteredActiveContracts.value).map(contract => contract.id);
  const message = include ? 'claim_block.confirm_include_filtered' : 'claim_block.confirm_exclude_filtered';
  if (!contractIds.length || !confirm(t(message, { count: contractIds.length }))) return;
  await sendExclusion({ contract_ids: contractIds, include });
};

const closeAllRegions = () => {
  showRegion.value = false;
  showRegionDetailComponent.value = null;
  regionDetailId.value = null;
  emit('show-detail', false);
};

onMounted(async () => {
  paymentStatusPaidToken.value = await $ConfigProjectApiService.get('payment_status_paid_token');
  closedStatusTokens.value = (await Promise.all([
    $ConfigProjectApiService.get('claim_request_status_finalized_token'),
    $ConfigProjectApiService.get('claim_request_status_cancelled_token'),
  ])).filter(Boolean);
  await loadContracts();
  searchInput.value?.focus();
});
</script>

<template>
  <div class="region__content pr-1">

    <div class="h-full flex flex-col transition-all duration-500 ease" :class="{ 'mr-[48vw]': showRegion }">
      <div class="flex justify-between items-center mb-4">
        <h3 class="text-lg font-semibold">{{ $t('contract_block.contract_list') }}</h3>
        <div class="flex items-center gap-2">
          <button v-if="filteredActiveContracts.length || !filteredExcludedContracts.length" type="button"
            @click="toggleFiltered"
            class="inline-flex items-center gap-1.5 px-3 py-1.5 text-sm text-red-600 border border-red-200 rounded hover:bg-red-50 disabled:opacity-50 disabled:cursor-not-allowed"
            :disabled="loading || excluding || isClaimClosed || !filteredActiveContracts.length">
            <Icon name="fa6-solid:ban" />
            {{ $t('claim_block.exclude_filtered') }} ({{ filteredActiveContracts.length }})
          </button>
          <button v-else type="button" @click="toggleFiltered"
            class="inline-flex items-center gap-1.5 px-3 py-1.5 text-sm text-sky-700 border border-sky-200 rounded hover:bg-sky-50 disabled:opacity-50 disabled:cursor-not-allowed"
            :disabled="loading || excluding || isClaimClosed">
            <Icon name="fa6-regular:circle-down" />
            {{ $t('claim_block.include_filtered') }} ({{ filteredExcludedContracts.length }})
          </button>
          <AtomsDownloadXlsxButton :columns="[]" :server-export-fn="exportFilteredContracts"
            :disabled="loading || !filteredContracts.length"
            :export-name="[$t('common.contracts'), request?.token].filter(Boolean).join(' – ')" />
        </div>
      </div>

      <div class="mb-4 p-3 space-y-3 border border-gray-200 rounded-md bg-slate-50">
        <div class="relative">
          <div class="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
            <Icon name="fa6-solid:magnifying-glass" class="text-gray-400" />
          </div>
          <input ref="searchInput" v-model="filters.search" type="text"
            :placeholder="`${$t('dashboard.search')} ${$t('common.name')}, ${$t('common.identificator')}  ${$t('common.or')} ${$t('contract')}`"
            class="pl-10 pr-4 py-2 w-full border border-gray-300 rounded-md focus:ring-primary-500 focus:border-primary-500" />
        </div>

        <div class="grid grid-cols-2 lg:grid-cols-4 gap-3 text-sm">
          <label class="block">
            <span class="block mb-1 text-xs text-gray-500">{{ $t('claim_block.filter_vulnerability') }}</span>
            <select v-model="filters.vulnerability" class="w-full border border-gray-300 rounded-md py-1.5 px-2 bg-white">
              <option value="all">{{ $t('common.all') }}</option>
              <option value="only">{{ $t('claim_block.vulnerability_only') }}</option>
              <option value="none">{{ $t('claim_block.vulnerability_none') }}</option>
            </select>
          </label>
          <label class="block">
            <span class="block mb-1 text-xs text-gray-500">{{ $t('claim_block.filter_exclusion') }}</span>
            <select v-model="filters.exclusion" class="w-full border border-gray-300 rounded-md py-1.5 px-2 bg-white">
              <option value="all">{{ $t('common.all') }}</option>
              <option value="active">{{ $t('claim_block.exclusion_active') }}</option>
              <option value="excluded">{{ $t('claim_block.exclusion_excluded') }}</option>
            </select>
          </label>
          <label class="block">
            <span class="block mb-1 text-xs text-gray-500">{{ $t('claim_block.filter_payments') }}</span>
            <select v-model="filters.payments" class="w-full border border-gray-300 rounded-md py-1.5 px-2 bg-white">
              <option value="all">{{ $t('common.all') }}</option>
              <option value="with">{{ $t('claim_block.payments_with_paid') }}</option>
              <option value="without">{{ $t('claim_block.payments_without_paid') }}</option>
            </select>
          </label>
          <label class="block">
            <span class="block mb-1 text-xs text-gray-500">{{ $t('claim_block.filter_status') }}</span>
            <select v-model="filters.status" class="w-full border border-gray-300 rounded-md py-1.5 px-2 bg-white">
              <option value="">{{ $t('common.all') }}</option>
              <option v-for="option in statusOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
            </select>
          </label>
          <label class="block">
            <span class="block mb-1 text-xs text-gray-500">{{ $t('claim_block.filter_use_type') }}</span>
            <select v-model="filters.useType" class="w-full border border-gray-300 rounded-md py-1.5 px-2 bg-white">
              <option value="">{{ $t('common.all') }}</option>
              <option v-for="option in useTypeOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
            </select>
          </label>
          <label class="block">
            <span class="block mb-1 text-xs text-gray-500">{{ $t('claim_block.filter_client_type') }}</span>
            <select v-model="filters.clientType" class="w-full border border-gray-300 rounded-md py-1.5 px-2 bg-white">
              <option value="">{{ $t('common.all') }}</option>
              <option v-for="option in clientTypeOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
            </select>
          </label>
          <label class="block">
            <span class="block mb-1 text-xs text-gray-500">{{ $t('claim_block.filter_category') }}</span>
            <select v-model="filters.category" class="w-full border border-gray-300 rounded-md py-1.5 px-2 bg-white">
              <option value="">{{ $t('common.all') }}</option>
              <option v-for="option in categoryOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
            </select>
          </label>
          <label class="block">
            <span class="block mb-1 text-xs text-gray-500">{{ $t('claim_block.filter_holder') }}</span>
            <input v-model="filters.holder" type="text" class="w-full border border-gray-300 rounded-md py-1.5 px-2" />
          </label>
          <label class="block">
            <span class="block mb-1 text-xs text-gray-500">{{ $t('claim_block.filter_amount_min') }}</span>
            <input v-model.number="filters.amountMin" type="number" min="0" step="0.01"
              class="w-full border border-gray-300 rounded-md py-1.5 px-2" />
          </label>
          <label class="block">
            <span class="block mb-1 text-xs text-gray-500">{{ $t('claim_block.filter_amount_max') }}</span>
            <input v-model.number="filters.amountMax" type="number" min="0" step="0.01"
              class="w-full border border-gray-300 rounded-md py-1.5 px-2" />
          </label>
        </div>

        <div class="flex flex-wrap items-center gap-2 text-sm">
          <span class="text-xs font-medium uppercase tracking-wide text-gray-500">{{ $t('claim_block.active_filters') }}:</span>
          <span v-if="!activeFilters.length" class="text-gray-500">{{ $t('claim_block.no_active_filters') }}</span>
          <span v-for="filter in activeFilters" :key="filter.key"
            class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-sky-100 text-sky-800">
            {{ filter.label }}
            <button type="button" class="hover:text-sky-950" @click="filter.reset()" :title="$t('common.clear')">
              <Icon name="fa6-solid:xmark" class="text-xs" />
            </button>
          </span>
          <button type="button" v-if="activeFilters.length" @click="clearFilters"
            class="ml-auto text-sky-600 hover:text-sky-800 hover:underline">
            {{ $t('claim_block.clear_filters') }}
          </button>
        </div>
      </div>

      <div class="flex gap-3 items-center mb-4 text-sm text-gray-700" v-if="!loading">
        <div>
          {{ $t('common.contracts') }}: {{ localContracts.count }}
        </div>
        <div>
          {{ $t('common.affected_multiple') }}: {{ localContracts.count - localContracts.count_excluded }}
        </div>
        <div>
          {{ $t('billing_block.excluded_multiple') }}: {{ localContracts.count_excluded }}
        </div>
        <div class="font-medium">
          {{ $t('claim_block.filtered_results') }}: {{ filteredContracts.length }}
        </div>
      </div>

      <div class="flex-1 overflow-y-auto">
        <div v-if="loading && !localContracts.results?.length" class="flex justify-center items-center h-full">
          <Icon name="fa6-solid:spinner" class="animate-spin text-2xl" />
        </div>
        <div v-else class="flex flex-col max-h-[70vh] contracts-table">
          <div class="flex-1 overflow-y-auto divide-y divide-gray-200 border border-gray-200 rounded-md">
            <div
              class="sticky top-0 z-10 px-3 py-2 bg-slate-50 border-b border-gray-200 text-xs font-medium text-gray-500 uppercase tracking-wide">
              <div
                class="ct-grid">
                <span></span>
                <span>{{ $t('contract') }}</span>
                <span class="ct-wide">{{ $t('common.identificator') }}</span>
                <span>{{ $t('common.name') }}</span>
                <span class="ct-wide"></span>
                <span>{{ $t('common.amount') }}</span>
                <span class="ct-wide">{{ $t('billing_block.payments') }}</span>
                <span class="ct-wide">{{ $t('common.status') }}</span>
                <span></span>
              </div>
            </div>

            <div v-if="!paginatedContracts.length" class="px-4 py-10 text-center text-sm text-gray-500">
              {{ $t('common.no_results') }}
            </div>

            <div v-for="(contract, index) in paginatedContracts" :key="contract.id" class="bg-white">
              <div class="px-3 py-3 relative hover:bg-gray-50" :class="{
                'bg-white': index % 2 !== 0 && !contract.is_excluded,
                'bg-sky-50': index % 2 === 0 && !contract.is_excluded,
                'bg-red-50': contract.is_excluded
              }">
                <div v-if="loadingContractId === contract.id"
                  class="absolute inset-0 bg-white bg-opacity-75 flex items-center justify-center z-10">
                  <Icon name="fa6-solid:spinner" class="animate-spin text-xl text-sky-600" />
                </div>

                <div
                  class="ct-grid">
                  <button @click="toggleContract(contract.id)" class="text-gray-500 hover:text-gray-700"
                    :disabled="loadingContractId === contract.id"
                    :title="`${$t('common.expand')}/${$t('common.collapse')} ${$t('contract')}`">
                    <Icon
                      :name="isContractExpanded(contract.id) ? 'fa6-solid:chevron-down' : 'fa6-solid:chevron-right'" />
                  </button>

                  <div class="min-w-0">
                    <button @click="showDetail('ContractRegion', contract.id)"
                      class="text-sky-500 hover:text-sky-700 underline text-left truncate block max-w-full"
                      :title="`${$t('common.show')} ${$t('common.details')}`">
                      {{ contract.token }}
                    </button>
                    <div class="text-xs text-gray-500 mt-0.5 ct-clip">
                      <abbr v-if="contract.use_type?.name" :title="$t('common.usage_type')" class="mr-1">{{
                        contract.use_type.name }}</abbr>
                      <abbr v-if="contract.client_type?.name" :title="$t('contract_block.client_type')" class="mr-1">{{
                        contract.client_type.name }}</abbr>
                      <abbr v-if="contract.categories?.length" :title="$t('contract_block.category')" class="mr-1">{{
                        contract.categories?.map(c => c.name).join(', ') }}</abbr>
                      <abbr v-if="contract.debt_management?.name" :title="$t('contract_block.debt_management')">{{
                        contract.debt_management.name }}</abbr>
                    </div>
                  </div>

                  <span class="truncate ct-wide">{{ contract.holder_token }}</span>

                  <div class="min-w-0">
                    <span class="ct-clip block" :title="`${contract.holder_name} ${contract.holder_surname}`">
                      {{ contract.holder_name }} {{ contract.holder_surname }}
                    </span>
                    <!-- Panell estret: les columnes amagades passen sota el nom -->
                    <div class="ct-narrow flex flex-wrap items-center gap-x-2 gap-y-1 mt-1 text-xs text-gray-600">
                      <span>{{ contract.holder_token }}</span>
                      <AtomsVulnerabilityCheck v-if="contract.holder_vulnerability_level"
                        :vulnerability_level="contract.holder_vulnerability_level" :small="true" />
                      <span>{{ contract.claim_payments.length }}<span v-if="getContractPaidPayments(contract).length"
                          class="text-emerald-700">/{{ getContractPaidPayments(contract).length }}</span>
                        {{ $t('billing_block.payments').toLowerCase() }}</span>
                      <ColorBadge :color="contract.status?.color" :value="contract.status?.name" />
                    </div>
                  </div>

                  <div class="flex justify-center ct-wide">
                    <AtomsVulnerabilityCheck v-if="contract.holder_vulnerability_level"
                      :vulnerability_level="contract.holder_vulnerability_level" :small="true" />
                  </div>

                  <span class="tabular-nums whitespace-nowrap">{{ formatMoney(getContractAmount(contract)) }} €</span>

                  <span class="text-sm text-gray-700 whitespace-nowrap ct-wide" :title="getContractPaidPayments(contract).length
                    ? `${getContractPaidPayments(contract).length} ${$t('reports_block.collected', getContractPaidPayments(contract).length).toLowerCase()}`
                    : undefined">
                    {{ contract.claim_payments.length }}
                    <span v-if="getContractPaidPayments(contract).length" class="text-emerald-700">
                      /{{ getContractPaidPayments(contract).length }}
                    </span>
                  </span>

                  <div class="min-w-0 ct-wide">
                    <ColorBadge :color="contract.status?.color" :value="contract.status?.name" />
                  </div>

                  <div class="flex justify-end">
                    <button v-if="contract.holder_id && getHolderActiveContracts(contract.holder_id).length > 1 && !isClaimClosed"
                      @click="toggleHolder(contract)"
                      class="p-1.5 text-red-600 hover:text-red-900 hover:bg-red-50 rounded"
                      :disabled="excluding"
                      :title="`${$t('claim_block.exclude_holder')} (${getHolderActiveContracts(contract.holder_id).length})`">
                      <Icon name="fa6-solid:user-slash" />
                    </button>
                    <button v-else-if="contract.holder_id && !getHolderActiveContracts(contract.holder_id).length
                      && getHolderContracts(contract.holder_id).length > 1 && !isClaimClosed"
                      @click="toggleHolder(contract)"
                      class="p-1.5 text-sky-700 hover:text-sky-900 hover:bg-sky-50 rounded"
                      :disabled="excluding"
                      :title="`${$t('claim_block.include_holder')} (${getHolderContracts(contract.holder_id).length})`">
                      <Icon name="fa6-solid:user-check" />
                    </button>
                    <button v-if="!contract.is_excluded && !isClaimClosed" @click="excludeContract(contract.id)"
                      class="p-1.5 text-red-600 hover:text-red-900 hover:bg-red-50 rounded"
                      :disabled="excluding"
                      :title="`${$t('billing_block.exclude')} ${$t('contract')}`">
                      <Icon name="fa6-solid:ban" />
                    </button>
                    <button v-else-if="!isClaimClosed" @click="includeContract(contract.id)"
                      class="p-1.5 text-sky-700 hover:text-sky-900 hover:bg-sky-50 rounded"
                      :disabled="excluding"
                      :title="$t('claim_block.include_contract')">
                      <Icon name="fa6-regular:circle-down" />
                    </button>
                    <span v-else-if="contract.is_excluded" class="p-1.5 text-red-600" :title="$t('billing_block.excluded')">
                      <Icon name="fa6-solid:ban" />
                    </span>
                  </div>
                </div>
              </div>
              <div v-if="isContractExpanded(contract.id)" class="px-4 py-2 bg-gray-50">
                <table class="min-w-full divide-y divide-gray-200">
                  <thead>
                    <tr>
                      <th class="px-3 py-1 text-left text-xs font-medium text-gray-500 uppercase">{{ $t('invoice') }}
                      </th>
                      <th class="px-3 py-1 text-left text-xs font-medium text-gray-500 uppercase">{{
                        $t('common.due_date') }}</th>
                      <th class="px-3 py-1 text-left text-xs font-medium text-gray-500 uppercase">{{ $t('common.amount')
                        }}</th>
                      <th class="px-3 py-1 text-left text-xs font-medium text-gray-500 uppercase">{{ $t('common.status')
                        }}</th>
                    </tr>
                  </thead>
                  <tbody class="bg-white divide-y divide-gray-200">
                    <tr v-for="claimPayment in contract.claim_payments" :key="claimPayment.id"
                      :class="{ 'bg-emerald-50': isClaimPaymentPaid(claimPayment) }">
                      <td class="px-3 py-1 whitespace-nowrap">
                        <button @click="showDetail('InvoiceRegion', claimPayment.payment.invoice_id)"
                          class="text-sm text-sky-600 hover:text-sky-900 underline"
                          :title="`${$t('common.show')} ${$t('common.details')}`">
                          {{ claimPayment.payment ? claimPayment.payment.invoice_serie_final : '-' }}
                        </button>
                        <Icon v-if="claimPayment.payment?.invoice_is_unpaid_blocked" name="fa6-solid:bell-slash"
                          class="ml-1 text-orange-500" :title="$t('unpaid_block.badge')" />
                      </td>
                      <td class="px-3 py-1 whitespace-nowrap">
                        <Date v-if="claimPayment.payment" :date="claimPayment.payment.due_date" />
                        <span v-else>-</span>
                      </td>
                      <td class="px-3 py-1 whitespace-nowrap">
                        <span class="text-sm text-gray-900">{{ formatMoney(claimPayment.payment ?
                          claimPayment.payment.amount : 0) }} €</span>
                      </td>
                      <td class="px-3 py-1 whitespace-nowrap">
                        <ColorBadge :color="claimPayment.payment ? claimPayment.payment.status.color : 'gray'"
                          :value="claimPayment.payment ? claimPayment.payment.status.name : '-'" />
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          </div>

          <div class="border-t border-gray-100 pt-2 mt-2" v-if="filteredContracts.length > 0">
            <Pagination :pagination="pagination" @update:page="handlePageChange" />
          </div>
        </div>
      </div>
    </div>
    <div v-if="showRegion == true" role="region" id="subregion"
      class="h-full border-l border-gray-100 transition-all duration-500 ease py-2 text-base bg-white flex flex-col overflow-hidden shadow-2xl fixed top-0 right-0 w-[48vw] z-50"
      :class="{ 'translate-x-0': showRegion, 'translate-x-full': !showRegion }">
      <div id="region_nav" class="mb-3 px-3">
        <button @click="closeAllRegions()" class="px-2 py-1 text-sky-500 hover:bg-slate-200 active:bg-slate-300">
          <Icon name="fa6-solid:angles-right" class="text-slate-500" />
        </button>
      </div>
      <div class="pl-10 flex-1 overflow-y-auto pb-24 pr-2">
        <ContractRegion v-if="showRegionDetailComponent === 'ContractRegion'" :id="regionDetailId"
          :isSubRegion="true" />
        <InvoiceRegion v-if="showRegionDetailComponent === 'InvoiceRegion'" :id="regionDetailId" :isSubRegion="true" @changed="handleInvoiceChanged" />
      </div>
    </div>
  </div>
</template>

<style scoped>
/* Taula sensible a l'amplada del panell (no de la finestra): s'obre també en un subpanell */
.contracts-table {
  container-type: inline-size;
}

.ct-grid {
  display: grid;
  align-items: center;
  column-gap: 0.5rem;
  /* estret: desplegar | contracte | titular (amb dades a sota) | import | accions */
  grid-template-columns: 28px minmax(0, 1fr) minmax(0, 1.4fr) 80px 64px;
}

.ct-wide {
  display: none;
}

/* Estret: el text es parteix en línies en lloc de tallar-se amb punts suspensius */
.ct-clip {
  white-space: normal;
  overflow-wrap: anywhere;
}

@container (min-width: 780px) {
  .ct-grid {
    grid-template-columns: 28px minmax(0, 1.1fr) minmax(0, 0.9fr) minmax(0, 1.6fr) 36px 88px 72px 100px 64px;
  }

  .ct-wide {
    display: block;
  }

  .ct-wide.flex {
    display: flex;
  }

  .ct-narrow {
    display: none;
  }

  .ct-clip {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}
</style>
