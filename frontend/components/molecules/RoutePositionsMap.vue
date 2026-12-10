<script setup>
// Mapa de les posicions d'una ruta, unides per una línia en ordre de ruta.
// Inici en verd, final en vermell; clicar un punt emet `select` amb l'id.
// Amb `around` (número de posició) és el mapa petit de l'edició d'una posició:
// només les `count` posicions d'abans i les d'després, i la que s'edita
// (`current`, amb les coordenades del formulari) ressaltada al seu lloc.
import { ref, computed, watch, onMounted, onBeforeUnmount, nextTick } from 'vue';
import { useI18n } from 'vue-i18n';
import 'leaflet/dist/leaflet.css';

const props = defineProps({
  routeId: { type: Number, required: true },
  // Canvia-ho per tornar a carregar els punts (p. ex. després de desar o reordenar)
  refreshKey: { type: Number, default: 0 },
  selectedId: { type: Number, default: null },
  around: { type: Number, default: null },
  count: { type: Number, default: 5 },
  // Posició que s'edita: no surt entre les veïnes (es dibuixa amb `current`)
  excludeId: { type: Number, default: null },
  // Text que acompanya el títol del mapa ampliat (p. ex. el codi de la posició)
  subtitle: { type: String, default: '' },
  // { latitude, longitude } de la posició que s'edita o es crea
  current: { type: Object, default: null },
  // false: només de consulta (els punts mostren el tooltip però no es poden clicar)
  clickable: { type: Boolean, default: true },
  // Alçada del mapa (classe de Tailwind); per defecte, segons el mode
  heightClass: { type: String, default: null },
  // Mode selector: un clic al mapa emet `pick` amb { latitude, longitude }
  picking: { type: Boolean, default: false },
  // Ids de posicions afegides o modificades en aquesta sessió d'edició (color propi)
  newIds: { type: Array, default: () => [] },
  editedIds: { type: Array, default: () => [] },
});
const emit = defineEmits(['select', 'pick']);

const { t } = useI18n();
const { $RouteApiService } = useNuxtApp();

const mapEl = ref(null);
const pending = ref(true);
const error = ref(null);
const positions = ref([]);
const withoutCoordinates = ref(0);
// Fins al primer dibuix (Leaflet es carrega a part) el mapa encara no es veu
const drawn = ref(false);
// Mapa petit: posició següent fora de la finestra per cada costat (null = extrem de la ruta)
const beyond = ref({ before: null, after: null });

let L = null;
let map = null;
let resizeObserver = null;
let tiles = null;
let layer = null;
const markers = new Map();

// En ampliar/reduir, el mapa es reconstrueix de zero amb la mida nova: amb la
// mida canviada, Leaflet rebia les tessel·les però no les pintava
const mapKey = ref(0);
let rebuilding = false;
const rebuildMap = async () => {
  if (!map || rebuilding) return;
  rebuilding = true;
  try {
    // Es conserva el centre i el zoom de l'usuari
    const view = map._loaded ? { center: map.getCenter(), zoom: map.getZoom() } : null;
    map.remove();
    map = null;
    tiles = null;
    layer = null;
    markers.clear();
    drawn.value = false;
    mapKey.value += 1; // element nou per al mapa
    await nextTick();
    await initMap();
    if (view && map) map.setView(view.center, view.zoom, { animate: false });
    draw(!view);
  } finally {
    rebuilding = false;
  }
};

const { expanded, toggle: toggleExpanded } = useMapExpand(rebuildMap);
const mapTitle = computed(() => t(neighbourMode.value ? 'service_block.route_map_around' : 'service_block.route_map'));

// En clicar un punt es tanca l'ampliació perquè es vegi el detall que s'obre al costat
const selectPoint = (id) => {
  if (expanded.value) toggleExpanded();
  emit('select', id);
};

