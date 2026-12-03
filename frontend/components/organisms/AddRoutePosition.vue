<script setup>
import { ref, watch, computed, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';

const { t } = useI18n();
const toast = useToast();
const { $RouteApiService, $SupplyPointApiService } = useNuxtApp();

const emit = defineEmits(['selected', 'created', 'show-subregion', 'preview-position']);
const props = defineProps({
  route_id: Number,
  isSubRegionOpen: Boolean,
  selectedOptions: {
    type: Object,
    required: false,
  },
  routeToken: {
    type: String,
    required: true,
  },
  numPositions: {
    type: Number,
    required: false,
  },
  editingPosition: {
    type: Object,
    required: false,
    default: null
  },
  insertAfterPosition: {
    type: Number,
    required: false,
    default: null
  }
});
const openSubRegion = ref(props.isSubRegionOpen);
const addingProperty = ref(false);
const addingCluster = ref(false);
const editingSupplyPoints = ref(false);
const changingRoute = ref(false);
const loadingSupplyPoints = ref(false);

// Ruta seleccionada per aquesta posició: normalment és la del props.route_id,
// però es pot canviar des de la pròpia regió (veure openRegion('route')).
const selectedRouteId = ref(props.route_id);
const selectedRouteToken = ref(props.routeToken);

const selected_positions = ref([])
// Punts de la posició (la posició és dels punts, no de la finca)
const selected_supply_points = ref([])

const isEditing = computed(() => props.editingPosition !== null);

const positionData = ref(null);
// El formulari encara espera el detall de la posició: no es pot desar
const loadingPosition = ref(false);

const positionChanged = (position) => {
  positionData.value = position;
  if (position) {
    if (position.selected_supply_points) {
      const currentIds = selected_supply_points.value.map(s => s.id).sort().join(',');
      const newIds = position.selected_supply_points.map(s => s.id).sort().join(',');
      if (currentIds !== newIds) {
        selected_supply_points.value = [...position.selected_supply_points];
      }
    }
    if (position.position) {
      emit('preview-position', position.position);
    }
  }
  positionData.value = {
    ...positionData.value,
    selected_supply_points: selected_supply_points.value
  };
};

const addSupplyPoints = (supplyPoints) => {
  const existing = new Set(selected_supply_points.value.map(s => s.id));
  const added = (supplyPoints || []).filter(sp => !existing.has(sp.id));
  if (added.length) {
    selected_supply_points.value = [...selected_supply_points.value, ...added];
  }
};

// Una finca o una bateria afegeixen tots els seus punts a la posició. Es pot
// clicar més d'una abans que acabin: es continua «carregant» (i sense poder
// desar) fins que acaben totes.
let pendingLoads = 0;
const loadAndAdd = async (loader) => {
  pendingLoads++;
  loadingSupplyPoints.value = true;
  try {
    const response = await loader();
    addSupplyPoints(response?.results || []);
  } catch (error) {
    console.error(error);
  } finally {
    pendingLoads--;
    if (pendingLoads === 0) loadingSupplyPoints.value = false;
  }
};

const propertyClicked = (property) => loadAndAdd(() => $SupplyPointApiService.getByProperty(property.id));
const clusterClicked = (cluster) => loadAndAdd(() => $SupplyPointApiService.getByCluster(cluster.id));

const supplyPointClicked = (supplyPoint) => {
  if (selected_supply_points.value.some(s => s.id === supplyPoint.id)) {
    selected_supply_points.value = selected_supply_points.value.filter(s => s.id !== supplyPoint.id);
  } else {
    selected_supply_points.value = [...selected_supply_points.value, supplyPoint];
  }
}

const openRegion = (region) => {
  // Clear any existing sub-region flags first, but don't close the whole subregion
  addingProperty.value = false;
  addingCluster.value = false;
  editingSupplyPoints.value = false;
  changingRoute.value = false;

  switch (region) {
    case 'property':
      addingProperty.value = true;
      break;
    case 'cluster':
      addingCluster.value = true;
      break;
    case 'supply_point':
      editingSupplyPoints.value = true;
      break;
    case 'route':
      changingRoute.value = true;
      break;
  }

  if (!openSubRegion.value) {
    showSubRegion();
  }
}

const onRouteChanged = (route) => {
  if (!route) return;
  selectedRouteId.value = route.id;
  selectedRouteToken.value = route.token;
  closeSubRegion();
}

const positionClicked = (position) => {
  const index = selected_positions.value.findIndex(sp => sp.id == position.id);
  if (index == -1) {
    selected_positions.value.push(position);
  }
  else {
    selected_positions.value.splice(index, 1)
  }

  console.log(selected_positions.value);
};

const closeSubRegion = function () {
  openSubRegion.value = false;
  addingProperty.value = false;
  addingCluster.value = false;
  editingSupplyPoints.value = false;
  changingRoute.value = false;
  emit('show-subregion', false);
}
const showSubRegion = function () {
  openSubRegion.value = true;
  emit('show-subregion', true);
}

watch(() => props.selectedOptions, (newValue) => {
  selected_positions.value = newValue;
});

watch(() => props.editingPosition, (newValue) => {
  // Reset parent local state when the editing record changes or is closed/reopened
  positionData.value = null; // Reset position data to ensure fresh start
  // Cancel·lem qualsevol canvi de ruta pendent d'una sessió d'edició anterior
  selectedRouteId.value = props.route_id;
  selectedRouteToken.value = props.routeToken;
  if (newValue) {
    // If it's an existing position, try to extract already loaded objects if available
    // or let the child fetch them. But we need to sync parent state for subregions.
    selected_supply_points.value = [...(newValue.selected_supply_points || newValue.supply_points || [])];
  } else {
    selected_supply_points.value = [];
  }
}, { immediate: true, deep: true });

watch(() => props.isSubRegionOpen, (newValue) => {
  openSubRegion.value = newValue;
});

watch(() => props.route_id, (newValue) => {
  selectedRouteId.value = newValue;
});

watch(() => props.routeToken, (newValue) => {
  selectedRouteToken.value = newValue;
});

const save = async () => {
    let response = null;

    const data = {
      name: positionData.value.name,
      token: positionData.value.token,
      notebook: positionData.value.notebook,
      reader_observation: positionData.value.reader_observation,
      position: positionData.value.position,
      // La posició queda exactament amb aquests punts
      supply_points_ids: (positionData.value.selected_supply_points || []).map(sp => sp.id),
      route_id: selectedRouteId.value || 0,
      latitude: positionData.value.latitude,
      longitude: positionData.value.longitude
    }

    // Adreça triada a mà (mateix format que la de la finca)
    const address = positionData.value.address;
    if (address) {
      Object.assign(data, {
        address_city_id: address.city?.code || null,
        address_postal_code_id: address.cp?.code || null,
        address_street_id: address.streetId || null,
        address_street_name: address.street_name || null,
        address_street_type_id: address.street_type?.code || null,
        address_street_type_abbreviation: address.street_type?.label || null,
        address_street_number_id: address.streetNumberId || null,
        address_street_number_number: address.streetNumberNumber ?? null,
        address_street_number_number_end: address.streetNumberEnd || null,
        address_street_number_number_suffix: address.streetNumberSuffix || null,
        address_street_number_number_end_suffix: address.streetNumberEndSuffix || null,
        address_street_number_type: address.streetNumberType || null,
      });
    }

    // Si l'Ident. ja existeix a la ruta, s'hi afegeix un sufix numèric fins que
    // sigui únic (p. ex. per inserir entre dues posicions ocupades) i s'avisa.
    // props.selectedOptions és la ruta original: si s'ha canviat de ruta, no aplica.
    const routeChanged = selectedRouteId.value !== props.route_id;
    if (!routeChanged) {
      const otherTokens = new Set(
        props.selectedOptions
          .filter(p => !isEditing.value || p.id !== props.editingPosition?.id)
          .map(p => p.token)
      );
      if (otherTokens.has(data.token)) {
        const baseToken = data.token;
        let suffix = 1;
        while (otherTokens.has(`${baseToken}${suffix}`)) {
          suffix++;
        }
        data.token = `${baseToken}${suffix}`;
        toast.warning(t('service_block.duplicate_token_auto_renamed', { token: data.token }));
      }
    }

    try {
      if (isEditing.value) {
        response = await $RouteApiService.updateRoutePosition({ ...data, id: props.editingPosition.id });
      } else {
        response = await $RouteApiService.createRoutePosition(data);
      }

      // Punts en memòria perquè el panell d'edició els reutilitzi sense tornar-los a demanar
      response.selected_supply_points = positionData.value.selected_supply_points;
      response.name = positionData.value.name;

      emit('created', response);
    }
    catch (error) {
      console.error(error);
    }

};

onMounted(() => {
  selected_positions.value = [...props.selectedOptions];
});

</script>

<template>
  <div class="region__content h-full" :class="{ 'grid grid-cols-2 gap-4': openSubRegion }">
    <div class="h-full overflow-y-auto pb-6 pr-2" :class="{ 'pr-5': openSubRegion }">
      <h2 class="text-lg font-semibold mb-3">{{ t('common.select') }} {{ t('service_block.route_position') }}</h2>

      <div>
        <MoleculesAddNewRoutePosition @show-subregion="openRegion" @position_changed="positionChanged" @loading="loadingPosition = $event"
          :selectedOptions="props.selectedOptions"
          :selected_supply_points="selected_supply_points" :loadingSupplyPoints="loadingSupplyPoints"
          :isSubRegionOpen="props.isSubRegionOpen" :routeToken="selectedRouteToken" :numPositions="props.numPositions"
          :editingPosition="props.editingPosition" :routeId="selectedRouteId"
          :insertAfterPosition="props.insertAfterPosition" />
      </div>

      <button @click="save" :disabled="!positionData || loadingSupplyPoints || loadingPosition" class="button-primary mt-3">
        {{ isEditing ? t('common.save') : `${t('common.assign')} ${t('common.position')}` }}</button>
    </div>
    <!-- Subregió (selector de punts / finca / bateria / ruta), com a la resta del
         programa: panell fix a dalt a la dreta de la regió que el conté (RouteEdit,
         PropertyEdit), amb la fletxa de tancar a la mateixa alçada que la de la regió.
         La columna buida de la graella deixa el formulari a la meitat esquerra. -->
    <div v-if="openSubRegion" role="region" id="subregion"
      class="fixed top-0 right-0 h-full w-1/2 z-50 py-2 border-l border-gray-100 text-base bg-white flex flex-col overflow-hidden">
      <div id="region_nav" class="mb-3 px-3">
        <button type="button" @click="closeSubRegion()" class="px-2 py-1 text-sky-500 hover:bg-slate-200 active:bg-slate-300">
          <Icon name="fa6-solid:angles-right" class="text-slate-500" />
        </button>
      </div>
      <div class="pl-10 flex-1 overflow-hidden pr-2 flex flex-col">
        <MoleculesAddSupplyPoints v-if="editingSupplyPoints" :show="editingSupplyPoints"
          :selected_items="selected_supply_points" @item-clicked="supplyPointClicked" :multiple="true" />
        <MoleculesAddProperties v-if="addingProperty" :selected_items="[]"
          @item-clicked="propertyClicked" :multiple="false" :fitContainer="true" />
        <MoleculesAddClusters v-if="addingCluster" :selected_items="[]" :show="addingCluster"
          @item-clicked="clusterClicked" :multiple="true" />
        <MoleculesAddRoute v-if="changingRoute" :selected_items="[]" @item-clicked="onRouteChanged" />
      </div>
    </div>
  </div>
</template>
