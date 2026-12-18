<script setup>
import { formatDate } from '~/utils/date';
import FieldDetail from '~/components/atoms/FieldDetail.vue';
const { t } = useI18n();

const props = defineProps({
  contract_ids: {
    type: Array,
    default: []
  },
  supply_point_id: {
    type: Number,
    default: null
  },
  meter_id: {
    type: Number,
    default: null
  },
  isSubRegion: {
    type: Boolean,
    default: false
  },
  // Mostra una columna per triar una lectura existent com a lectura inicial (alta de contracte)
  selectableAsInitial: {
    type: Boolean,
    default: false
  },
  selectingDisabled: {
    type: Boolean,
    default: false
  },
  // Obre el detall amb les lectures de control visibles
  showControl: {
    type: Boolean,
    default: false
  },
  // true: la casella «Mostrar lectures de control» la porta el component de fora
  externalControlToggle: {
    type: Boolean,
    default: false
  }
});

const { $ReadingApiService } = useNuxtApp();

const data = ref([]);
const SubRegion = ref(props.isSubRegion);
const loading = ref(false);

// Photo modal state
const showPhotoModal = ref(false);
const modalPhoto = ref('');
const openPhotoModal = (photo) => {
  modalPhoto.value = photo || '';
  showPhotoModal.value = true;
}
const closePhotoModal = () => {
  showPhotoModal.value = false;
  modalPhoto.value = '';
}

// Info modal: foto i alertes (lector i telelectura) de la lectura
const infoReading = ref(null);
const hasReadingInfo = (reading) => !!(reading.photo || reading.reader_alert || reading.remote_alert);
const openInfoModal = (reading) => {
  infoReading.value = reading;
}
const closeInfoModal = () => {
  infoReading.value = null;
}

const showControlReadings = ref(props.showControl);

// Columnes del llistat: es poden reordenar arrossegant la capçalera (l'ordre es recorda al navegador)
const COLUMN_STORAGE_KEY = 'reading_detail_columns';
const DEFAULT_COLUMNS = ['date', 'invoice', 'reading', 'batch', 'origin', 'meter', 'contract', 'days', 'consumption', 'estimated', 'info'];
const columnOrder = ref([...DEFAULT_COLUMNS]);
const draggedColumn = ref(null);
const dragOverColumn = ref(null);

onMounted(() => {
  try {
    const saved = JSON.parse(localStorage.getItem(COLUMN_STORAGE_KEY) || 'null');
    if (Array.isArray(saved)) {
      // Només columnes conegudes; les noves s'afegeixen al final
      // 'flags' era l'antiga columna ajuntada d'estimada i control
      const known = saved.flatMap(c => (c === 'flags' ? ['estimated', 'control'] : [c])).filter(c => DEFAULT_COLUMNS.includes(c));
      columnOrder.value = [...known, ...DEFAULT_COLUMNS.filter(c => !known.includes(c))];
    }
  } catch (error) {
    console.error(error);
  }
});

const visibleColumns = computed(() =>
  columnOrder.value.filter(c => c !== 'contract' || !props.contract_ids || props.contract_ids.length === 0)
);

const onColumnDragStart = (col, event) => {
  draggedColumn.value = col;
  if (event?.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData('text/plain', col);
  }
};
const onColumnDragEnd = () => {
  draggedColumn.value = null;
  dragOverColumn.value = null;
};
const onColumnDrop = (target) => {
  const source = draggedColumn.value;
  onColumnDragEnd();
  if (!source || source === target) return;
  const order = columnOrder.value.filter(c => c !== source);
  const targetIndex = order.indexOf(target);
  const sourceIndex = columnOrder.value.indexOf(source);
  const targetOriginalIndex = columnOrder.value.indexOf(target);
  // Si es mou cap a la dreta, queda després de la destinació; cap a l'esquerra, abans
  order.splice(sourceIndex < targetOriginalIndex ? targetIndex + 1 : targetIndex, 0, source);
  columnOrder.value = order;
  try {
    localStorage.setItem(COLUMN_STORAGE_KEY, JSON.stringify(order));
  } catch (error) {
    console.error(error);
  }
};