const neighbourMode = computed(() => props.around !== null && props.around !== undefined);
const mapHeight = computed(() => props.heightClass || (neighbourMode.value ? 'h-56' : 'h-80'));
// 0,0 és un valor per defecte, no una coordenada (Number(null) també és 0)
const isCoord = (v) => v !== null && v !== undefined && v !== '' && Number.isFinite(Number(v));
const hasCoords = (c) => !!c && isCoord(c.latitude) && isCoord(c.longitude)
  && !(Number(c.latitude) === 0 && Number(c.longitude) === 0);
const currentPoint = computed(() => (neighbourMode.value && hasCoords(props.current)
  ? { latitude: Number(props.current.latitude), longitude: Number(props.current.longitude) } : null));

// Hi ha res a dibuixar; en mode selector el mapa es mostra igualment (encara que
// estigui buit) perquè s'hi pugui triar la primera coordenada
const hasContent = computed(() => positions.value.length > 0 || !!currentPoint.value);
const showMap = computed(() => hasContent.value || props.picking);
// Vista inicial sense cap punt: la posició veïna més propera fora de la finestra
// o, si no n'hi ha, la mateixa vista general que el selector de coordenades
const FALLBACK_VIEW = { center: [40.4168, -3.7038], zoom: 6 };
const setFallbackView = () => {
  const near = beyond.value.before || beyond.value.after;
  if (near) map.setView([near.latitude, near.longitude], 17);
  else map.setView(FALLBACK_VIEW.center, FALLBACK_VIEW.zoom);
};

const COLORS = { line: '#0284c7', added: '#7c3aed', edited: '#db2777', point: '#0284c7', first: '#16a34a', last: '#dc2626', selected: '#f59e0b' };

const newIdSet = computed(() => new Set(props.newIds));
const editedIdSet = computed(() => new Set(props.editedIds));
const hasChanges = computed(() => newIdSet.value.size > 0 || editedIdSet.value.size > 0);

const markerStyle = (index, total, id) => {
  let color = COLORS.point;
  // Afegida o modificada mana sobre inici/final: és el que es vol veure en editar
  const changed = newIdSet.value.has(id) || editedIdSet.value.has(id);
  if (newIdSet.value.has(id)) color = COLORS.added;
  else if (editedIdSet.value.has(id)) color = COLORS.edited;
  else if (index === 0) color = COLORS.first;
  else if (index === total - 1) color = COLORS.last;
  const selected = id === props.selectedId;
  return {
    radius: selected ? 9 : (changed || index === 0 || index === total - 1 ? 7 : 5),
    color: selected ? COLORS.selected : '#ffffff',
    weight: selected ? 3 : 1.5,
    fillColor: color,
    fillOpacity: 1,
  };
};

const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
));

const tooltipHtml = (p) => `<strong>${escapeHtml(p.position)}.</strong> ${escapeHtml(p.token)}`
  + (p.address ? `<br><span>${escapeHtml(p.address)}</span>` : '');

// Mapa de tota la ruta: inici verd, final vermell, seleccionat ressaltat
const drawRoute = (points) => {
  const latlngs = points.map(p => [p.latitude, p.longitude]);
  L.polyline(latlngs, { color: COLORS.line, weight: 3, opacity: 0.7 }).addTo(layer);
  points.forEach((p, index) => {
    const marker = L.circleMarker([p.latitude, p.longitude], markerStyle(index, points.length, p.id))
      .bindTooltip(tooltipHtml(p), { direction: 'top', offset: [0, -6] })
      .addTo(layer);
    if (props.clickable) marker.on('click', () => selectPoint(p.id));
    markers.set(p.id, { marker, index });
  });
  return latlngs;
};

