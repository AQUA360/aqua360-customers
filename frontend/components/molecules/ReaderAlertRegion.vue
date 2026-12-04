<script setup>
import { ref, computed } from 'vue';
import AtomsReadingEdit from '~/components/atoms/ReadingEdit.vue';
import Pagination from '~/components/molecules/Pagination.vue';
import TableHeader from '~/components/atoms/TableHeader.vue';

const props = defineProps({
  batch_id: {
    type: Number,
    default: null
  },
  breakdown: {
    type: Object,
    default: () => ({})
  }
});

const { $ReadingApiService } = useNuxtApp();
const { t } = useI18n();

const selectedAlert = ref(null);
const readings = ref([]);
const loadingReadings = ref(false);
const showingDetailId = ref(0);

const pagination = ref({
  page: 1,
  perPage: 50,
  total: 0,
  totalPages: 0,
  previous: null,
  next: null,
  isFiltered: false
});

const totalAlerts = computed(() => Object.values(props.breakdown).reduce((sum, count) => sum + Number(count || 0), 0));

// Ordenació del llistat (claus del backend), la mateixa que la llista «Assignades»:
// per defecte per consum
const DEFAULT_SORT = 'calculated_value';
const sortBy = ref(DEFAULT_SORT);
const sortDesc = ref(false);

// Identificador de la darrera petició: les respostes antigues no actualitzen el llistat
let latestRequestId = 0;

const loadAlertReadings = async (page = 1) => {
  if (!selectedAlert.value) return;
  const requestId = ++latestRequestId;
  loadingReadings.value = true;
  try {
    const result = await $ReadingApiService.getReadingsByBatchMinimal(
      props.batch_id, page, 'reader_alert=' + encodeURIComponent(selectedAlert.value),
      false, false, sortBy.value || DEFAULT_SORT, sortDesc.value
    );
    if (requestId !== latestRequestId) return;
    readings.value = result.results || [];
    Object.assign(pagination.value, {
      page: page,
      total: result.count,
      totalPages: Math.ceil((result.count || 0) / pagination.value.perPage),
      previous: result.previous,
      next: result.next
    });
  } catch (err) {
    console.error(err);
  } finally {
    if (requestId === latestRequestId) {
      loadingReadings.value = false;
    }
  }
};

const handleSort = (key) => {
  if (sortBy.value === key) {
    sortDesc.value = !sortDesc.value;
  } else {
    sortBy.value = key;
    sortDesc.value = false;
  }
  pagination.value.page = 1;
  // Fins que no arribi la primera pàgina del nou ordre no es pot canviar de pàgina:
  // si la petició falla, el llistat antic no es barreja amb pàgines del nou ordre
  pagination.value.next = null;
  pagination.value.previous = null;
  readings.value = [];
  loadAlertReadings(1);
};

const openAlert = (name) => {
  selectedAlert.value = name;
  showingDetailId.value = 0;
  // Cada tipus d'alerta comença amb l'ordre per defecte
  sortBy.value = DEFAULT_SORT;
  sortDesc.value = false;
  loadAlertReadings(1);
};

const backToList = () => {
  selectedAlert.value = null;
  readings.value = [];
};

const handlePageChange = (newPage) => {
  // No es canvia de pàgina mentre es carrega un canvi d'ordre o una altra pàgina
  if (loadingReadings.value) return;
  loadAlertReadings(newPage);
};

const onShowDetail = (id) => {
  showingDetailId.value = showingDetailId.value === id ? 0 : id;
};

const subRegionEntity = ref('');
const subRegionId = ref(0);
const showSubRegion = ref(false);

const openRegion = (e) => {
  subRegionEntity.value = e.entity;
  subRegionId.value = e.id;
  showSubRegion.value = true;
};

const closeSubRegion = () => {
  showSubRegion.value = false;
};
</script>