// Les fotos de /media/ exigeixen el token: es carreguen només amb el modal obert.
const photoSrc = useAuthenticatedImage(() => (showPhotoModal.value ? modalPhoto.value : ''));

// A reading copied to other contracts sharing the meter (copied_from) is shown
// as a single row: copies are folded into their original when both are listed
const getOriginalId = (reading) => reading.copied_from?.id ?? reading.copied_from;

// Es carreguen sempre totes les lectures i les de control s'amaguen aquí: mostrar-les o amagar-les és immediat
const rows = computed(() => {
  const visible = data.value.filter(reading => showControlReadings.value || !reading.is_control);
  const listedIds = new Set(visible.map(reading => reading.id));
  const copiesByOriginal = {};
  for (const reading of visible) {
    const originalId = getOriginalId(reading);
    if (originalId && listedIds.has(originalId)) {
      (copiesByOriginal[originalId] ||= []).push(reading);
    }
  }
  return visible
    .filter(reading => !(getOriginalId(reading) && listedIds.has(getOriginalId(reading))))
    .map(reading => ({ ...reading, copies: copiesByOriginal[reading.id] || [] }));
});

const copiesTooltip = (element) => t('billing_block.reading_copies_tooltip', {
  count: element.copies.length,
  contracts: element.copies.map(copy => copy.contract?.token || '-').join(', ')
});

// Només la darrera petició pot actualitzar les dades (el filtre de control pot canviar amb una petició pendent)
let latestRequestId = 0;

const getData = async (load = true) => {
  const requestId = ++latestRequestId;
  // Si ja hi ha lectures a la vista, una recàrrega no les amaga amb el «carregant»
  loading.value = load && data.value.length === 0;
  try {
    const fetchPage = (page) => $ReadingApiService.getAll('', [], page, null, false, props.contract_ids, props.supply_point_id, props.meter_id, null);
    let response = await fetchPage(1);
    if (requestId !== latestRequestId) return;
    data.value = []
    data.value = response.results;
    // L'API pagina (50 per pàgina) i les de control es filtren aquí: es carreguen les pàgines que falten
    // perquè unes quantes lectures de control seguides no deixin fora les ordinàries
    let page = 1;
    while (response.next && page < 100) {
      page += 1;
      response = await fetchPage(page);
      if (requestId !== latestRequestId) return;
      data.value = [...data.value, ...response.results];
    }
  } catch (error) {
    console.error(error)
    // No es deixen a la vista les lectures d'una selecció anterior
    if (requestId === latestRequestId) data.value = [];
  } finally {
    if (requestId === latestRequestId) loading.value = false
  }
}

const deleteReading = async (id) => {
  if (!confirm(`${t('confirmation_text_block.confirm_delete')}`)) return;
  try {
    await $ReadingApiService.doDelete(id);
    data.value = data.value.filter(reading => reading.id !== id);
  } catch (error) {
    console.error(error)
  }
}

const emit = defineEmits(['show-detail', 'select-initial']);


// Lectures posteriors a `reading`: si es tria una lectura antiga com a inicial, totes les
// posteriors passaran a ser del contracte nou (s'avisa abans i en triar-la)
const readingTime = (reading) => reading?.reading_date ? new Date(reading.reading_date).getTime() : null;
const isNewerThan = (reading, reference) => {
  const a = readingTime(reading);
  const b = readingTime(reference);
  if (a == null || b == null || reading.id === reference.id) return false;
  return a > b || (a === b && reading.id > reference.id);
};
// Mateix criteri que el backend en finalitzar l'alta (move_newer_readings_to_contract):
// ni inicials ni de tancament, i només les pendents de facturar
const movesWithInitial = (reading) => reading.reading_value != null && !reading.is_initial && !reading.is_close && !reading.is_billed;
// Com a inicial només es pot triar la darrera lectura facturada o una de posterior: les
// anteriors ja tenen el consum facturat al contracte anterior i se solaparien els períodes.
// Si es tria una lectura facturada, el backend en duplica el valor (request-reading/).
const lastBilledReading = computed(() => data.value
  .filter(reading => reading.is_billed && !reading.is_control && reading.reading_value != null)
  .reduce((last, reading) => (last == null || isNewerThan(reading, last) ? reading : last), null));