// Mapa petit: veïns d'abans → posició que s'edita → veïns d'després. Anell verd
// o vermell si s'hi veu l'inici o el final de la ruta; si no, la ruta continua
// i es dibuixa un tram discontinu cap a la posició següent (fora de la finestra)
const drawNeighbours = (points, current) => {
  const items = [
    ...points.filter(p => p.position < props.around).map(p => ({ p })),
    ...(current ? [{ current }] : []),
    ...points.filter(p => !(p.position < props.around)).map(p => ({ p })),
  ];
  const latlngs = items.map(({ p, current: c }) => (p ? [p.latitude, p.longitude] : [c.latitude, c.longitude]));
  if (latlngs.length > 1) L.polyline(latlngs, { color: COLORS.line, weight: 3, opacity: 0.7 }).addTo(layer);

  const dashed = { color: COLORS.line, weight: 3, opacity: 0.7, dashArray: '6 6' };
  if (beyond.value.before) {
    L.polyline([[beyond.value.before.latitude, beyond.value.before.longitude], latlngs[0]], dashed).addTo(layer);
  }
  if (beyond.value.after) {
    L.polyline([latlngs[latlngs.length - 1], [beyond.value.after.latitude, beyond.value.after.longitude]], dashed).addTo(layer);
  }

  items.forEach(({ p, current: c }, index) => {
    let ring = '#ffffff';
    if (index === 0 && !beyond.value.before) ring = COLORS.first;
    else if (index === items.length - 1 && !beyond.value.after) ring = COLORS.last;
    const isRing = ring !== '#ffffff';
    const marker = L.circleMarker(latlngs[index], {
      radius: c ? 8 : (isRing ? 6 : 5),
      color: ring,
      weight: isRing ? 3 : (c ? 2 : 1.5),
      fillColor: c ? COLORS.selected : COLORS.point,
      fillOpacity: 1,
    });
    if (c) {
      marker.bindTooltip(escapeHtml(t('service_block.route_map_current')), { direction: 'top', offset: [0, -8] });
    } else {
      marker.bindTooltip(tooltipHtml(p), { direction: 'top', offset: [0, -6] });
      if (props.clickable) marker.on('click', () => selectPoint(p.id));
    }
    marker.addTo(layer);
  });
  return latlngs;
};

// fit=false: no tornar a encaixar el mapa si la posició actual ja es veu
// (p. ex. després de triar-la al mapa, perquè no salti)
const draw = (fit = true) => {
  if (!map || !L) return;
  layer?.clearLayers();
  markers.clear();
  const points = positions.value;
  const current = currentPoint.value;
  if (!points.length && !current) {
    if (!map._loaded) setFallbackView();
    return;
  }
  const latlngs = neighbourMode.value ? drawNeighbours(points, current) : drawRoute(points);
  if (!neighbourMode.value) restyle(); // afegides/modificades i seleccionada per sobre
  drawn.value = true;
  // Mapa acabat de crear (encara sense vista) o posició fora de la vista: cal encaixar-lo
  if (!fit && (!map._loaded || !(current && map.getBounds().contains([current.latitude, current.longitude])))) fit = true;
  if (!fit) return;
  // Els trams discontinus no compten: el mapa s'ajusta als punts visibles
  map.fitBounds(L.latLngBounds(latlngs), { padding: [20, 20], maxZoom: 18 });
};

let loadToken = 0;
const load = async () => {
  if (!props.routeId) return;
  const requestId = ++loadToken;
  pending.value = true;
  error.value = null;
  try {
    const data = await $RouteApiService.getRoutePositionsMap(props.routeId, neighbourMode.value
      ? { around: props.around, count: props.count, exclude: props.excludeId }
      : {});
    if (requestId !== loadToken) return; // n'hi ha una de més nova
    positions.value = data?.positions || [];
    withoutCoordinates.value = data?.without_coordinates || 0;
    beyond.value = { before: data?.beyond_before || null, after: data?.beyond_after || null };
  } catch (err) {
    if (requestId !== loadToken) return;
    error.value = err;
    positions.value = [];
    beyond.value = { before: null, after: null };
  } finally {
    if (requestId === loadToken) pending.value = false;
  }
  if (requestId !== loadToken) return;
  await nextTick();
  if (showMap.value) {
    await initMap();
    // El contenidor pot haver estat amagat: Leaflet ha de recalcular la mida
    map?.invalidateSize();
  }
  draw();
};

