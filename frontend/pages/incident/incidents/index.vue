<script setup>
import { ref, onMounted, onBeforeUnmount, nextTick, computed, watch } from 'vue';
import { useRouter } from 'vue-router';
import debounce from 'lodash.debounce';
import { useI18n } from 'vue-i18n';
import { formatDate, formatDateTime } from '~/utils/date';
import FilterSelect from '~/components/atoms/FilterSelect.vue';
import Pagination from '~/components/molecules/Pagination.vue';
import H1 from '~/components/atoms/H1.vue';
import IncidentRegion from '~/components/organisms/IncidentRegion.vue';
import IncidentEdit from '~/components/molecules/IncidentEdit.vue';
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
  // Els informes no han de quedar per sobre d'una regió, tant si s'obre de nou com si ja era oberta
  if (showRegion.value) showReports.value = false;
  if (showRegion.value == false) {
    isSubRegionOpen.value = false;
    detail.value = null;
    selectedItemId.value = null;
    editing.value = false;
  }
}

const route = useRoute();
const router = useRouter();
const { $IncidentApiService, $ConfiglistApiService, $DocumentManagerApiService, $apiManager } = useNuxtApp();
const pending = ref(true);
const error = ref(null);
const items = ref([]);
const searchInput = ref('');
const selectedFilters = ref([]);
const selected_types = ref([]);
const filter_status = ref([]);
const filter_type = ref([]);
const sortBy = ref(null);
const sortDesc = ref(false);
const editing = ref(false);
const onlyAssignedToMe = ref(false);
const onlyOverdue = ref(false);
const onlyOutOfTerm = ref(false);

const types = ref([]);

const permissions = ref(null);

const isFilterOpen = ref(false);
const isFilterShown = ref([]);
const filtersExtra = ref([]);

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
    const data = await $IncidentApiService.getPermissions();
    permissions.value = data;
  } catch (err) {
    error.value = err;
  }
}

const getData = async (searchQuery = '', filters = [], page = 1, sort = null, desc = false) => {
  if (!permissions.value?.can_view) {
    toast.error(t('common.no_permissions'));
    return navigateTo('/');
  }
  pending.value = true;
  error.value = null;

  try {
    const data = await $IncidentApiService.getAll(searchQuery, filters, page, sort, desc, null, null, types.value, null, null, onlyAssignedToMe.value, onlyOverdue.value, onlyOutOfTerm.value);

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
    const data = await $ConfiglistApiService.getAll('notification/incident-status');
    filter_status.value = data.results;
  } catch (err) {
    error.value = err;
  }
}

const getFilterTypes = async () => {
  error.value = null;
  try {
    const data = await $ConfiglistApiService.getAll('notification/incident-type');
    data.results.forEach(item => {
      filter_type.value.push({
        name: item.name,
        id: item.id
      })
    })
  } catch (err) {
    error.value = err;
  }
}

const handleFiltersSelectChange = (event) => {
  let newFilters = event
    .filter(el => !isFilterShown.value.includes(el.id));

  checkInAdvacedFilters(newFilters)
  isFilterShown.value = [];
  isFilterShown.value = [...isFilterShown.value, ...newFilters];
}

const checkInAdvacedFilters = (newFilters) => {
  if (isFilterShown.value.some(filter => filter.id === 'type') && !newFilters.some(filter => filter.id === 'type')) {
    filter_type.value = [];
    selected_types.value = [];
    getData();
  }
}

const handleFilterTypeChange = (event) => {
  selected_types.value = event;
  types.value = []
  selected_types.value.forEach(element => {
    types.value.push(element.id);
  })
  pagination.value.page = 1;
  handleSearch();
}

const debouncedGetData = debounce((query, filters, sort, desc) => {
  getData(query, filters, pagination.value.page, sort, desc);
}, 300);

const handleSearch = () => {
  pagination.value.page = 1;
  debouncedGetData(searchInput.value, selectedFilters.value, sortBy.value, sortDesc.value);
}

