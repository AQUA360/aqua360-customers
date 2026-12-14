<script setup>
import { ref, onMounted, nextTick, computed, watch } from 'vue';
import { useRouter } from 'vue-router';
import debounce from 'lodash.debounce';
import { useI18n } from 'vue-i18n';
import { formatDate } from '~/utils/date';
import Pagination from '~/components/molecules/Pagination.vue';
import H1 from '~/components/atoms/H1.vue';
import CommunicationProcessRegion from '~/components/organisms/CommunicationProcessRegion.vue';
import FilterSelect from '~/components/atoms/FilterSelect.vue';
import { useToast } from 'vue-toastification';
import DataTable from '~/components/organisms/DataTable.vue';

const { t } = useI18n();
const toast = useToast();
const showRegion = ref(false);

const detail = ref(null);
const selectedItemId = ref(null);
const isSubRegionOpen = ref(false);
const toggleRegion = (force) => {
  showRegion.value = force !== undefined ? force : !showRegion.value;
  if (showRegion.value == false) {
    isSubRegionOpen.value = false;
    detail.value = null
    selectedItemId.value = null
    openAddFraud.value = false
  }
}

const route = useRoute();
const router = useRouter();
const { $CommunicationProcessApiService, $ConfiglistApiService,$CommunicationApiService, $ConfigProjectApiService } = useNuxtApp();
const pending = ref(true);
const error = ref(null);
const items = ref([]);
const searchInput = ref('');
const sortBy = ref(null);
const sortDesc = ref(false);
const permissions = ref(null);
const selectedFilters = ref([]);
const selected_types = ref([]);
// Els processos cancel·lats s'amaguen per defecte (un filtre d'estat explícit els mostra igualment).
const showCancelled = ref(false);
const types = ref([]);
const filter_status = ref([]);
const filter_types = ref([]);

const draft_status_token = ref(null)

const processing_status_token = ref(null)

const isFilterOpen = ref(false);
const isFilterShown = ref([]);
const filtersExtra = ref([]);

const openAddFraud = ref(false)

const pagination = ref({
  page: 1,
  perPage: 50,
  total: 0,
  totalPages: 0,
  previous: null,
  next: null,
  isFiltered: false
});

const getPermissions = async () => {
  error.value = null;
  try {
    const data = await $CommunicationApiService.getPermissions();
    permissions.value = data;
  } catch (err) {
    error.value = err;
  }
}

const exportColumns = computed(() => [
  { header: t('common.date'), value: (row) => row.created_at ? formatDate(row.created_at) : '' },
  { header: t('common.identification'), value: (row) => row.token },
  { header: t('common.description'), value: (row) => row.description },
  { header: t('common.type'), value: (row) => row.type_names },
  { header: t('common.comms'), value: (row) => row.total_communications },
  { header: t('common.status'), value: (row) => row.status_name },
  { header: t('user'), value: (row) => row.user_username },
]);

const exportProcesses = () => $CommunicationProcessApiService.exportData(
  searchInput.value, selectedFilters.value, sortBy.value, sortDesc.value, types.value, !showCancelled.value
);

const getData = async (searchQuery = '', filters = [], page = 1, sort = null, desc = false, types = []) => {
  if (!permissions.value?.can_view) {
    toast.error(t('common.no_permissions'));
    return navigateTo('/');
  }
  pending.value = true;
  error.value = null;

  try {
    processing_status_token.value = await $ConfigProjectApiService.get('communication_process_status_processing_token');
    const data = await $CommunicationProcessApiService.getAll(searchQuery, filters, page, sort, desc, types, null, !showCancelled.value);

    items.value = data.results;
    Object.assign(pagination.value, {
      total: data.count,
      totalPages: Math.ceil(data.count / pagination.value.perPage),
      previous: data.previous,
      next: data.next,
      isFiltered: String(searchQuery).trim() !== ''
    });

    nextTick(() => {
      document.getElementById('searchInput').focus();
    });
  } catch (err) {
    error.value = err;
  } finally {
    pending.value = false;
  }
}