// Si el contenidor canvia de mida (ampliar, finestra, layout), Leaflet ha de tornar a carregar tessel·les
const watchSize = () => {
  if (typeof ResizeObserver === 'undefined' || !mapEl.value) return;
  resizeObserver?.disconnect();
  resizeObserver = new ResizeObserver(() => map?.invalidateSize());
  resizeObserver.observe(mapEl.value);
};

const initMap = async () => {
  if (map || !mapEl.value || typeof window === 'undefined') return;
  L = await import('leaflet');
  // Canvas per a tota la ruta (molts punts); SVG al mapa petit (pocs punts i trams discontinus)
  map = L.map(mapEl.value, { preferCanvas: !neighbourMode.value });
  watchSize();
  tiles = L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    // Crèdit obligatori de les dades i les tessel·les d'OpenStreetMap
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>',
  }).addTo(map);
  layer = L.layerGroup().addTo(map);
  map.on('click', (e) => {
    if (!props.picking) return;
    emit('pick', { latitude: Number(e.latlng.lat.toFixed(6)), longitude: Number(e.latlng.lng.toFixed(6)) });
  });
};

// Ressalta la posició seleccionada sense tornar a dibuixar ni moure el mapa
// Ressalta la seleccionada i les afegides/modificades sense tornar a dibuixar ni moure el mapa
const restyle = () => {
  const total = positions.value.length;
  markers.forEach(({ marker, index }, id) => {
    marker.setStyle(markerStyle(index, total, id));
    if (newIdSet.value.has(id) || editedIdSet.value.has(id)) marker.bringToFront();
  });
  markers.get(props.selectedId)?.marker.bringToFront();
};
watch(() => [props.selectedId, props.newIds, props.editedIds], restyle, { deep: true });

watch(() => [props.routeId, props.refreshKey, props.excludeId], load);

// El número de posició es pot anar escrivint: esperem que s'aturi
let aroundTimer = null;
watch(() => props.around, () => {
  clearTimeout(aroundTimer);
  aroundTimer = setTimeout(load, 300);
});

// Les coordenades del formulari només mouen el punt ressaltat
// (per valor: el pare passa un objecte nou a cada render)
watch(() => [currentPoint.value?.latitude, currentPoint.value?.longitude], async () => {
  if (currentPoint.value && !map) {
    await nextTick();
    await initMap();
    map?.invalidateSize();
  }
  draw(false);
});

// En activar el selector sense cap punt, el mapa encara no existeix: es crea ara
watch(() => props.picking, async (picking) => {
  if (!picking || map) return;
  await nextTick();
  await initMap();
  map?.invalidateSize();
  draw(false);
});

onMounted(load);

onBeforeUnmount(() => {
  resizeObserver?.disconnect();
  clearTimeout(aroundTimer);
  map?.remove();
  map = null;
});
</script>