<template>
  <div class="relative h-full">
    <div v-if="!selectedAlert">
      <h2 class="text-xl font-semibold mb-2">{{ t('billing_block.reader_alerts') }}</h2>
      <p class="text-sm text-slate-500 mb-4">
        {{ t('common.total') }}: <span class="font-bold">{{ totalAlerts }}</span>
      </p>
      <ul class="divide-y divide-gray-100 border border-gray-200 rounded-md bg-white">
        <li v-for="(count, name) in breakdown" :key="name"
          class="flex justify-between items-center p-3 cursor-pointer hover:bg-slate-50"
          @click="openAlert(name)">
          <span class="font-medium">{{ name }}</span>
          <span class="inline-flex items-center gap-2">
            <span class="inline-flex items-center bg-red-100 text-red-700 text-sm rounded-full px-2 py-1">{{ count }}</span>
            <Icon name="fa6-solid:chevron-right" class="text-slate-400" />
          </span>
        </li>
      </ul>
    </div>

    <div v-else>
      <button type="button" class="mb-3 text-sky-600 hover:underline flex items-center gap-1" @click="backToList">
        <Icon name="fa6-solid:arrow-left" /> {{ t('common.previous') }}
      </button>
      <h2 class="text-lg font-semibold mb-4">{{ selectedAlert }}</h2>
      <!-- Capçaleres per ordenar les targetes: les mateixes columnes i graella que el llistat de lectures del pas 3 -->
      <div
        class="grid grid-cols-[24px,1.2fr,1fr,1fr,1fr,1fr,1fr,1fr,1fr,1fr,2fr,80px,40px,100px] gap-2 px-4 divide-x divide-gray-200 border-b border-gray-200 items-center bg-white">
        <span class="p-2"></span>
        <TableHeader class="p-3 text-xs font-medium uppercase tracking-wider" :label="t('common.contracts')" sortKey="contract__token" :currentSortBy="sortBy"
          :sortDesc="sortDesc" @sort="handleSort" />
        <span class="p-3 text-xs font-medium uppercase tracking-wider text-gray-400 truncate min-w-0">{{ t('common.type') }}</span>
        <span class="p-3 text-xs font-medium uppercase tracking-wider text-gray-400 truncate min-w-0">{{ t('billing_block.prev_leak') }}</span>
        <span class="p-3 text-xs font-medium uppercase tracking-wider text-gray-400 truncate min-w-0">{{ t('billing_block.previous_reading') }}</span>
        <TableHeader class="p-3 text-xs font-medium uppercase tracking-wider" :label="t('reading')" sortKey="reading_value" :currentSortBy="sortBy"
          :sortDesc="sortDesc" @sort="handleSort" />
        <span class="p-3 text-xs font-medium uppercase tracking-wider text-gray-400 truncate min-w-0">{{ t('billing_block.leak') }}</span>
        <TableHeader class="p-3 text-xs font-medium uppercase tracking-wider" :label="t('billing_block.consumption')" sortKey="calculated_value"
          :currentSortBy="sortBy" :sortDesc="sortDesc" @sort="handleSort" />
        <TableHeader class="p-3 text-xs font-medium uppercase tracking-wider" :label="t('service_block.is_general')" sortKey="meter__is_general" :currentSortBy="sortBy"
          :sortDesc="sortDesc" @sort="handleSort" />
        <TableHeader class="p-3 text-xs font-medium uppercase tracking-wider" :label="t('billing_block.estimated')" sortKey="is_estimated" :currentSortBy="sortBy"
          :sortDesc="sortDesc" @sort="handleSort" />
        <span class="p-3 text-xs font-medium uppercase tracking-wider text-gray-400 truncate min-w-0">{{ t('billing_block.alerts') }}</span>
        <TableHeader class="p-3 text-xs font-medium uppercase tracking-wider" :label="t('common.days')" sortKey="consumption_days" :currentSortBy="sortBy"
          :sortDesc="sortDesc" @sort="handleSort" />
        <span class="p-4"></span>
        <span class="p-3"></span>
      </div>
      <div v-if="loadingReadings" class="text-center py-4">{{ t('common.loading') }}...</div>
      <div v-else-if="readings.length === 0" class="text-center py-8 text-sm text-slate-400">{{ t('common.no_records') }}</div>
      <div v-else>
        <div v-for="reading in readings" :key="reading.id">
          <AtomsReadingEdit :reading="reading" :showDetail="showingDetailId == reading.id"
            @show-edit="onShowDetail" @open-region="openRegion" :allowChange="false" />
        </div>
        <Pagination v-if="readings.length > 0" :pagination="pagination" @update:page="handlePageChange" />
      </div>
    </div>

    <!-- Sub-region: contract/person/supply_point detail, stacked over this region -->
    <div role="region"
      class="fixed h-full border-l border-gray-100 top-0 right-0 transition-all duration-500 ease py-2 text-base bg-white w-[45%] z-50 shadow"
      :class="{ 'translate-x-0': showSubRegion, 'translate-x-full': !showSubRegion }">
      <div id="region_nav" class="mb-3 px-3">
        <button @click="closeSubRegion" class="px-2 py-1 text-sky-500 hover:bg-slate-200 active:bg-slate-300">
          <Icon name="fa6-solid:angles-right" class="text-slate-500" />
        </button>
      </div>
      <div class="px-10">
        <OrganismsContractRegion v-if="subRegionEntity === 'contract'" :id="subRegionId" :isSubRegion="true" />
        <OrganismsPersonRegion v-if="subRegionEntity === 'person'" :id="subRegionId" :isSubRegion="true" />
        <OrganismsSupplyPointRegion v-if="subRegionEntity === 'supply_point'" :id="subRegionId" :isSubRegion="true" />
      </div>
    </div>
  </div>
</template>