const canSelectAsInitial = (reading) => reading.reading_value != null && !reading.is_initial && !reading.is_control
  && (lastBilledReading.value == null || reading.id === lastBilledReading.value.id || isNewerThan(reading, lastBilledReading.value));

const newerReadingsThan = (reference) => rows.value.filter(reading =>
  movesWithInitial(reading) && isNewerThan(reading, reference));

const hoveredReading = ref(null);
const onRowEnter = (reading) => {
  if (props.selectableAsInitial && canSelectAsInitial(reading)) hoveredReading.value = reading;
};
const willMoveToNewContract = (reading) => props.selectableAsInitial && hoveredReading.value != null
  && movesWithInitial(reading) && isNewerThan(reading, hoveredReading.value);

const selectRow = (reading) => {
  if (!props.selectableAsInitial || props.selectingDisabled || !canSelectAsInitial(reading)) return;
  emit('select-initial', reading, newerReadingsThan(reading));
};

const showDetail = function (component, id) {
  emit('show-detail', component, id)
}

onMounted(async () => {
  await getData();
});

// Els pares passen un array nou a cada render ([contract.id]): només es torna a carregar si canvien els contractes
watch(() => (props.contract_ids || []).join(','), async () => {
  data.value = [];
  await getData();
});

// El detall pot seguir obert mentre se'n canvia el punt de subministrament o el comptador
watch(() => `${props.supply_point_id}|${props.meter_id}`, async () => {
  data.value = [];
  await getData();
});

watch(() => props.showControl, (value) => {
  showControlReadings.value = value;
});


</script>