const handleFilterChange = () => {
  pagination.value.page = 1;
  handleSearch();
}

const handlePageChange = (newPage) => {
  pagination.value.page = newPage;
  getData(searchInput.value, selectedFilters.value, newPage, sortBy.value, sortDesc.value);
}

const handleSort = (key) => {
  if (sortBy.value === key) {
    sortDesc.value = !sortDesc.value;
  } else {
    sortBy.value = key;
    sortDesc.value = false;
  }
  getData(searchInput.value, selectedFilters.value, pagination.value.page, sortBy.value, sortDesc.value);
}

const resetFilters = () => {
  searchInput.value = '';
  pagination.value.page = 1;
  getData();
};

onMounted(async () => {
  await getPermissions();
  if (permissions.value?.can_view) {
    filtersExtra.value.push(
      { name: t("common.type"), id: "type" },
    );
    getData();
    getFilterStatus();
    getFilterTypes();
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


const showDetail = async (id) => {
  await toggleRegion(false);
  detail.value = id;
  selectedItemId.value = id;
  toggleRegion(true);
}

const openEdit = () => {
  toggleRegion(false);
  editing.value = true;
  toggleRegion(true);
}

const newIncident = async (id) => {
  toggleRegion(false);
  await getData()
  await nextTick()
  showDetail(id)
}

// Watch for changes in searchInput and selectedFilters and reset pagination to 1
watch([searchInput], () => {
  pagination.value.page = 1;
  handleSearch();
});

const handleSubRegionEvent = (event) => {
  isSubRegionOpen.value = event;
}

const exporting = ref(false);
const exportTaskId = ref(null);

// Informes d'evidències per a l'avaluació i l'auditoria (Excel i PDF), amb els filtres de la llista
const showReports = ref(false);
// El panell d'informes es tanca amb Escape; l'esdeveniment queda gestionat perquè no tanqui també la regió de sota
const closeReportsOnEscape = (event) => {
  if (event.key !== 'Escape' || !showReports.value) return;
  showReports.value = false;
  event.preventDefault();
};
onMounted(() => document.addEventListener('keydown', closeReportsOnEscape));
onBeforeUnmount(() => document.removeEventListener('keydown', closeReportsOnEscape));
const reportFrom = ref('');
const reportTo = ref('');
const reportKinds = ['registry', 'tracking', 'deadlines', 'compliance', 'indicators', 'satisfaction', 'traceability'];

const startExport = async (report = 'registry', fileFormat = 'xlsx') => {
  showReports.value = false;
  exporting.value = true;
  try {
    const response = await $IncidentApiService.exportExcel(
      searchInput.value,
      selectedFilters.value,
      types.value,
      onlyAssignedToMe.value,
      onlyOverdue.value,
      onlyOutOfTerm.value,
      { report, fileFormat, createdFrom: reportFrom.value, createdTo: reportTo.value }
    );
    if (response && response.task_id) {
      exportTaskId.value = response.task_id;
    } else {
      toast.error(t('common.error_load'));
    }
  } catch (error) {
    console.error('Error starting export:', error);
  } finally {
    exporting.value = false;
  }
};

const handleExportSuccess = async () => {
  if (!exportTaskId.value) return;
  try {
    const response = await $apiManager.checkTask(exportTaskId.value);
    if (response?.state !== 'SUCCESS') {
      exportTaskId.value = null;
      return;
    }
    const result = response?.result;
    const documentId = result?.document_id;
    if (documentId) {
      const file = await $DocumentManagerApiService.viewDocument(documentId);
      const link = document.createElement('a');
      const fileUrl = URL.createObjectURL(file);
      link.href = fileUrl;
      link.download = result?.filename || 'incidents_export';
      link.click();
      setTimeout(() => {
        window.URL.revokeObjectURL(fileUrl);
      }, 250);
      toast.success(t('common.correct_download'));
    }
  } catch (error) {
    console.error('Error downloading export document:', error);
  } finally {
    exportTaskId.value = null;
  }
};
watch(() => route.query, () => {
  checkRouteQuery()
}, { immediate: true })

const rowClass = (item) => ({
  'bg-yellow-50': item.id === selectedItemId.value,
});

const tableColumns = computed(() => [
  { key: 'created_at', label: t('common.date'), sortKey: 'created_at', width: 82, min: 78, priority: 3 },
  {
    key: 'token', label: t('common.identification'), sortKey: 'token',
    width: 150, min: 105, priority: 1, removable: false,
  },
  { key: 'name', label: t('common.title'), sortKey: 'name', width: 260, grow: 4, min: 160, priority: 1, removable: false },
  { key: 'type', label: t('common.type'), sortKey: 'type', width: 100, min: 80, priority: 2 },
  { key: 'contract', label: t('contract'), width: 150, min: 100, grow: 1, priority: 3 },
  { key: 'work_order', label: t('common.work_order'), width: 150, min: 100, grow: 1, priority: 3 },
  { key: 'assigned_to', label: t('incident_block.assigned_to'), sortKey: 'assigned_to', width: 120, min: 90, grow: 1, priority: 2 },
  { key: 'due_at', label: t('incident_block.due_date'), sortKey: 'due_at', width: 100, min: 90, priority: 2 },
  { key: 'status', label: t('common.status'), sortKey: 'status', width: 150, min: 90, priority: 1 },
]);
</script>

<template>
  <div id="wrapper" class="text-base">
    <div class="flex justify-between items-center mb-2">
      <H1 class="mb-2">{{ $t('customer_service_block.incident_mngs') }}</H1>
      <div class="flex items-center gap-2">
        <AtomsProcessColorBadge
          v-if="exportTaskId"
          class="w-fit py-1.5 px-3 text-sm"
          :value="`${t('common.loading')}...`"
          color="green"
          :task-id="exportTaskId"
          @refresh="handleExportSuccess"
        />
        <button v-else-if="permissions?.can_view" class="button-secondary flex items-center gap-2" :disabled="exporting" @click="startExport()">
          <Icon v-if="exporting" name="fa6-solid:spinner" class="animate-spin" />
          <Icon v-else name="fa6-solid:file-excel" />
          {{ t('common.export') || 'Exportar' }}
        </button>
        <div v-if="permissions?.can_view && !exportTaskId" class="relative">
          <button class="button-secondary flex items-center gap-2" :disabled="exporting" @click="showReports = !showReports">
            <Icon name="fa6-solid:file-pdf" /> {{ t('incident_reports.title') }}
          </button>
          <div v-if="showReports" class="absolute right-0 mt-1 z-30 w-[28rem] bg-white border border-slate-200 rounded-md shadow-lg p-3">
            <button type="button" class="absolute top-2 right-2 text-slate-400 hover:text-slate-700"
              :aria-label="t('common.close')" :title="t('common.close')" @click="showReports = false">
              <Icon name="fa6-solid:xmark" />
            </button>
            <p class="text-xs text-slate-500 mb-2 pr-6">{{ t('incident_reports.help') }}</p>
            <div class="grid grid-cols-2 gap-2 mb-3">
              <label class="text-xs text-slate-500">{{ t('incident_reports.from') }}
                <input type="date" v-model="reportFrom" class="input" />
              </label>
              <label class="text-xs text-slate-500">{{ t('incident_reports.to') }}
                <input type="date" v-model="reportTo" class="input" />
              </label>
            </div>
            <div v-for="kind in reportKinds" :key="kind" class="flex items-center justify-between py-1 border-t border-slate-100">
              <span class="text-sm">{{ t(`incident_reports.${kind}`) }}</span>
              <span class="flex gap-2">
                <button class="text-sky-600 underline text-sm" @click="startExport(kind, 'pdf')">PDF</button>
                <button class="text-sky-600 underline text-sm" @click="startExport(kind, 'xlsx')">Excel</button>
              </span>
            </div>
          </div>
        </div>
        <button v-if="permissions?.can_add" class="button-primary" @click="openEdit()">
          {{ t('customer_service_block.new_incident') }}
        </button>
      </div>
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

      <span class="flex gap-3">
        <label class="text-slate-800 text-base flex items-center gap-1">
          <input type="checkbox" v-model="onlyAssignedToMe" @change="handleFilterChange" /> {{ t('incident_block.assigned_to_me') }}
        </label>
        <label class="text-slate-800 text-base flex items-center gap-1">
          <input type="checkbox" v-model="onlyOverdue" @change="handleFilterChange" /> {{ t('incident_block.only_overdue') }}
        </label>
        <label class="text-slate-800 text-base flex items-center gap-1">
          <input type="checkbox" v-model="onlyOutOfTerm" @change="handleFilterChange" /> {{ t('incident_block.out_of_time') }}
        </label>
      </span>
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

      <FilterSelect :options="filter_type" v-if="isFilterShown.some(filter => filter.id === 'type')"
        :filters="selected_types" :multiple="false" :placeholder="t(`common.type`)"
        @update:modelValue="handleFilterTypeChange($event)">
        <template #icon>
          <Icon name="fa6-solid:cube" class="text-slate-500 " />
        </template>
      </FilterSelect>

      <FilterSelect :options="filtersExtra" :filters="isFilterShown" :multiple="true" :selector="true"
        :placeholder="$t('common.additional_filters')" @update:modelValue="handleFiltersSelectChange($event)">
        <template #icon>
          <Icon name="fa6-solid:plus" class="text-md ml-2 mr-1" size="10px" />
        </template>
      </FilterSelect>

    </div>

    <DataTable v-if="permissions?.can_view"
      table-key="incidents"
      :columns="tableColumns"
      :items="items"
      :row-class="rowClass"
      :current-sort-by="sortBy"
      :sort-desc="sortDesc"
      :pending="pending"
      :error="error"
      :is-empty="permissions?.can_view && items.length === 0"
      @sort="handleSort"
      @retry="getData">
      <template #cell-created_at="{ item }">{{ formatDate(item.created_at) }}</template>

      <template #cell-token="{ item }">
        <button class="group flex justify-between w-full items-center text-sky-500 text-nowrap text-left"
          @click="showDetail(item.id);">
          <abbr :title="item.token" class="no-underline">{{ item.token }}</abbr>
          <Icon name="fa6-solid:eye"
            class="opacity-0 group-hover:opacity-100 text-slate-500 mr-1 transition-opacity duration-200 ease-in-out" />
        </button>
      </template>

      <template #cell-name="{ item }">{{ item.name }}</template>
      <template #cell-type="{ item }">{{ item.type_name }}</template>
      <template #cell-contract="{ item }">{{ item.contract_token || '-' }}</template>
      <template #cell-work_order="{ item }">{{ item.order_token || '-' }}</template>
      <template #cell-assigned_to="{ item }">{{ item.assigned_to_username || '-' }}</template>

      <template #cell-due_at="{ item }">
        <span :class="{ 'text-red-600 font-semibold': item.is_overdue }"
          :title="item.is_overdue ? t('incident_block.overdue') : ''">
          {{ item.due_at ? (item.type_due_unit === 'hours' ? formatDateTime(item.due_at) : formatDate(item.due_at)) : '-' }}
        </span>
      </template>

      <template #cell-status="{ item }">
        <AtomsColorBadge :color="item.status_color" :value="item.status_name" />
      </template>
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
      <IncidentRegion v-if="detail" :id="detail" :isSubRegionOpen="isSubRegionOpen"
        @show-subregion="handleSubRegionEvent" @changed="getData" @close-subregion="toggleRegion(false)"></IncidentRegion>
      <IncidentEdit v-if="editing" :id="null" @change="newIncident"></IncidentEdit>
    </div>
  </div>

</template>
