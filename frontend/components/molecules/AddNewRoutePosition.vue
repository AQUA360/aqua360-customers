<script setup>
// Formulari d'una posició de ruta. La posició és dels punts de subministrament
// (no de la finca): es trien punts un a un, o tots els d'una finca o d'una
// bateria alhora. L'adreça de la posició, si no en té, s'agafa del primer punt
// en desar-la.
import { ref, watch, computed, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import debounce from 'lodash.debounce';
import Pagination from '~/components/molecules/Pagination.vue';

const { t } = useI18n();
const { $AddressHelper, $RouteApiService } = useNuxtApp();

const emit = defineEmits(['position_changed', 'show-subregion', 'loading']);

// Mentre arriba el detall de la posició (coordenades, adreça, punts) el formulari
// es mostra com a «carregant» i no com si aquests camps fossin buits
const loadingDetail = ref(false);
// No s'ha pogut carregar el detall: els punts podrien ser incomplets, així que
// no es pot desar (es quedaria la posició sense els que falten) fins a tornar-ho a provar
const detailError = ref(false);
let detailRequest = 0;
watch([loadingDetail, detailError], ([loading, failed]) => emit('loading', loading || failed));
const props = defineProps({
  isSubRegionOpen: Boolean,
  routeToken: {
    type: String,
    required: true,
  },
  numPositions: {
    type: Number,
    required: false,
  },
  selected_supply_points: {
    type: Array,
    required: false,
    default: () => []
  },
  // Es mostra mentre el panell afegeix els punts d'una finca o bateria
  loadingSupplyPoints: {
    type: Boolean,
    default: false
  },
  editingPosition: {
    type: Object,
    required: false,
    default: null
  },
  selectedOptions: {
    type: Array,
    required: false,
    default: () => []
  },
  routeId: {
    type: Number,
    required: false,
    default: null
  },
  insertAfterPosition: {
    type: Number,
    required: false,
    default: null
  }
});
// Des del primer render: el detall encara no hi és (vegeu loadData)
if (props.editingPosition?.id) loadingDetail.value = true;

const selected_supply_points = ref([]);

const currentPage = ref(1);
const perPage = ref(10);

const pagination = computed(() => {
  const total = selected_supply_points.value.length;
  const totalPages = Math.ceil(total / perPage.value);
  return {
    page: currentPage.value,
    perPage: perPage.value,
    total: total,
    totalPages: totalPages,
    previous: currentPage.value > 1 ? currentPage.value - 1 : null,
    next: currentPage.value < totalPages ? currentPage.value + 1 : null,
    isFiltered: false
  };
});

const paginatedSupplyPoints = computed(() => {
  const start = (currentPage.value - 1) * perPage.value;
  return selected_supply_points.value.slice(start, start + perPage.value);
});

const handlePageChange = (newPage) => {
  currentPage.value = newPage;
};

// Camps per mostrar un punt, tant si ve de la llista de punts com de la posició
const spStatus = (item) => item.status_name || item.status || '';
const spAddress = (item) => item.address_complete || item.address || '';
const spProperty = (item) => item.property_token || item.property?.token || '';
const spCluster = (item) => item.cluster?.token || item.cluster_nozzle_token || '';

const name = ref('');
const token = ref('');
const position = ref(0);
const notebook = ref('');
const reader_observation = ref('');
const latitude = ref('');
const longitude = ref('');
const positionDetail = ref(null); // detall de la posició desada (adreça)
// Adreça triada a mà (format d'AddPartialAddress); null: no es toca
const addressData = ref(null);
const editingAddress = ref(false);
const lastPosition = ref(0);
// null: no comprovat / valor invàlid, 'checking', 'free' o 'occupied'
const positionStatus = ref(null);
// Posició que ara té el número (per explicar que, en desar, correrà un número)
const positionOccupant = ref(null);
let positionCheckToken = 0;

// Adreça editada (AddPartialAddress, encara sense desar) en una línia
const pendingAddressText = (value) => {
  const street = [value.street_type?.label, value.street_name].filter(Boolean).join(' ');
  if (!street) return '';
  const number = value.streetNumberNumber != null
    ? [`${value.streetNumberNumber}${value.streetNumberSuffix || ''}`,
      value.streetNumberEnd != null ? `${value.streetNumberEnd}${value.streetNumberEndSuffix || ''}` : null]
      .filter(Boolean).join('-')
    : '';
  const city = typeof value.city === 'object' ? value.city?.label : null;
  return [street, number].filter(Boolean).join(', ') + (city ? ` - ${city}` : '');
};

const positionAddress = computed(() => {
  // Un canvi pendent d'adreça es veu al resum abans de desar
  const pending = addressData.value ? pendingAddressText(addressData.value) : '';
  if (pending) return pending;
  if (!positionDetail.value?.address_street) return '';
  return $AddressHelper.getAddressString(positionDetail.value);
});

const fetchOccupiedPositions = async () => {
  if (!props.routeId) return;
  try {
    const response = await $RouteApiService.getOccupiedPositions(props.routeId);
    if (response) {
      lastPosition.value = response.last_position || 0;
    }
  } catch (error) {
    console.error('Error loading occupied positions:', error);
  }
};

const checkPositionStatus = async (pos) => {
  const requestId = ++positionCheckToken;

  if (pos === null || pos === '' || Number.isNaN(Number(pos)) || Number(pos) < 1 || !props.routeId) {
    positionStatus.value = null;
    return;
  }

  const currentPosition = props.editingPosition?.position ? Number(props.editingPosition.position) : null;
  if (currentPosition !== null && Number(pos) === currentPosition) {
    positionStatus.value = 'free';
    return;
  }

  positionStatus.value = 'checking';
  const { occupied, occupant } = await $RouteApiService.checkPositionOccupied(props.routeId, Number(pos));
  if (requestId !== positionCheckToken) return; // a newer check superseded this one
  positionOccupant.value = occupied ? occupant : null;
  positionStatus.value = occupied ? 'occupied' : 'free';
};

const debouncedCheckPositionStatus = debounce(checkPositionStatus, 300);

watch(position, (newValue) => {
  debouncedCheckPositionStatus(newValue);
});

const deleteSupplyPoint = (supply_point) => {
  selected_supply_points.value = selected_supply_points.value.filter(s => s.id !== supply_point.id);
  const maxPage = Math.ceil(selected_supply_points.value.length / perPage.value) || 1;
  if (currentPage.value > maxPage) {
    currentPage.value = maxPage;
  }
  positionChanged();
}

const generateToken = (pos) => {
  if (props.routeToken == null) return '';
  const num = pos ? Number(pos) : 1;
  return `${props.routeToken}_${num}`;
};

const toNumberOrNull = (value) => {
  if (value === '' || value === null || value === undefined) return null;
  const parsed = Number(value);
  return Number.isNaN(parsed) ? null : parsed;
};

const getPosition = () => ({
  name: name.value,
  token: token.value,
  notebook: notebook.value,
  reader_observation: reader_observation.value,
  position: position.value,
  selected_supply_points: selected_supply_points.value,
  latitude: toNumberOrNull(latitude.value),
  longitude: toNumberOrNull(longitude.value),
  address: addressData.value
});

const addressChanged = (value) => {
  addressData.value = value;
  positionChanged();
};

const positionChanged = () => {
  emit('position_changed', getPosition());
}

// Selector al mapa: amb el mode actiu, un clic al mapa posa la latitud i la longitud
const picking = ref(false);
const onMapPick = ({ latitude: lat, longitude: lng }) => {
  latitude.value = lat;
  longitude.value = lng;
  picking.value = false;
  positionChanged();
};

// Only regenerate the token when the route order changes and we are creating a new record
const positionOrderChanged = () => {
  if (!props.editingPosition) {
    token.value = generateToken(position.value);
  }
  positionChanged();
}

const openRegion = (region) => {
  emit('show-subregion', region);
}

// Opcions per afegir punts a la posició
const addOptions = computed(() => [
  { region: 'supply_point', icon: 'fa6-solid:street-view', label: t('service_block.select_supply_point') },
  { region: 'property', icon: 'fa6-solid:house-chimney', label: t('service_block.route_add_property_supply_points') },
  { region: 'cluster', icon: 'fa6-solid:list', label: t('service_block.route_add_cluster_supply_points') },
]);

watch(() => props.selected_supply_points, (newValue) => {
  const oldIds = selected_supply_points.value.map(s => s.id).sort().join(',');
  const newIds = (newValue || []).map(s => s.id).sort().join(',');
  if (oldIds !== newIds) {
    selected_supply_points.value = [...(newValue || [])];
    positionChanged();
  }
}, { deep: true, immediate: true });

const loadData = async () => {
  positionDetail.value = null;
  detailError.value = false;
  addressData.value = null;
  editingAddress.value = false;
  if (props.editingPosition) {
    name.value = props.editingPosition.name || '';
    token.value = props.editingPosition.token || '';
    position.value = props.editingPosition.position || 0;
    notebook.value = props.editingPosition.notebook || '';
    reader_observation.value = props.editingPosition.reader_observation || '';
    latitude.value = props.editingPosition.latitude ?? '';
    longitude.value = props.editingPosition.longitude ?? '';
    currentPage.value = 1;

    if (props.editingPosition.selected_supply_points) {
      // Posició acabada de desar en aquesta sessió: els punts ja són a memòria
      selected_supply_points.value = [...props.editingPosition.selected_supply_points];
    } else if (props.editingPosition.supply_points) {
      selected_supply_points.value = [...props.editingPosition.supply_points];
    }
    if (props.editingPosition.id) {
      // Detall de la posició: adreça i punts actualitzats
      const requestId = ++detailRequest;
      // Les coordenades de la fila de la llista poden no ser-hi: buides fins que arribi el detall
      latitude.value = '';
      longitude.value = '';
      loadingDetail.value = true;
      try {
        const detail = await $RouteApiService.getRoutePosition(props.editingPosition.id);
        if (requestId !== detailRequest) return; // s'ha obert una altra posició mentrestant
        positionDetail.value = detail;
        if (!props.editingPosition.selected_supply_points) {
          selected_supply_points.value = [...(detail.supply_points || [])];
        }
        latitude.value = detail.latitude ?? '';
        longitude.value = detail.longitude ?? '';
      } catch (error) {
        console.error(error);
        if (requestId === detailRequest) detailError.value = true;
        // Sense el detall no s'envia res al pare (la selecció de punts pot ser incompleta)
        return;
      } finally {
        if (requestId === detailRequest) loadingDetail.value = false;
      }
    }
  } else {
    detailRequest++;
    loadingDetail.value = false;
    // New position
    name.value = '';
    notebook.value = '';
    reader_observation.value = '';
    latitude.value = '';
    longitude.value = '';
    selected_supply_points.value = [];
    currentPage.value = 1;

    if (props.insertAfterPosition !== null) {
      position.value = props.insertAfterPosition + 1;
    } else {
      position.value = (lastPosition.value || 0) + 1;
    }
    token.value = generateToken(position.value);
  }

  // Keep parent always synced with loaded values
  positionChanged();
};

watch(() => props.editingPosition?.id, (newId, oldId) => {
  // ONLY reload data if the ID actually changed (meaning we switched record)
  if (newId !== oldId) {
    loadData();
  }
});

// Quan es canvia de ruta des de la pròpia regió, recol·loquem la posició a la
// nova ruta (la primera lliure) i regenerem l'Ident.
watch(() => props.routeId, async (newId, oldId) => {
  if (newId === oldId) return;
  await fetchOccupiedPositions();
  position.value = (lastPosition.value || 0) + 1;
  token.value = generateToken(position.value);
  positionChanged();
});

// Re-initialize the insertion position if insertAfterPosition arrives after the initial mount
watch(() => props.insertAfterPosition, (insertAfter) => {
  if (props.editingPosition) return;
  if (insertAfter === null) return;
  position.value = insertAfter + 1;
  token.value = generateToken(position.value);
  positionChanged();
});

onMounted(async () => {
  if (props.editingPosition) {
    // Editant: el darrer número de la ruta només cal per a posicions noves, així
    // que no s'espera abans de carregar el detall (si no, el formulari es veu buit)
    fetchOccupiedPositions();
    await loadData();
  } else {
    await fetchOccupiedPositions();
    await loadData();
  }
});

</script>

<template>
  <div>
    <p v-if="loadingDetail" role="status" class="mb-2 flex items-center gap-2 rounded bg-sky-50 px-2 py-1 text-sm text-sky-700">
      <Icon name="fa6-solid:spinner" class="animate-spin" aria-hidden="true" />
      {{ t('service_block.route_position_loading') }}
    </p>
    <p v-else-if="detailError" role="alert" class="mb-2 flex items-center gap-2 rounded bg-red-50 px-2 py-1 text-sm text-red-700">
      <Icon name="fa6-solid:triangle-exclamation" aria-hidden="true" />
      {{ t('service_block.route_position_load_error') }}
      <button type="button" class="ml-auto underline hover:no-underline" @click="loadData">{{ t('common.load_again') }}</button>
    </p>
    <!-- Formulari compacte: etiquetes petites i camps curts en una mateixa fila -->
    <div class="grid grid-cols-4 gap-x-3 gap-y-2" :aria-busy="loadingDetail"
      :class="{ 'opacity-60 pointer-events-none select-none': loadingDetail }">
      <div class="col-span-2">
        <label class="field-label">{{ t('route') }}</label>
        <div class="flex items-center gap-1">
          <input type="text" :value="props.routeToken" class="input py-1.5 flex-1" disabled />
          <button @click="openRegion('route')" type="button"
            class="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-slate-300 bg-white text-sm text-slate-600 shadow-sm hover:bg-slate-100"
            :title="t('common.modify')" :aria-label="t('common.modify')">
            <Icon name="fa6-solid:pencil" />
          </button>
        </div>
      </div>
      <div>
        <label class="field-label">{{ t('common.code') }} *</label>
        <input
          required
          :readonly="props.editingPosition != null"
          :disabled="props.editingPosition != null"
          type="text"
          v-model="token"
          class="input py-1.5"
          :class="{ 'bg-slate-100': props.editingPosition != null }"
          @change="positionChanged()"
        />
      </div>
      <div>
        <label class="field-label">{{ t('service_block.route_order') }} *</label>
        <input type="number" min="1" step="1" v-model.number="position" @change="positionOrderChanged()" class="input py-1.5 required" />
        <p v-if="positionStatus === 'free'" class="mt-0.5 text-xs text-green-600">{{ t('service_block.position_free') }}</p>
        <!-- Número ocupat: no bloqueja; en desar, aquesta s'hi insereix i les següents corren un número -->
        <p v-else-if="positionStatus === 'occupied'" class="mt-0.5 text-xs text-amber-700" role="status">
          {{ t('service_block.position_occupied_insert', { token: positionOccupant?.token || '—' }) }}
          <span v-if="positionOccupant?.address" class="block text-slate-500">{{ positionOccupant.address }}</span>
        </p>
        <p v-else-if="positionStatus === 'checking'" class="mt-0.5 text-xs text-slate-400">{{ t('common.loading') }}...</p>
      </div>
      <div class="col-span-2">
        <label class="field-label">{{ t('common.name') }}</label>
        <input type="text" v-model="name" class="input py-1.5" @change="positionChanged()" />
      </div>
      <div class="col-span-2">
        <label class="field-label">{{ t('service_block.notebook') }}</label>
        <input type="text" v-model="notebook" class="input py-1.5" @change="positionChanged()" />
      </div>
      <div class="col-span-4">
        <label class="field-label">{{ t('common.reader_observation') }}</label>
        <input type="text" v-model="reader_observation" class="input py-1.5" @change="positionChanged()" />
      </div>

      <div class="col-span-4">
        <label class="field-label">{{ $t('common.supply_points') }}</label>
        <div v-if="selected_supply_points.length > 0 || loadingSupplyPoints || loadingDetail" class="text-gray-900 divide-y rounded shadow">
          <div v-if="selected_supply_points.length > 0"
            class="grid grid-cols-[1fr,0.8fr,2fr,1fr] divide-x text-sm text-center leading-4">
            <span class="p-1 text-slate-400">{{ t('common.code') }}</span>
            <span class="p-1 text-slate-400">{{ t('common.status') }}</span>
            <span class="p-1 text-slate-400">{{ t('address_block.address') }}</span>
            <span class="p-1 text-slate-400">{{ t('property') }} / {{ t('cluster') }}</span>
          </div>
          <div v-for="item in paginatedSupplyPoints" :key="item.id"
            class="group grid grid-cols-[1fr,0.8fr,2fr,1fr] divide-x text-sm text-center items-center">
            <div class="px-2 py-1 text-slate-800 break-words">{{ item.token }}</div>
            <div class="px-2 py-1 text-slate-800">
              <AtomsColorBadge v-if="item.status_color" :value="spStatus(item)" :color="item.status_color" />
              <span v-else>{{ spStatus(item) || '—' }}</span>
            </div>
            <div class="px-2 py-1 text-slate-800 break-words">{{ spAddress(item) || '—' }}</div>
            <div class="px-2 py-1 text-slate-800 relative text-xs">
              <span class="block">{{ spProperty(item) || '—' }}</span>
              <span v-if="spCluster(item)" class="block text-slate-500">{{ spCluster(item) }}</span>
              <button type="button"
                class="absolute cursor-pointer shadow-sm border text-sm w-6 h-6 bg-white right-1 top-1 rounded-md text-slate-600 hover:text-red-700 opacity-0 transition-all duration-300 focus:opacity-100 group-hover:opacity-100"
                :aria-label="t('common.delete')" @click="deleteSupplyPoint(item)">
                <Icon name="fa6-solid:trash" />
              </button>
            </div>
          </div>
          <div v-if="selected_supply_points.length > perPage" class="p-2 border-t">
            <Pagination :pagination="pagination" @update:page="handlePageChange" />
          </div>
          <div v-if="loadingSupplyPoints || loadingDetail" role="status" class="flex items-center gap-2 p-2 text-sm text-slate-500">
            <Icon name="fa6-solid:spinner" class="animate-spin" aria-hidden="true" />{{ t('common.loading') }}...
          </div>
        </div>
        <!-- Afegir punts: tres opcions a part de la llista, amb la icona de cada
             entitat (la mateixa del menú lateral) -->
        <div class="mt-2 grid grid-cols-1 sm:grid-cols-3 gap-2">
          <button v-for="option in addOptions" :key="option.region" type="button"
            @click="openRegion(option.region)" :disabled="loadingSupplyPoints"
            class="add-option group">
            <Icon :name="option.icon" class="text-base text-slate-400 transition-colors group-hover:text-sky-600" aria-hidden="true" />
            <span>{{ option.label }}</span>
          </button>
        </div>
      </div>

      <div class="col-span-2">
        <label class="field-label">{{ $t('service_block.route_address') }}</label>
        <div class="flex items-center gap-1">
          <p class="flex-1 py-1.5 text-sm text-slate-800">
            <span v-if="loadingDetail" class="inline-block h-4 w-48 rounded bg-slate-200 animate-pulse align-middle" />
            <template v-else>{{ positionAddress || $t('service_block.route_address_from_supply_point') }}</template>
          </p>
          <button type="button" @click="editingAddress = !editingAddress"
            class="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-slate-300 bg-white text-sm text-slate-600 shadow-sm hover:bg-slate-100"
            :class="{ '!bg-slate-200': editingAddress }"
            :title="t('common.modify')" :aria-label="t('common.modify')">
            <Icon name="fa6-solid:pencil" />
          </button>
        </div>
      </div>
      <div>
        <label class="field-label">{{ t('common.latitude') }}</label>
        <input type="number" step="any" v-model="latitude" class="input py-1.5" :class="{ 'animate-pulse bg-slate-100': loadingDetail }"
          :placeholder="loadingDetail ? t('common.loading') + '…' : ''" @change="positionChanged()" />
      </div>
      <div>
        <label class="field-label">{{ t('common.longitude') }}</label>
        <div class="flex items-center gap-1">
          <input type="number" step="any" v-model="longitude" class="input py-1.5 min-w-0" :class="{ 'animate-pulse bg-slate-100': loadingDetail }"
            :placeholder="loadingDetail ? t('common.loading') + '…' : ''" @change="positionChanged()" />
          <button type="button" @click="picking = !picking" :aria-pressed="picking"
            class="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-slate-300 bg-white text-sm text-slate-600 shadow-sm hover:bg-slate-100"
            :class="{ '!bg-sky-100 !border-sky-400 !text-sky-700': picking }"
            :title="t('service_block.route_map_pick')" :aria-label="t('service_block.route_map_pick')">
            <Icon name="fa6-solid:crosshairs" />
          </button>
        </div>
      </div>
      <!-- Mapa petit: les 5 posicions d'abans i les 5 d'després d'aquesta; amb el
           selector actiu, un clic hi posa les coordenades -->
      <div v-if="props.routeId && Number(position) >= 1" class="col-span-4">
        <label class="field-label">{{ t('service_block.route_map_around') }}</label>
        <div v-if="loadingDetail" role="status" class="flex h-56 items-center justify-center gap-2 rounded bg-slate-100 text-sm text-slate-500">
          <Icon name="fa6-solid:spinner" class="animate-spin" aria-hidden="true" />{{ t('service_block.route_map_loading') }}
        </div>
        <template v-else>
          <p v-if="picking" class="mb-1 text-xs text-sky-700">{{ t('service_block.route_map_pick_hint') }}</p>
          <MoleculesRoutePositionsMap :routeId="props.routeId" :around="Number(position)" :count="5"
            :excludeId="props.editingPosition?.id ?? null"
            :current="{ latitude, longitude }" :clickable="false" :picking="picking" :subtitle="token || ''" @pick="onMapPick" />
        </template>
      </div>
      <!-- Adreça de la posició triada a mà (si no, la del primer punt) -->
      <div v-if="editingAddress" class="col-span-4 rounded border border-slate-200 p-2">
        <MoleculesAddPartialAddress :data="positionDetail" @valueChanged="addressChanged" />
      </div>
    </div>
  </div>

</template>

<style scoped>
.field-label {
  @apply block text-xs font-medium text-slate-500 mb-0.5;
}
.add-option {
  @apply flex items-center justify-center gap-2 rounded-md border border-dashed border-slate-300 bg-slate-50 px-3 py-2 text-sm font-medium text-slate-600 text-center leading-tight transition-colors duration-200 motion-reduce:transition-none;
}
.add-option:enabled:hover {
  @apply border-sky-400 bg-sky-50 text-sky-700;
}
.add-option:focus-visible {
  @apply outline outline-2 outline-offset-2 outline-sky-500;
}
.add-option:disabled {
  @apply cursor-not-allowed opacity-50;
}
</style>