const getFilterStatus = async () => {
  error.value = null;
  try {
    const data = await $ConfiglistApiService.getAll('communication/communication-process-status');
    filter_status.value = data.results;
  } catch (err) {
    error.value = err;
  }
}

const getFilterTypes = async () => {
  error.value = null;
  try {
    const data = await $ConfiglistApiService.getAll('communication/message-type');
    filter_types.value = data.results;
  } catch (err) {
    error.value = err;
  }
}

const debouncedGetData = debounce((query, filters, sort, desc, types) => {
  getData(query, filters, pagination.value.page, sort, desc, types);
}, 300);

const handleSearch = () => {
  pagination.value.page = 1;
  debouncedGetData(searchInput.value, selectedFilters.value, sortBy.value, sortDesc.value, types.value);
}

const handleFilterChange = () => {
  pagination.value.page = 1;
  handleSearch();
}

const handlePageChange = (newPage) => {
  pagination.value.page = newPage;
  getData(searchInput.value, selectedFilters.value, newPage, sortBy.value, sortDesc.value, types.value);
}

const handleSort = (key) => {
  if (sortBy.value === key) {
    sortDesc.value = !sortDesc.value;
  } else {
    sortBy.value = key;
    sortDesc.value = false;
  }
  getData(searchInput.value, selectedFilters.value, pagination.value.page, sortBy.value, sortDesc.value, types.value);
}

const handleTypeChange = (event) => {
  selected_types.value = event;
  types.value = []
  selected_types.value.forEach(element => {
    types.value.push(element.id);
  })
  pagination.value.page = 1;
  handleSearch();
}

const handleFiltersSelectChange = (event) => {
  let newFilters = event
    .filter(el => !isFilterShown.value.includes(el.id));

  checkInAdvacedFilters(newFilters)
  isFilterShown.value = [];
  isFilterShown.value = [...isFilterShown.value, ...newFilters];
}

const checkInAdvacedFilters = (newFilters) => {
  if (isFilterShown.value.some(filter => filter.id === 'types') && !newFilters.some(filter => filter.id === 'types')){
    types.value = [];
    selected_types.value = [];
    pagination.value.page = 1;
    debouncedGetData(searchInput.value, selectedFilters.value, sortBy.value, sortDesc.value, types.value);
  }
}

const resetFilters = () => {
  searchInput.value = '';
  pagination.value.page = 1;
  isFilterOpen.value = false;
  selected_types.value = [];
  types.value = [];
  isFilterShown.value = [];
  showCancelled.value = false;
  debouncedGetData(searchInput.value, selectedFilters.value, sortBy.value, sortDesc.value, types.value);
};

onMounted(async () => {
  await getPermissions();
  if (permissions.value?.can_view) {
    filtersExtra.value.push(
      { name: t('common.type'), id: "types" },
    );
    draft_status_token.value = await $ConfigProjectApiService.get('communication_process_status_draft_token');
    getData();
    getFilterTypes();
    getFilterStatus();
    checkRouteQuery()
  } else {
    pending.value = false;
    toast.error(t('common.no_permissions'));
    return navigateTo('/');
  }
});

const checkRouteQuery = () => {
  if (route.query?.id) {
    selectedItemId.value = route.query.id;
    showDetail(route.query.id);
  }
}

const refresh = async () => {
  toggleRegion(false)
  await handleSearch()
}


const showDetail = async (id) => {
  await toggleRegion(false)
  detail.value = id;
  selectedItemId.value = id;
  toggleRegion(true);
}

const openDraft = async (id) => {
  return navigateTo(`/communication/process-communications/edit/${id}`);
}

// Watch for changes in searchInput and selectedFilters and reset pagination to 1
watch([searchInput], () => {
  pagination.value.page = 1;
  handleSearch();
});

const handleSubRegionEvent = (event) => {
  isSubRegionOpen.value = event;
}
watch(() => route.query, () => {
  checkRouteQuery()
}, { immediate: true })
const rowClass = (item) => ({
  'bg-yellow-50': item.id === selectedItemId.value,
});

