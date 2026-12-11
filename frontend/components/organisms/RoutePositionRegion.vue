<script setup>
// Detall d'una posició de ruta (subregió de RouteRegion): adreça, dades de
// lectura i els punts de subministrament que hi ha a la posició.
import { ref, computed, watch, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import AppLoading from '~/components/atoms/AppLoading.vue';
import H1Region from '~/components/atoms/H1Region.vue';
import FieldDetail from '~/components/atoms/FieldDetail.vue';
import OptionsDropdown from '~/components/molecules/OptionsDropdown.vue';
import DropdownOption from '~/components/atoms/DropdownOption.vue';

const { t } = useI18n();

const props = defineProps({
  id: Number,
  isSubRegion: { type: Boolean, default: false },
  // Permís de modificar rutes: mostra el menú amb «Modificar». Sense valor
  // (p. ex. obert des d'un punt de subministrament), es consulta aquí.
  canChange: { type: Boolean, default: null },
});

// «Modificar» obre l'edició de la ruta amb la regió d'aquesta posició oberta
const editPosition = () => {
  if (!data.value?.route?.id) return;
  navigateTo({ path: `/service/routes/edit/${data.value.route.id}`, query: { position: data.value.id } });
};

const { $RouteApiService } = useNuxtApp();

const routePermissions = ref(null);
const canChange = computed(() => props.canChange ?? !!routePermissions.value?.can_change);
onMounted(async () => {
  if (props.canChange !== null) return;
  try {
    routePermissions.value = await $RouteApiService.getPermissions();
  } catch (err) {
    console.error(err);
  }
});

const pending = ref(true);
const error = ref(null);
const data = ref(null);

// Només la petició més recent pot tocar l'estat (una resposta antiga no ha de
// substituir el detall de la posició seleccionada ara)
let lastRequest = 0;

const getData = async () => {
  if (!props.id) return;
  const request = ++lastRequest;
  pending.value = true;
  error.value = null;
  try {
    const result = await $RouteApiService.getRoutePosition(props.id);
    if (request === lastRequest) data.value = result;
  } catch (err) {
    if (request !== lastRequest) return;
    error.value = err;
    data.value = null;
  } finally {
    if (request === lastRequest) pending.value = false;
  }
};

const coordinates = (item) => (
  item?.latitude != null && item?.longitude != null ? `${item.latitude}, ${item.longitude}` : null
);

watch(() => props.id, getData, { immediate: true });
</script>

<template>
  <div>
    <AppLoading v-if="pending" />
    <div v-else-if="error">
      <p>Error: {{ error.message }}</p>
      <button @click="getData" class="underline text-sky-500 hover:no-underline">{{ t('common.load_again') }}</button>
    </div>
    <div v-else-if="data">
      <div class="mb-4 flex justify-between relative">
        <div>
          <H1Region icon="fa6-solid:location-dot">
            {{ t('service_block.route_position') }} <span v-format-route-code>{{ data.token }}</span>
          </H1Region>
          <p v-if="data.route" class="text-sm text-slate-500">{{ t('route') }}: {{ data.route.name || data.route.token }}</p>
        </div>
        <OptionsDropdown v-if="canChange && data.route?.id" id="RoutePositionRegionOptions">
          <DropdownOption :name="`${t('common.modify')} ${t('service_block.route_position')}`"
            @click="editPosition" />
        </OptionsDropdown>
      </div>

      <div role="row" class="grid grid-cols-2">
        <FieldDetail :label="t('common.position')" :value="data.position" />
        <FieldDetail :label="t('common.name')" :value="data.name" />
      </div>
      <div role="row" class="grid grid-cols-2">
        <FieldDetail :label="t('address_block.address')" :value="data.address" />
        <FieldDetail :label="t('service_block.notebook')" :value="data.notebook" />
      </div>
      <div role="row" class="grid grid-cols-2">
        <FieldDetail :label="t('common.latitude') + ' / ' + t('common.longitude')" :value="coordinates(data)" />
      </div>
      <div role="row">
        <FieldDetail :label="t('common.reader_observation')" :value="data.reader_observation" wrapLabel />
      </div>

      <!-- Mapa petit: les posicions d'abans i d'després d'aquesta -->
      <div v-if="data.route?.id && data.position != null" class="mt-4">
        <label class="block text-xs font-medium text-slate-500 mb-0.5">{{ t('service_block.route_map_around') }}</label>
        <MoleculesRoutePositionsMap :routeId="data.route.id" :around="Number(data.position)" :count="5"
          :excludeId="data.id" :current="{ latitude: data.latitude, longitude: data.longitude }" :clickable="false"
          :subtitle="data.token || ''" />
      </div>

      <h2 class="mt-6 mb-2 font-semibold text-gray-700">
        {{ t('common.supply_points') }} ({{ data.supply_points?.length || 0 }})
      </h2>
      <p v-if="!data.supply_points?.length" class="text-slate-400">—</p>
      <ul v-else class="divide-y border-y">
        <li v-for="sp in data.supply_points" :key="sp.id" class="py-2 text-sm">
          <div class="flex items-center gap-2 min-w-0">
            <AtomsRedirectButton :id="sp.id" :path="'/service/supplypoints/'">
              <template #text>{{ sp.token }}</template>
            </AtomsRedirectButton>
            <span v-if="sp.status" class="text-xs text-slate-500">{{ sp.status }}</span>
            <span v-if="!sp.is_active" class="text-xs text-red-500">({{ t('common.inactive') }})</span>
          </div>
          <div class="text-slate-600 truncate" :title="sp.address">{{ sp.address || '—' }}</div>
          <div class="text-xs text-slate-500 flex flex-wrap gap-x-3">
            <span v-if="sp.placement">{{ t('service_block.placement') }}: {{ sp.placement }}</span>
            <span v-if="sp.meter_code">{{ t('meter') }}: {{ sp.meter_code }}</span>
            <span v-if="sp.property">{{ t('property') }}: {{ sp.property.name || sp.property.token }}</span>
            <span v-if="sp.cluster">
              {{ t('cluster') }}: {{ sp.cluster.token }}<template v-if="sp.cluster.nozzle_position != null">
                · {{ t('service_block.nozzle') }} {{ sp.cluster.nozzle_position }}</template>
            </span>
          </div>
        </li>
      </ul>
    </div>
  </div>
</template>
