<script setup>
import { ref, computed, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';

const { t } = useI18n();
const toast = useToast();
const { $ReadingBatchApiService } = useNuxtApp();

const props = defineProps({
  show: { type: Boolean, default: false },
  batchId: { type: [Number, String], required: true },
  missingReadings: { type: Number, default: 0 },
});

const emit = defineEmits(['close', 'applied']);

// PERIOD_START: inici del període del facturador, només les lectures dins del marge.
// DATE: totes les lectures a una data concreta, sense marge.
const mode = ref('PERIOD_START');
const targetDate = ref(null);
const marginDays = ref(5);

const preview = ref(null);
const previewError = ref(null);
const loadingPreview = ref(false);
const applying = ref(false);
// Descarta les respostes de previsualitzacions antigues.
let requestId = 0;

const params = computed(() => (mode.value === 'DATE'
  ? { target_date: targetDate.value }
  : { margin_days: Number(marginDays.value) || 0 }
));

const paramsValid = computed(() => {
  if (mode.value === 'DATE') return !!targetDate.value;
  const margin = Number(marginDays.value);
  return Number.isInteger(margin) && margin >= 1;
});

// A partir d'aquí el moviment ja no és un ajust de pocs dies: cal avisar.
const LARGE_MOVE_DAYS = 15;
const movedDays = (reading) =>
  Math.round(Math.abs(new Date(reading.new_date) - new Date(reading.reading_date)) / 86400000);
const isLargeMove = (reading) => movedDays(reading) > LARGE_MOVE_DAYS;

const toMove = computed(() => (preview.value?.readings || []).filter(r => r.status === 'move'));
const largeMoves = computed(() => toMove.value.filter(isLargeMove));
const skipped = computed(() => (preview.value?.readings || []).filter(r => r.status !== 'move'));

const canApply = computed(() =>
  paramsValid.value && !loadingPreview.value && !applying.value && !previewError.value && toMove.value.length > 0
);

const loadPreview = async () => {
  const currentRequest = ++requestId;
  preview.value = null;
  previewError.value = null;
  if (!paramsValid.value) return;
  loadingPreview.value = true;
  try {
    const result = await $ReadingBatchApiService.normalizeDates(props.batchId, { ...params.value, apply: false });
    if (currentRequest !== requestId) return;
    preview.value = result;
  } catch (error) {
    if (currentRequest !== requestId) return;
    console.error(error);
    previewError.value = error?.data?.error || t('common.error');
  } finally {
    if (currentRequest === requestId) loadingPreview.value = false;
  }
};

let debounce = null;
watch([mode, targetDate, marginDays, () => props.show], () => {
  if (!props.show) return;
  clearTimeout(debounce);
  // Els paràmetres han canviat: la previsualització anterior ja no val.
  requestId++;
  preview.value = null;
  previewError.value = null;
  debounce = setTimeout(loadPreview, 300);
}, { immediate: true });

const apply = async () => {
  if (!canApply.value) return;
  applying.value = true;
  try {
    const result = await $ReadingBatchApiService.normalizeDates(props.batchId, { ...params.value, apply: true });
    toast.success(t('billing_block.normalized_reading_dates_result', {
      count: result.normalized || 0,
      skipped: (result.skipped_future || 0) + (result.skipped_conflict || 0),
    }));
    emit('applied', result);
  } catch (error) {
    console.error(error);
    previewError.value = error?.data?.error || t('common.error');
  } finally {
    applying.value = false;
  }
};

const statusLabel = (status) => t(`billing_block.normalize_status_${status}`);
</script>

<template>
  <div v-if="show">
    <div class="fixed inset-0 bg-black bg-opacity-50 h-[150vh] z-40" @click="emit('close')"></div>
    <div class="fixed inset-0 z-50 flex items-center justify-center overflow-y-auto pointer-events-none">
      <div class="bg-white rounded-lg shadow-xl p-6 max-w-3xl w-full mx-4 my-auto relative pointer-events-auto">
        <button @click="emit('close')" class="absolute top-4 right-4 text-gray-500 hover:text-gray-700">
          <Icon name="fa6-solid:xmark" class="text-xl" />
        </button>

        <div class="mb-4">
          <h3 class="text-xl font-bold text-slate-800 mb-2">{{ t('billing_block.normalize_reading_dates') }}</h3>
          <p class="text-slate-500 text-sm">{{ t('billing_block.normalize_reading_dates_help') }}</p>
        </div>

        <div v-if="missingReadings > 0" class="mb-4 p-3 rounded-md bg-yellow-50 border border-yellow-300 text-sm text-yellow-800">
          <Icon name="fa6-solid:triangle-exclamation" class="mr-1" />
          {{ t('billing_block.normalize_missing_readings_warning', { count: missingReadings }) }}
        </div>

        <div class="flex flex-wrap items-end gap-x-6 gap-y-3 mb-4 text-sm text-slate-700">
          <label class="flex items-center">
            <input type="radio" value="PERIOD_START" v-model="mode" class="mr-2">
            {{ t('billing_block.normalize_to_period_start') }}
          </label>
          <label class="flex items-center">
            <input type="radio" value="DATE" v-model="mode" class="mr-2">
            {{ t('billing_block.normalize_to_date') }}
          </label>
          <AtomsInputDate v-if="mode === 'DATE'" v-model="targetDate" :label="t('billing_block.normalize_target_date')"
            class="max-w-xs !mb-0" />
          <label v-if="mode === 'PERIOD_START'" class="flex items-center">
            {{ t('billing_block.normalize_reading_dates_margin') }}
            <input type="number" min="1" step="1" v-model.number="marginDays"
              class="ml-2 w-20 rounded border border-slate-300 px-2 py-1">
          </label>
        </div>

        <div v-if="!loadingPreview && largeMoves.length"
          class="mb-4 p-3 rounded-md bg-orange-50 border border-orange-300 text-sm text-orange-800">
          <Icon name="fa6-solid:triangle-exclamation" class="mr-1" />
          {{ t('billing_block.normalize_large_margin_warning', { days: LARGE_MOVE_DAYS, count: largeMoves.length }) }}
        </div>

        <div class="mb-4 min-h-[8rem]">
          <div v-if="!paramsValid" class="text-sm text-slate-500">{{ t('billing_block.normalize_fill_params') }}</div>
          <div v-else-if="loadingPreview" class="flex items-center text-slate-500 text-sm">
            <Icon name="fa6-solid:spinner" class="animate-spin mr-2" /> {{ t('common.loading') }}...
          </div>
          <div v-else-if="previewError" class="p-3 rounded-md bg-red-50 border border-red-300 text-sm text-red-700">
            {{ previewError }}
          </div>
          <div v-else-if="preview">
            <p class="text-sm font-semibold mb-2">
              {{ t('billing_block.normalize_preview_summary', { move: toMove.length, skipped: skipped.length }) }}
            </p>
            <div v-if="preview.readings.length" class="max-h-80 overflow-y-auto border rounded-md divide-y text-sm">
              <div class="grid grid-cols-[2fr,1fr,1fr,1fr,1.5fr] gap-2 px-2 py-1 bg-slate-50 text-slate-500 sticky top-0">
                <span>{{ t('contract') }}</span>
                <span>{{ t('reading') }}</span>
                <span>{{ t('billing_block.normalize_current_date') }}</span>
                <span>{{ t('billing_block.normalize_new_date') }}</span>
                <span>{{ t('common.status') }}</span>
              </div>
              <div v-for="reading in preview.readings" :key="reading.id"
                class="grid grid-cols-[2fr,1fr,1fr,1fr,1.5fr] gap-2 px-2 py-1 items-center"
                :class="{ 'text-slate-400': reading.status !== 'move' }">
                <span>
                  {{ reading.contract || '-' }}
                  <Icon v-if="reading.is_estimated" name="fa6-solid:calculator" class="text-slate-400 ml-1"
                    :title="t('billing_block.estimated')" />
                </span>
                <span>{{ reading.reading_value }}</span>
                <span><AtomsDate :date="reading.reading_date" /></span>
                <span :class="{ 'text-orange-600 font-semibold': reading.status === 'move' && isLargeMove(reading) }">
                  <AtomsDate :date="reading.new_date" />
                  <span v-if="isLargeMove(reading)" :title="t('billing_block.normalize_large_move', { days: movedDays(reading) })">
                    <Icon name="fa6-solid:triangle-exclamation" class="ml-1" /> {{ movedDays(reading) }}d
                  </span>
                </span>
                <span :class="reading.status === 'move' ? 'text-green-600' : 'text-orange-600'">
                  {{ statusLabel(reading.status) }}
                  <template v-if="reading.copies">(+{{ reading.copies }})</template>
                </span>
              </div>
            </div>
          </div>
        </div>

        <div class="flex justify-end gap-3">
          <button type="button" class="button-default" @click="emit('close')">{{ t('common.cancel') }}</button>
          <button type="button" class="button-default flex items-center bg-sky-600 text-white disabled:opacity-50"
            :disabled="!canApply" @click="apply">
            <Icon v-if="applying" name="fa6-solid:spinner" class="animate-spin mr-2" />
            {{ t('billing_block.normalize_apply', { count: toMove.length }) }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