<template>
  <div v-if="loading">
    <div class="flex justify-center items-center mt-5">
      <Icon name="fa6-solid:spinner" class="animate-spin text-2xl text-slate-500" />
      <span class="ml-2">{{ $t('common.loading') }}...</span>
    </div>
  </div>
  <div v-else>
    <div v-if="data.length == 0" class="">
      <div class="footering text-slate-500 p-2">
        {{ t('common.no_data_found') }}
      </div>
    </div>
    <div v-else :class="{ 'overflow-x-auto': selectableAsInitial }">
      <p v-if="selectableAsInitial" class="flex items-center gap-2 text-sm text-slate-600 mb-1">
        <Icon name="fa6-solid:hand-pointer" class="text-emerald-600" />
        {{ t('contract_block.choose_existing_reading_hint') }}
      </p>
      <p v-if="selectableAsInitial" class="flex items-start gap-2 text-sm text-amber-700 bg-amber-50 border border-amber-200 rounded-md px-2 py-1.5 mb-1">
        <Icon name="fa6-solid:triangle-exclamation" class="text-amber-500 mt-0.5 shrink-0" />
        {{ t('contract_block.older_initial_reading_info') }}
      </p>
      <p v-if="selectableAsInitial && lastBilledReading" class="flex items-start gap-2 text-sm text-slate-600 mb-1">
        <Icon name="fa6-solid:circle-info" class="text-sky-500 mt-0.5 shrink-0" />
        {{ t('contract_block.initial_reading_billed_limit_info', {
          date: lastBilledReading.reading_date ? formatDate(lastBilledReading.reading_date) : '-',
        }) }}
      </p>
      <label v-if="!externalControlToggle"
        class="flex items-center justify-end gap-1.5 text-sm text-slate-600 cursor-pointer select-none mt-2">
        <input type="checkbox" v-model="showControlReadings"
          class="h-3.5 w-3.5 rounded border-slate-300 text-sky-600 focus:ring-sky-500" />
        <span>{{ t('billing_block.show_control_readings') }}</span>
      </label>
      <table class="min-w-full text-sm text-slate-800 mt-2">
        <thead>
          <tr class="bg-gray-100 border-b text-left">
            <!-- <th class="px-1.5 py-2"></th> -->
            <th v-if="selectableAsInitial" class="px-1.5 py-2 w-8"></th>
            <template v-for="col in visibleColumns" :key="col">
            <template v-if="col === 'date'">
            <th draggable="true" :title="t('common.drag_to_reorder_column')" @dragstart="onColumnDragStart(col, $event)" @dragover.prevent="dragOverColumn = col" @dragleave="dragOverColumn = null" @drop.prevent="onColumnDrop(col)" @dragend="onColumnDragEnd" :class="{ 'cursor-move': true, 'bg-sky-100': dragOverColumn === col && draggedColumn !== col }" class="px-1.5 py-2">{{ t('common.date') }}</th>
            </template>
            <template v-if="col === 'invoice'">
            <th draggable="true" :title="t('common.drag_to_reorder_column')" @dragstart="onColumnDragStart(col, $event)" @dragover.prevent="dragOverColumn = col" @dragleave="dragOverColumn = null" @drop.prevent="onColumnDrop(col)" @dragend="onColumnDragEnd" :class="{ 'cursor-move': true, 'bg-sky-100': dragOverColumn === col && draggedColumn !== col }" class="px-1.5 py-2">{{ t('invoice') }}</th>
            </template>
            <template v-if="col === 'reading'">
            <th draggable="true" :title="t('common.drag_to_reorder_column')" @dragstart="onColumnDragStart(col, $event)" @dragover.prevent="dragOverColumn = col" @dragleave="dragOverColumn = null" @drop.prevent="onColumnDrop(col)" @dragend="onColumnDragEnd" :class="{ 'cursor-move': true, 'bg-sky-100': dragOverColumn === col && draggedColumn !== col }" class="px-1.5 py-2">{{ t('reading') }}</th>
            </template>
            <template v-if="col === 'batch'">
            <th draggable="true" :title="t('common.drag_to_reorder_column')" @dragstart="onColumnDragStart(col, $event)" @dragover.prevent="dragOverColumn = col" @dragleave="dragOverColumn = null" @drop.prevent="onColumnDrop(col)" @dragend="onColumnDragEnd" :class="{ 'cursor-move': true, 'bg-sky-100': dragOverColumn === col && draggedColumn !== col }" class="px-1.5 py-2">{{ t('billing_block.reading_batch') }}</th>
            </template>
            <template v-if="col === 'origin'">
            <th draggable="true" :title="t('common.drag_to_reorder_column')" @dragstart="onColumnDragStart(col, $event)" @dragover.prevent="dragOverColumn = col" @dragleave="dragOverColumn = null" @drop.prevent="onColumnDrop(col)" @dragend="onColumnDragEnd" :class="{ 'cursor-move': true, 'bg-sky-100': dragOverColumn === col && draggedColumn !== col }" class="px-1.5 py-2">{{ t('common.origin') }}</th>
            </template>
            <template v-if="col === 'meter'">
            <th draggable="true" :title="t('common.drag_to_reorder_column')" @dragstart="onColumnDragStart(col, $event)" @dragover.prevent="dragOverColumn = col" @dragleave="dragOverColumn = null" @drop.prevent="onColumnDrop(col)" @dragend="onColumnDragEnd" :class="{ 'cursor-move': true, 'bg-sky-100': dragOverColumn === col && draggedColumn !== col }" class="px-1.5 py-2">{{ t('meter') }}</th>
            </template>
            <template v-if="col === 'contract'">
            <th draggable="true" :title="t('common.drag_to_reorder_column')" @dragstart="onColumnDragStart(col, $event)" @dragover.prevent="dragOverColumn = col" @dragleave="dragOverColumn = null" @drop.prevent="onColumnDrop(col)" @dragend="onColumnDragEnd" :class="{ 'cursor-move': true, 'bg-sky-100': dragOverColumn === col && draggedColumn !== col }" class="px-1.5 py-2">{{ t('contract') }}</th>
            </template>
            <template v-if="col === 'days'">
            <th draggable="true" :title="t('common.drag_to_reorder_column')" @dragstart="onColumnDragStart(col, $event)" @dragover.prevent="dragOverColumn = col" @dragleave="dragOverColumn = null" @drop.prevent="onColumnDrop(col)" @dragend="onColumnDragEnd" :class="{ 'cursor-move': true, 'bg-sky-100': dragOverColumn === col && draggedColumn !== col }" class="px-1.5 py-2">{{ t('billing_block.short_days') }}</th>
            </template>
            <template v-if="col === 'consumption'">
            <th draggable="true" :title="t('common.drag_to_reorder_column')" @dragstart="onColumnDragStart(col, $event)" @dragover.prevent="dragOverColumn = col" @dragleave="dragOverColumn = null" @drop.prevent="onColumnDrop(col)" @dragend="onColumnDragEnd" :class="{ 'cursor-move': true, 'bg-sky-100': dragOverColumn === col && draggedColumn !== col }" class="px-1.5 py-2">{{ t('billing_block.consumption') }}</th>
            </template>
            <template v-if="col === 'estimated'">
            <th draggable="true" :title="t('common.drag_to_reorder_column')" @dragstart="onColumnDragStart(col, $event)" @dragover.prevent="dragOverColumn = col" @dragleave="dragOverColumn = null" @drop.prevent="onColumnDrop(col)" @dragend="onColumnDragEnd" :class="{ 'cursor-move': true, 'bg-sky-100': dragOverColumn === col && draggedColumn !== col }" class="px-1.5 py-2">{{ t('billing_block.estimated') }}</th>
            </template>
            <template v-if="col === 'info'">
            <th draggable="true" :title="t('common.drag_to_reorder_column')" @dragstart="onColumnDragStart(col, $event)" @dragover.prevent="dragOverColumn = col" @dragleave="dragOverColumn = null" @drop.prevent="onColumnDrop(col)" @dragend="onColumnDragEnd" :class="{ 'cursor-move': true, 'bg-sky-100': dragOverColumn === col && draggedColumn !== col }" class="px-1.5 py-2">{{ t('common.info') }}</th>
            </template>
            </template>
          </tr>
        </thead>
        <tbody>
          <tr v-for="element in rows" :key="element.id" class="border-b"
            :class="{
              'bg-red-50': element.is_close && !element.is_control,
              'bg-slate-100 opacity-60': element.is_control,
              'bg-green-50': element.is_initial,
              'cursor-pointer hover:bg-emerald-50': selectableAsInitial && canSelectAsInitial(element) && !selectingDisabled,
              'opacity-50': selectableAsInitial && !canSelectAsInitial(element),
              '!bg-amber-50': willMoveToNewContract(element)
               }"
            :title="selectableAsInitial
              ? (canSelectAsInitial(element) ? t('contract_block.mark_as_initial_short')
                : (lastBilledReading && !element.is_initial && !element.is_control ? t('contract_block.initial_reading_before_billed') : null))
              : null"
            @mouseenter="onRowEnter(element)" @mouseleave="hoveredReading = null"
            @click="selectRow(element)">
            <td v-if="selectableAsInitial" class="px-1.5 py-2 text-center">
              <Icon v-if="willMoveToNewContract(element)" name="fa6-solid:arrow-right-to-bracket" class="text-amber-500"
                :title="t('contract_block.moves_to_new_contract')" />
              <Icon v-else-if="canSelectAsInitial(element)" name="fa6-regular:circle" class="text-slate-400" />
            </td>
            <!-- <td class="px-1.5 py-2">
              <button v-if="index == 0 && !element.invoice" @click="deleteReading(element.id)"
                class="text-red-500 hover:text-red-700">
                <Icon name="fa6-solid:trash" />
              </button>
            </td> -->
            <template v-for="col in visibleColumns" :key="col">
            <template v-if="col === 'date'">
            <td class="px-1.5 py-2">
              {{ element.reading_date ? formatDate(element.reading_date) : '-' }}
            </td>
            </template>
            <template v-if="col === 'invoice'">
            <td class="px-1.5 py-2">
              <button v-if="!isSubRegion && element.invoice"
                class="text-sky-600 underline cursor-pointer hover:text-sky-400 mx-1"
                @click="showDetail('InvoiceRegion', element.invoice.id)">{{ element.invoice.serie_final }} </button>
              <span v-else>{{ element.invoice ? element.invoice.serie_final : '-' }}</span>
            </td>
            </template>
            <template v-if="col === 'reading'">
            <td class="px-1.5 py-2">
              <div class="flex items-center gap-1">
                <span>{{ element.reading_value ? parseInt(element.reading_value) : '-' }}</span>
                <Icon v-if="element.is_fire" name="mdi:fire-hydrant" class="text-red-500" :title="t('common.fire_hydrant')" />
                <span v-if="element.copies.length > 0" :title="copiesTooltip(element)"
                  class="inline-flex items-center gap-0.5 rounded-full bg-sky-100 px-1.5 py-0.5 text-xs font-semibold text-sky-700 whitespace-nowrap cursor-help">
                  <Icon name="fa6-solid:copy" class="text-[10px]" />
                  {{ element.copies.length }}
                </span>
              </div>
            </td>
            </template>
            <template v-if="col === 'batch'">
            <td class="px-1.5 py-2 max-w-[6.5rem] truncate" :title="element.batch ? element.batch.name : null">{{ element.batch ? element.batch.name : '-' }}</td>
            </template>
            <template v-if="col === 'origin'">
            <td class="px-1.5 py-2 max-w-[6.5rem] truncate" :title="element.origin || null">{{ element.origin ? element.origin : '-' }}</td>
            </template>
            <template v-if="col === 'meter'">
            <td v-if="!isSubRegion && element.meter && !meter_id" class="px-1.5 py-2">
              <button class="text-sky-600 underline cursor-pointer hover:text-sky-400 mx-1"
                @click="showDetail('MeterRegion', element.meter.id)">{{ element.meter.code }}</button>
            </td>
            <td v-else class="px-1.5 py-2">{{ element.meter ? element.meter.code : '-' }}</td>
            </template>
            <template v-if="col === 'contract'">
            <td v-if="!isSubRegion && (!contract_ids || contract_ids.length == 0)" class="px-1.5 py-2">
              <button class="text-sky-600 underline cursor-pointer hover:text-sky-400 mx-1"
                @click="showDetail('ContractRegion', element.contract.id)">{{ element.contract.token }}</button>
            </td>
            <td v-else-if="!contract_ids || contract_ids.length == 0" class="px-1.5 py-2">{{ element.contract ?
              element.contract.token : '-' }}</td>
            </template>
            <template v-if="col === 'days'">
            <td class="px-1.5 py-2">{{ element.consumption_days ?? '-' }}</td>
            </template>
            <template v-if="col === 'consumption'">
            <td class="px-1.5 py-2 min-w-[70px]">
              <div>
                <span>
                  {{ element.calculated_value ? parseInt(element.calculated_value) : '-' }}
                </span>
                <abbr :title="t('billing_block.estimated_correction')" v-if="element.estimated_used && element.estimated_used > 0"
                  class="text-yellow-600 font-semibold">
                  - {{ parseInt(element.estimated_used) }}
                </abbr>
                m3
              </div>
              <div v-if="(element.leak_value && element.leak_value > 0)" class="text-xs font-bold">
                <p class="text-red-600">
                  {{ t('billing_block.leak') }}: {{ element.leak_value ? parseInt(element.leak_value) + ' m3' : '-' }}
                </p>
                <p class="text-green-600">
                  {{ t('common.real') }}: {{ element.real_consumption ? (parseInt(element.real_consumption) - parseInt(element.leak_value || 0)) + ' m3' : '-'
                  }}
                </p>
              </div>
            </td>
            </template>
            <template v-if="col === 'estimated'">
            <td class="px-1.5 py-2" v-if="element.is_estimated">
              <Icon name="fa6-solid:check" v-show="element.is_estimated" class="text-xl text-green-600" />
            </td>
            <td class="px-1.5 py-2" v-else>
              -
            </td>
            </template>
            <template v-if="col === 'info'">
            <td class="px-1.5 py-2">
              <button v-if="hasReadingInfo(element)" :title="t('common.reading_info')"
                class="text-sky-600 hover:text-sky-400 transition-colors duration-200"
                @click.stop="openInfoModal(element)">
                <Icon name="fa6-solid:eye" />
              </button>
              <span v-else>-</span>
            </td>
            </template>
            </template>
          </tr>
        </tbody>
      </table>
    </div>
  </div>

  <!-- Info modal -->
  <Teleport to="body">
    <div v-if="infoReading">
      <div class="fixed inset-0 bg-black bg-opacity-50 z-40" @click="closeInfoModal" />
      <div class="fixed inset-0 z-50 flex items-center justify-center overflow-y-auto pointer-events-none">
        <div class="bg-white rounded-lg shadow-xl p-4 max-w-sm w-full mx-4 my-auto relative pointer-events-auto">
          <button type="button" :title="t('common.close')" @click="closeInfoModal"
            class="absolute top-3 right-3 text-gray-500 hover:text-gray-700">
            <Icon name="fa6-solid:xmark" class="text-xl" />
          </button>

          <div class="mb-3">
            <h3 class="text-base font-bold text-slate-800 mb-1 flex items-center gap-2">
              <Icon name="fa6-solid:circle-info" class="text-slate-500 text-sm" />
              {{ t('common.reading_info') }}
            </h3>
            <p class="text-xs text-slate-500">
              {{ infoReading.reading_date ? formatDate(infoReading.reading_date) : '-' }}
              <span v-if="infoReading.meter?.code"> · {{ t('meter') }}: <span class="font-medium text-slate-700">{{ infoReading.meter.code }}</span></span>
            </p>
          </div>

          <div v-if="infoReading.reader_alert" class="mb-3">
            <h4 class="text-xs font-semibold text-slate-500 uppercase tracking-wide mb-1">{{ t('common.reader_alert') }}</h4>
            <p class="text-sm font-medium text-slate-800">{{ infoReading.reader_alert.name }}</p>
          </div>

          <div v-if="infoReading.remote_alert" class="mb-3">
            <h4 class="text-xs font-semibold text-slate-500 uppercase tracking-wide mb-1">{{ t('common.remote_alert') }}</h4>
            <p class="text-sm font-medium text-slate-800">{{ infoReading.remote_alert.name }}</p>
          </div>

          <div v-if="infoReading.alert_notes && (infoReading.reader_alert || infoReading.remote_alert)" class="mb-3">
            <h4 class="text-xs font-semibold text-slate-500 uppercase tracking-wide mb-1">{{ t('common.reading_alert_notes') }}</h4>
            <p class="text-sm text-slate-800">{{ infoReading.alert_notes }}</p>
          </div>

          <button v-if="infoReading.photo" type="button" class="button-default-xs text-xs flex items-center gap-1"
            @click="openPhotoModal(infoReading.photo)">
            <Icon name="fa6-solid:eye" /> {{ t('common.photo') }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>

  <!-- Photo modal -->
  <Teleport to="body">
    <div v-if="showPhotoModal">
      <div class="fixed inset-0 bg-black bg-opacity-50 z-[60]" @click="closePhotoModal" />
      <div class="fixed inset-0 z-[70] flex items-center justify-center overflow-y-auto pointer-events-none">
        <div class="bg-white rounded-lg shadow-xl p-6 max-w-3xl w-full mx-4 my-auto relative pointer-events-auto">
          <button type="button" :title="t('common.close')" @click="closePhotoModal"
            class="absolute top-4 right-4 text-gray-500 hover:text-gray-700">
            <Icon name="fa6-solid:xmark" class="text-xl" />
          </button>
          <h3 class="text-xl font-bold text-slate-800 mb-4 flex items-center gap-2">
            <Icon name="fa6-solid:camera" class="text-slate-500" />
            {{ t('common.photo') }}
          </h3>
          <img :src="photoSrc" alt="Photo" class="block max-h-[70vh] w-auto object-contain mx-auto rounded" />
          <div class="flex justify-end mt-4">
            <button type="button" class="button-default-xs text-xs flex items-center gap-1" @click="closePhotoModal">{{ t('common.close') }}</button>
          </div>
        </div>
      </div>
    </div>
  </Teleport>

</template>