<template>
  <div>
  <Teleport to="body" :disabled="!expanded">
  <div :class="expanded ? 'fixed inset-0 z-[3000] flex flex-col gap-1 overflow-hidden bg-white p-3' : ''">
    <!-- Títol del mapa ampliat, a l'espai buit de baix a la dreta -->
    <span v-if="expanded" class="pointer-events-none absolute bottom-3 right-3 text-sm font-semibold text-slate-600">{{ mapTitle }}<template v-if="subtitle"> · <span v-format-route-code>{{ subtitle }}</span></template></span>
    <!-- Si el mapa no es veu (p. ex. ha fallat la càrrega amb la superposició oberta), es pot tancar igualment -->
    <button v-if="expanded && !showMap" type="button" @click="toggleExpanded"
      :title="t('service_block.map_collapse')" :aria-label="t('service_block.map_collapse')"
      class="absolute right-3 top-3 z-[1001] flex h-8 w-8 items-center justify-center rounded border border-slate-300 bg-white text-slate-700 shadow hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500">
      <Icon name="fa6-solid:compress" aria-hidden="true" />
    </button>
    <div v-if="pending && !positions.length && !currentPoint" :class="mapHeight" role="status"
      class="flex items-center justify-center gap-2 rounded bg-slate-100 text-sm text-slate-500">
      <Icon name="fa6-solid:spinner" class="animate-spin" aria-hidden="true" />{{ t('service_block.route_map_loading') }}
    </div>
    <p v-else-if="error" class="text-sm text-red-600" role="alert">
      {{ t('common.error') }}: {{ error.message }}
      <button type="button" class="ml-2 underline text-sky-500 hover:no-underline" @click="load">{{ t('common.load_again') }}</button>
    </p>
    <p v-else-if="!showMap" class="py-6 text-center text-sm text-slate-400">
      {{ neighbourMode ? t('service_block.route_map_no_neighbours') : t('service_block.route_map_empty') }}</p>
    <div v-show="showMap" class="relative z-0"
      :class="{ 'map-readonly': !clickable, 'map-picking': picking, 'min-h-0 flex-1 basis-0': expanded }">
      <div ref="mapEl" :key="mapKey" :class="expanded ? 'absolute inset-0' : mapHeight" class="rounded border border-slate-200" />
      <button type="button" @click="toggleExpanded" :aria-pressed="expanded"
        :title="expanded ? t('service_block.map_collapse') : t('service_block.map_expand')"
        :aria-label="expanded ? t('service_block.map_collapse') : t('service_block.map_expand')"
        class="absolute right-2 top-2 z-[1000] flex h-8 w-8 items-center justify-center rounded border border-slate-300 bg-white text-slate-700 shadow hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500">
        <Icon :name="expanded ? 'fa6-solid:compress' : 'fa6-solid:expand'" aria-hidden="true" />
      </button>
      <!-- Recarregant (després de desar, reordenar o canviar de posició): els punts d'abans es queden fins que arriben els nous -->
      <div v-if="(pending || !drawn) && hasContent" role="status"
        class="absolute right-12 top-2 z-[1000] flex items-center gap-1 rounded bg-white/90 px-2 py-0.5 text-xs text-slate-600 shadow">
        <Icon name="fa6-solid:spinner" class="animate-spin" aria-hidden="true" />{{ t('common.loading') }}…
      </div>
    </div>
    <!-- Llegenda dels colors de les posicions afegides/modificades -->
    <p v-if="!neighbourMode && hasChanges && positions.length" class="mt-1 flex flex-wrap gap-x-3 text-xs text-slate-500">
      <span v-if="newIdSet.size" class="inline-flex items-center gap-1">
        <span class="inline-block h-2.5 w-2.5 rounded-full" :style="{ backgroundColor: COLORS.added }" />{{ t('service_block.route_map_added') }}
      </span>
      <span v-if="editedIdSet.size" class="inline-flex items-center gap-1">
        <span class="inline-block h-2.5 w-2.5 rounded-full" :style="{ backgroundColor: COLORS.edited }" />{{ t('service_block.route_map_edited') }}
      </span>
    </p>
    <p v-if="!neighbourMode && withoutCoordinates > 0" class="mt-1 text-xs text-slate-500">
      {{ t('service_block.route_map_without_coordinates', { count: withoutCoordinates }) }}
    </p>
  </div>
  </Teleport>
  </div>
</template>

<style scoped>
/* Mapa de consulta: sense el cursor de mà sobre els punts */
.map-readonly :deep(.leaflet-interactive) {
  cursor: inherit;
}
/* Mode selector: creu a tot el mapa, també sobre els punts */
.map-picking :deep(.leaflet-container),
.map-picking :deep(.leaflet-interactive) {
  cursor: crosshair;
}
</style>
