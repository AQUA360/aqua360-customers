<script setup>
// Canvia la posició de ruta d'un punt de subministrament (la ruta és del punt,
// no de la finca): a una posició nova de la ruta o a una d'existent. Si el punt
// és d'una bateria, permet moure-hi tota la bateria. També el pot treure de ruta.
// Amb `clusterId` (sense punt), posa tots els punts de la bateria a la posició.
import { ref, computed, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';

const props = defineProps({
  supplyPointId: {
    type: Number,
    default: null
  },
  // Mode bateria: tots els punts de la bateria a la mateixa posició
  clusterId: {
    type: Number,
    default: null
  },
  effectiveRoute: {
    type: Object,
    default: null
  },
  // Identificador de la bateria del punt (si en té): activa l'opció de moure-la sencera
  clusterToken: {
    type: String,
    default: null
  }
});

const { t } = useI18n();
const toast = useToast();
const { $RouteApiService, $SupplyPointApiService } = useNuxtApp();

const open = defineModel('open', { type: Boolean, default: false });
const emit = defineEmits(['saved']);

const selectedRoute = ref(null); // { value, label }
const mode = ref('new'); // 'new' | 'existing'
const position = ref('');
const selectedPosition = ref(null); // { value, label }
const includeCluster = ref(true);
const attempted = ref(false);
const saving = ref(false);
const removing = ref(false);

const isClusterMode = computed(() => !props.supplyPointId && !!props.clusterId);
const hasRoute = computed(() => !isClusterMode.value && !!props.effectiveRoute?.position_id);
const busy = computed(() => saving.value || removing.value);

const routeLabel = (route) => [route?.route_token, route?.route_name].filter(Boolean).join(' - ');

const initState = () => {
  attempted.value = false;
  saving.value = false;
  removing.value = false;
  includeCluster.value = true;
  mode.value = 'new';
  position.value = '';
  selectedPosition.value = null;
  selectedRoute.value = hasRoute.value
    ? { value: props.effectiveRoute.route_id, label: routeLabel(props.effectiveRoute) }
    : null;
};

watch(open, (isOpen) => {
  if (isOpen) initState();
}, { immediate: true });

watch(() => selectedRoute.value?.value, () => {
  selectedPosition.value = null;
});

// AtomsInfiniteScrollVueSelect: (page, search) => { items: [{ value, label }], hasNextPage }
const loadRoutes = async (page = 1, search = '') => {
  const data = await $RouteApiService.getData(search || '', [], page);
  return {
    items: (data.results || []).map(route => ({
      value: route.id,
      label: [route.token, route.name].filter(Boolean).join(' - ')
    })),
    hasNextPage: !!data.next
  };
};

const positionLabel = (item) => {
  const supplyPoints = (item.supply_points || []).map(sp => sp.token).filter(Boolean);
  const extra = supplyPoints.length ? ` · ${supplyPoints.slice(0, 3).join(', ')}${supplyPoints.length > 3 ? '…' : ''}` : '';
  return `${item.position ?? ''} - ${item.token || ''}${extra}`;
};

const loadPositions = async (page = 1, search = '') => {
  if (!selectedRoute.value?.value) return { items: [], hasNextPage: false };
  const data = await $RouteApiService.getAllRoutePositions(search || '', page, 'position', false, selectedRoute.value.value);
  return {
    items: (data.results || []).map(item => ({ value: item.id, label: positionLabel(item) })),
    hasNextPage: !!data.next
  };
};

const toIntOrNull = (value) => {
  if (value === '' || value === null || value === undefined) return null;
  const parsed = parseInt(value, 10);
  return Number.isNaN(parsed) ? null : parsed;
};

const handleCancel = () => {
  if (busy.value) return;
  open.value = false;
};

const submit = async (data, loadingRef, successKey) => {
  loadingRef.value = true;
  try {
    if (isClusterMode.value) {
      const result = await $RouteApiService.assignSupplyPoints({ ...data, cluster_ids: [props.clusterId] });
      toast.success(t('service_block.route_cluster_assigned', { count: result?.supply_points ?? 0 }));
      emit('saved', result?.route_position ?? null);
      open.value = false;
      return;
    }
    const result = await $SupplyPointApiService.setRoute(props.supplyPointId, {
      ...data,
      include_cluster: !!props.clusterToken && includeCluster.value
    });
    toast.success(t(successKey));
    emit('saved', result?.effective_route ?? null);
    open.value = false;
  } catch (err) {
    console.error(err);
  } finally {
    loadingRef.value = false;
  }
};

const handleSave = async () => {
  attempted.value = true;
  if (busy.value || !selectedRoute.value?.value) return;
  if (mode.value === 'existing' && !selectedPosition.value?.value) return;
  const data = mode.value === 'existing'
    ? { route_id: selectedRoute.value.value, position_id: selectedPosition.value.value }
    : { route_id: selectedRoute.value.value, position: toIntOrNull(position.value) };
  await submit(data, saving, 'service_block.supply_point_route_saved');
};

const handleRemove = async () => {
  if (busy.value) return;
  await submit({ route_id: null }, removing, 'service_block.supply_point_route_reset_done');
};
</script>

<template>
  <Teleport to="body">
    <div v-if="open">
      <div class="fixed inset-0 bg-black bg-opacity-50 z-[60]" @click="handleCancel" />
      <div class="fixed inset-0 z-[70] flex items-center justify-center overflow-y-auto p-4" role="dialog"
        aria-modal="true" aria-labelledby="supply-point-route-title" @click="handleCancel">
        <div class="bg-white rounded-lg shadow-xl p-6 max-w-lg w-full relative" @click.stop>
          <button type="button" class="absolute top-4 right-4 text-gray-500 hover:text-gray-700"
            :aria-label="t('common.cancel')" :disabled="busy" @click="handleCancel">
            <Icon name="fa6-solid:xmark" class="text-xl" />
          </button>

          <h2 id="supply-point-route-title" class="text-lg font-semibold text-slate-800 mb-1 pr-8">
            {{ isClusterMode ? t('service_block.route_assign_cluster') : t('service_block.supply_point_route_change') }}
          </h2>
          <p class="text-sm text-slate-600 mb-4">
            {{ isClusterMode ? t('service_block.route_assign_cluster_help') : t('service_block.supply_point_route_help') }}
          </p>

          <div v-if="hasRoute" class="mb-4 text-sm text-slate-600 flex flex-wrap items-center gap-2">
            <span>{{ t('service_block.supply_point_route_current') }}:</span>
            <span class="font-medium text-slate-800">{{ effectiveRoute.position_token || routeLabel(effectiveRoute) }}</span>
          </div>

          <div class="space-y-3">
            <div>
              <AtomsInfiniteScrollVueSelect :labelText="t('route')" :loadFunction="loadRoutes"
                :item="selectedRoute" @update:modelValue="selectedRoute = $event" />
              <p v-if="attempted && !selectedRoute?.value" class="mt-1 text-xs text-red-600">
                {{ t('service_block.supply_point_route_required') }}
              </p>
            </div>

            <div class="flex flex-wrap gap-4 text-sm" role="radiogroup">
              <label class="flex items-center gap-2 cursor-pointer">
                <input v-model="mode" type="radio" value="new" />
                {{ t('service_block.route_position_mode_new') }}
              </label>
              <label class="flex items-center gap-2 cursor-pointer">
                <input v-model="mode" type="radio" value="existing" :disabled="!selectedRoute?.value" />
                {{ t('service_block.route_position_mode_existing') }}
              </label>
            </div>

            <div v-if="mode === 'new'">
              <label class="block text-sm font-medium text-slate-500 mb-1" for="sp-route-position">
                {{ t('common.position') }}
              </label>
              <input id="sp-route-position" v-model="position" type="number" min="1" step="1" class="input w-full"
                :placeholder="t('service_block.route_add_street_insert_at_placeholder')" />
            </div>
            <div v-else>
              <AtomsInfiniteScrollVueSelect :key="selectedRoute?.value" :labelText="t('common.position')"
                :loadFunction="loadPositions" :item="selectedPosition"
                @update:modelValue="selectedPosition = $event" />
              <p v-if="attempted && !selectedPosition?.value" class="mt-1 text-xs text-red-600">
                {{ t('service_block.route_position_existing_required') }}
              </p>
            </div>

            <label v-if="clusterToken && !isClusterMode" class="flex items-start gap-2 text-sm text-slate-700 cursor-pointer">
              <input v-model="includeCluster" type="checkbox" class="mt-0.5" />
              <span>{{ t('service_block.route_include_cluster', { cluster: clusterToken }) }}</span>
            </label>
          </div>

          <div class="flex flex-wrap justify-between gap-2 mt-6 pt-4 border-t border-slate-100">
            <button v-if="hasRoute" type="button" class="button-default flex items-center gap-2" :disabled="busy"
              @click="handleRemove">
              <Icon :name="removing ? 'fa6-solid:spinner' : 'fa6-solid:route'" :class="{ 'animate-spin': removing }" />
              {{ t('service_block.supply_point_route_reset') }}
            </button>
            <span v-else />
            <div class="flex gap-2">
              <button type="button" class="button-default" :disabled="busy" @click="handleCancel">
                {{ t('common.cancel') }}
              </button>
              <button type="button" class="button-primary flex items-center gap-2" :disabled="busy" @click="handleSave">
                <Icon :name="saving ? 'fa6-solid:spinner' : 'fa6-solid:floppy-disk'" :class="{ 'animate-spin': saving }" />
                {{ t('common.save') }}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>