const tableColumns = computed(() => [
  { key: 'created_at', label: t('common.date'), sortKey: 'created_at', width: 80, min: 78, priority: 3 },
  {
    key: 'token', label: t('common.identification'), sortKey: 'token',
    width: 120, min: 105, priority: 1, removable: false, cellClass: 'flex items-center gap-2',
  },
  { key: 'description', label: t('common.description'), width: 350, grow: 3, min: 140, priority: 1 },
  { key: 'type_names', label: t('common.type'), width: 300, grow: 2, min: 120, priority: 2 },
  { key: 'communications', label: t('common.comms'), width: 110, min: 90, priority: 2 },
  { key: 'status', label: t('common.status'), sortKey: 'status', width: 150, min: 100, priority: 1, removable: false },
  { key: 'user', label: t('user'), width: 150, min: 90, priority: 3 },
]);
</script>

<template>
  <div id="wrapper" class="text-base">
    <div class="flex justify-between items-center mb-2">
      <H1 class="mb-2">{{ $t('common.comms_process') }}</H1>
      <NuxtLink v-if="permissions?.can_add" to="/communication/process-communications/add" class="button-primary">
        {{ $t('customer_service_block.new_comms_process') }}</NuxtLink>
    </div>
    <form id="form_filter" role="search"
      class="mb-3 text-base border-b border-gray-400 flex flex-start gap-4 justify-start items-center"
      @submit.prevent="handleSearch">

      <span class="input-group flex flex-start items-center gap-2 w-80">
        <Icon name="fa6-solid:magnifying-glass" class="text-slate-500" />
        <input v-model="searchInput" @input="handleSearch" id="searchInput" type="text" name="search"
          :placeholder="$t('dashboard.search')" class="w-full p-1 rounded-md focus:outline-none focus-visible:border-0"
          autocomplete="off" />
      </span>

      <div class="h-8 w-px bg-gray-300"></div>

      <span class="flex gap-3" v-if="filter_status.length">
        <label v-for="status in filter_status" :key="status.id"
          class="text-slate-800 text-base flex items-center gap-1">
          <input type="checkbox" v-model="selectedFilters" :value="status.id" @change="handleFilterChange" /> {{
            status.name }}
        </label>
      </span>

      <div v-if="filter_status.length" class="h-8 w-px bg-gray-300"></div>

      <label class="text-slate-800 text-base flex items-center gap-1">
        <input type="checkbox" v-model="showCancelled" @change="handleFilterChange" /> {{ $t('customer_service_block.show_cancelled_processes') }}
      </label>

      <span>
        <button id="filterShow" name="form_filter" type="button" class="px-2 py-1 hover:bg-slate-300 rounded"
          @click="isFilterOpen = !isFilterOpen" title="show">
          <Icon name="fa:filter" class="text-slate-500" />
        </button>
      </span>
      <span>
        <button id="filterReset" name="form_filter" type="button" class="px-2 py-1 hover:bg-slate-300 rounded"
          @click="resetFilters" title="reset">
          <Icon name="fa6-solid:rotate-right" class="text-slate-500" />
        </button>
      </span>
    </form>

    <div class="px-2 text-base flex flex-start gap-2 justify-start items-center" v-if="isFilterOpen">

      <FilterSelect v-if="isFilterShown.some(filter => filter.id === 'types')"
        :options="filter_types" :filters="selected_types" :multiple="true"
        :placeholder="t(`common.type`)" @update:modelValue="handleTypeChange($event)">
        <template #icon>
          <Icon name="fa6-solid:users" class="text-md ml-2 mr-1" size="10px" />
        </template>
      </FilterSelect>

      <FilterSelect :options="filtersExtra" :filters="isFilterShown" :multiple="true" :selector="true"
        :placeholder="$t('common.additional_filters')" @update:modelValue="handleFiltersSelectChange($event)">
        <template #icon>
          <Icon name="fa6-solid:plus" class="text-md ml-2 mr-1" size="10px" />
        </template>
      </FilterSelect>
    </div>

    <DataTable
      table-key="process-communications"
      :columns="tableColumns"
      :items="items"
      :row-class="rowClass"
      :current-sort-by="sortBy"
      :sort-desc="sortDesc"
      :pending="pending"
      :error="error"
      :is-empty="items.length === 0"
      @sort="handleSort"
      @retry="getData">
      <template #cell-created_at="{ item }">{{ formatDate(item.created_at) }}</template>

      <template #cell-token="{ item }">
        <abbr v-if="item.has_electronic_invoices" :title="$t('billing_block.einvoices')">
          <Icon name="fa6-solid:circle-check" class="text-green-500" />
        </abbr>
        <abbr v-if="item.total_rejected_communications > 0" :title="$t('customer_service_block.rejected_communications')">
          <Icon name="fa6-solid:circle-exclamation" class="text-red-500" />
        </abbr>
        <button class="group flex justify-between w-full items-center text-sky-500 text-nowrap text-left"
          @click="item.status_token == draft_status_token ? openDraft(item.id) : showDetail(item.id);">
          <abbr :title="item.token" class="no-underline">{{ item.token }}</abbr>
          <Icon name="fa6-solid:eye"
            class="opacity-0 group-hover:opacity-100 text-slate-500 mr-1 transition-opacity duration-200 ease-in-out" />
        </button>
      </template>

      <template #cell-description="{ item }">
        <span class="truncate">
          {{ item.status_token == draft_status_token ? `${t('common.draft')} ${item.readings_exploitation?item.readings_exploitation:'' }` : item.description }}
        </span>
      </template>

      <template #cell-type_names="{ item }">
        <span class="truncate">
          {{ item.type_names }}
        </span>
        <!-- <div v-if="item.has_electronic_invoices" class="flex items-center gap-x-1">
          <Icon name="fa6-solid:circle-check" class="text-green-500" />
          <span class="text-green-500 font-semibold text-xs">
            {{ $t('billing_block.einvoices') }}
          </span>
        </div> -->
      </template>

      <template #cell-communications="{ item }">
        <span :title="`${item.total_sent_communications} / ${item.total_communications} ${$t('customer_service_block.type_sent')}`">
          {{ item.total_sent_communications }} / {{ item.total_communications }}
        </span>
      </template>

      <template #cell-status="{ item }">
        <AtomsProcessColorBadge v-if="item.status_token == processing_status_token" :value="item.status_name" :color="item.status_color" :taskId="item.task_id" @refresh="getData"></AtomsProcessColorBadge>
        <AtomsColorBadge v-else :color="item.status_color" :value="item.status_name" />
      </template>

      <template #cell-user="{ item }">{{ item.user_username }}</template>
    </DataTable>
    <div id="list__footer">
      <Pagination v-if="items.length > 0" :pagination="pagination" @update:page="handlePageChange" />
    </div>
  </div><!-- end wrapper -->

  <div role="region" id="right_page"
    class="fixed h-full border-l border-gray-100 top-0 right-0 transition-all duration-500 ease py-2 text-base bg-white"
    :class="{ 'translate-x-0': showRegion, 'translate-x-full': !showRegion, 'w-[95%]': isSubRegionOpen, 'w-[55%]': !isSubRegionOpen }">
    <div id="region_nav" class="mb-3 px-3">
      <button @click="toggleRegion(false)" class="px-2 py-1 text-sky-500 hover:bg-slate-200 active:bg-slate-300">
        <Icon name="fa6-solid:angles-right" class="text-slate-500" />
      </button>
    </div>
    <div class="pl-10 h-full">
      <CommunicationProcessRegion v-if="selectedItemId" :id="selectedItemId" :isSubRegionOpen="isSubRegionOpen"
        @show-subregion="handleSubRegionEvent" @close-subregion="toggleRegion(false)" @changed="refresh" />
    </div>
  </div>

</template>
