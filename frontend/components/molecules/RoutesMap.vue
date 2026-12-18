<script setup>
// Mapa de diverses rutes alhora (p. ex. les d'una plantilla de lot): cada ruta
// és una línia d'un color, amb les posicions en ordre de ruta, i una llegenda.
// Fa servir el mateix endpoint que RoutePositionsMap (una petició per ruta).
// Amb `batchId` és el mapa de progrés d'un lot de lectura: les rutes del lot
// i cada posició pintada segons l'estat de lectura (llegida, a mitges, pendent).
import { ref, computed, watch, onMounted, onBeforeUnmount, nextTick } from 'vue';
import { useI18n } from 'vue-i18n';
import 'leaflet/dist/leaflet.css';

const props = defineProps({
  // [{ id, name }]
  routes: { type: Array, default: () => [] },
  heightClass: { type: String, default: 'h-96' },
  // Lot de lectura: rutes i estat de cada posició (substitueix `routes`)
  batchId: { type: Number, default: null },
  // Diversos lots alhora ([{ id, name }]): el mateix mapa de progrés amb les rutes de tots
  batches: { type: Array, default: null },
  // Canvia-ho per tornar a carregar (p. ex. quan entren lectures noves)
  refreshKey: { type: Number, default: 0 },
  // Text que acompanya el títol del mapa ampliat (p. ex. el nom del lot)
  subtitle: { type: String, default: '' },
  // Mode lot: posició seleccionada (filtra el llistat) i posició sobre la qual s'està fent hover
  selectedPositionId: { type: Number, default: null },
  highlightedPositionId: { type: Number, default: null },
});
const emit = defineEmits(['select-position']);

const { t } = useI18n();
const { $RouteApiService, $ReadingBatchApiService } = useNuxtApp();

// Colors ben diferenciats per a les línies (Leaflet necessita el valor, no una classe)
// Estat de lectura de la posició (mode lot): verd, groc, gris
const STATUS_COLORS = { done: '#15803d', partial: '#f59e0b', pending: '#9ca3af' };
const STATUS_KEYS = { done: 'routes_map_status_done', partial: 'routes_map_status_partial', pending: 'routes_map_status_pending' };
const batchList = computed(() => props.batches ?? (props.batchId != null ? [{ id: props.batchId }] : null));
const progressMode = computed(() => batchList.value !== null);

// Sense verds, grocs/ambres ni grisos: són els colors d'estat del mapa del lot
const PALETTE = ['#2563eb', '#dc2626', '#9333ea', '#0891b2', '#db2777', '#7c2d12', '#4f46e5', '#be123c', '#0e7490', '#a21caf'];

const mapEl = ref(null);
const pending = ref(false);
const error = ref(null);
// [{ id, name, color, positions, withoutCoordinates }]
const layers = ref([]);

let L = null;
let map = null;
let resizeObserver = null;
let tiles = null;
let group = null;
let highlightGroup = null;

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
    group = null;
    highlightGroup = null;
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
const mapTitle = computed(() => t(progressMode.value ? 'service_block.batch_progress_map' : 'service_block.routes_map'));

const routeIds = computed(() => (progressMode.value ? `batch:${batchList.value.map(b => b.id).join(',')}` : props.routes.map(r => r.id).join(',')));
const drawnLayers = computed(() => layers.value.filter(l => l.positions.length));

// Filtres de la llegenda: rutes i estats amagats (clicar-los els amaga o els torna a mostrar)
const hiddenRoutes = ref(new Set());
const hiddenStatuses = ref(new Set());
const toggleIn = (setRef, key) => {
  const next = new Set(setRef.value);
  if (next.has(key)) next.delete(key); else next.add(key);
  setRef.value = next;
};
const toggleRoute = (id) => toggleIn(hiddenRoutes, id);
const toggleStatus = (status) => toggleIn(hiddenStatuses, status);
const hasFilters = computed(() => hiddenRoutes.value.size > 0 || hiddenStatuses.value.size > 0);
const resetFilters = () => {
  hiddenRoutes.value = new Set();
  hiddenStatuses.value = new Set();
};
const statusOf = (p) => (STATUS_COLORS[p.status] ? p.status : 'pending');
// Recompte per estat de les rutes visibles (el que es veu al mapa)
const statusCounts = computed(() => {
  const counts = { done: 0, partial: 0, pending: 0 };
  drawnLayers.value.forEach((route) => {
    if (hiddenRoutes.value.has(route.id)) return;
    route.positions.forEach((p) => { counts[statusOf(p)] += 1; });
  });
  return counts;
});
const withoutCoordinates = computed(() => layers.value.reduce((sum, l) => sum + l.withoutCoordinates, 0));

const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
));

const tooltipHtml = (route, p) => `<strong>${escapeHtml(route.name)}</strong> · ${escapeHtml(p.position)}. ${escapeHtml(p.token)}`
  + (p.address ? `<br><span>${escapeHtml(p.address)}</span>` : '')
  + (p.status ? `<br><span>${escapeHtml(t('service_block.routes_map_readings', { read: p.num_readings, total: p.num_meters }))}</span>` : '');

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
  // Mentre s'importava, una altra càrrega pot haver creat el mapa o el component s'ha desmuntat
  if (map || !mapEl.value) return;
  map = L.map(mapEl.value, { preferCanvas: true });
  watchSize();
  tiles = L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    // Crèdit obligatori de les dades i les tessel·les d'OpenStreetMap
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>',
  }).addTo(map);
  group = L.layerGroup().addTo(map);
  // Per sobre dels punts: anells de la posició seleccionada i de la que té el hover
  highlightGroup = L.layerGroup().addTo(map);
};

// Mode lot: l'estat ha de destacar per sobre de la ruta. Línies primes i
// suaus, punts grans amb vora blanca i, a sobre de tot, els llegits i els a
// mitges (els pendents, més petits, queden al fons)
const STATUS_ORDER = { pending: 0, partial: 1, done: 2 };
const STATUS_RADIUS = { done: 6, partial: 7, pending: 4 };

const draw = (fit = true) => {
  if (!map || !L) return;
  group.clearLayers();
  const all = [];
  const points = [];
  drawnLayers.value.forEach((route) => {
    if (hiddenRoutes.value.has(route.id)) return;
    const latlngs = route.positions.map(p => [p.latitude, p.longitude]);
    // La línia es manté encara que s'amaguin estats: dona context de la ruta
    L.polyline(latlngs, progressMode.value
      ? { color: route.color, weight: 2, opacity: 0.35 }
      : { color: route.color, weight: 3, opacity: 0.8 }).addTo(group);
    route.positions.forEach((p, index) => {
      if (progressMode.value && hiddenStatuses.value.has(statusOf(p))) return;
      points.push({ route, p, index });
    });
    all.push(...latlngs);
  });
  if (progressMode.value) {
    points.sort((a, b) => (STATUS_ORDER[a.p.status] ?? 0) - (STATUS_ORDER[b.p.status] ?? 0));
  }
  points.forEach(({ route, p, index }) => {
    const isEnd = index === 0 || index === route.positions.length - 1;
    const status = statusOf(p);
    const style = progressMode.value
      ? {
        radius: STATUS_RADIUS[status], color: '#ffffff', weight: status === 'pending' ? 1 : 2,
        fillColor: STATUS_COLORS[status], fillOpacity: status === 'pending' ? 0.8 : 1,
      }
      : { radius: isEnd ? 6 : 4, color: '#ffffff', weight: isEnd ? 2 : 1, fillColor: route.color, fillOpacity: 1 };
    const marker = L.circleMarker([p.latitude, p.longitude], style)
      .bindTooltip(tooltipHtml(route, p), { direction: 'top', offset: [0, -6] })
      .addTo(group);
    if (progressMode.value) marker.on('click', () => emit('select-position', p));
  });
  // S'encaixa als punts visibles (si n'hi ha) i, si no, a les línies
  const focus = points.length ? points.map(({ p }) => [p.latitude, p.longitude]) : all;
  if (fit && focus.length) map.fitBounds(L.latLngBounds(focus), { padding: [20, 20], maxZoom: 18 });
  drawHighlights();
};

// Anells sobre la posició seleccionada (blau fosc) i la que té el hover (taronja):
// mateix radi i gruix que la vora blanca del punt, que queda pintada del color de l'anell
const findPosition = (id) => {
  if (id == null) return null;
  // Només els punts que es veuen: si la ruta o l'estat estan amagats a la llegenda no hi ha res a ressaltar
  // (la selecció del pare es conserva i l'anell reapareix en tornar-los a mostrar)
  for (const route of drawnLayers.value) {
    if (hiddenRoutes.value.has(route.id)) continue;
    const p = route.positions.find(item => item.id === id);
    if (p) return hiddenStatuses.value.has(statusOf(p)) ? null : p;
  }
  return null;
};
const drawHighlights = () => {
  if (!map || !L || !highlightGroup) return;
  highlightGroup.clearLayers();
  if (!progressMode.value) return;
  const ring = (p, color) => {
    const status = statusOf(p);
    const latlng = [p.latitude, p.longitude];
    const radius = STATUS_RADIUS[status];
    const weight = status === 'pending' ? 1 : 2;
    // Còpia del punt per sobre dels altres (si n'hi ha de solapats) i, a sobre, l'anell
    L.circleMarker(latlng, {
      radius, color: '#ffffff', weight, fillColor: STATUS_COLORS[status], fillOpacity: 1, interactive: false,
    }).addTo(highlightGroup);
    L.circleMarker(latlng, { radius, color, weight, fill: false, interactive: false }).addTo(highlightGroup);
  };
  const selected = findPosition(props.selectedPositionId);
  if (selected) ring(selected, '#1e3a8a');
  // El hover va al final: queda per sobre de la seleccionada si és el mateix punt
  const hovered = findPosition(props.highlightedPositionId);
  if (hovered) ring(hovered, '#ea580c');
};
watch(() => [props.selectedPositionId, props.highlightedPositionId], drawHighlights);
watch([hiddenRoutes, hiddenStatuses], () => draw());

let loadToken = 0;
const load = async () => {
  const requestId = ++loadToken;
  if (progressMode.value ? !batchList.value.length : !props.routes.length) {
    layers.value = [];
    return;
  }
  pending.value = true;
  error.value = null;
  try {
    let routes, results;
    if (progressMode.value) {
      const batches = batchList.value;
      // Un lot no disponible (p. ex. ja no actiu) no ha de treure les capes dels altres lots
      const settled = await Promise.allSettled(batches.map(b => $ReadingBatchApiService.getPositionsProgress(b.id)));
      if (settled.length && settled.every(r => r.status === 'rejected')) throw settled[0].reason;
      const all = settled.map(r => (r.status === 'fulfilled' ? r.value : null));
      // Una ruta pot ser a diversos lots: l'id inclou el lot; amb diversos lots, el nom també
      routes = all.flatMap((data, i) => (data?.routes || []).map(r => ({
        ...r,
        id: batches.length > 1 ? `${batches[i].id}-${r.id}` : r.id,
        name: batches.length > 1 ? `${batches[i].name} · ${r.name || r.token}` : r.name,
      })));
      results = routes;
    } else {
      routes = props.routes;
      results = await Promise.all(routes.map(r => $RouteApiService.getRoutePositionsMap(r.id, {})));
    }
    if (requestId !== loadToken) return;
    // Lot o rutes diferents: els filtres d'abans ja no valen
    const ids = new Set(routes.map(r => r.id));
    if ([...hiddenRoutes.value].some(id => !ids.has(id))) resetFilters();
    layers.value = routes.map((r, index) => ({
      id: r.id,
      name: r.name || r.token,
      color: PALETTE[index % PALETTE.length],
      positions: results[index]?.positions || [],
      withoutCoordinates: results[index]?.without_coordinates || 0,
    }));
  } catch (err) {
    if (requestId !== loadToken) return;
    error.value = err;
    layers.value = [];
  } finally {
    if (requestId === loadToken) pending.value = false;
  }
  if (requestId !== loadToken) return;
  await nextTick();
  try {
    if (drawnLayers.value.length) {
      await initMap();
      map?.invalidateSize();
    }
    draw();
  } catch (err) {
    // P. ex. no s'ha pogut carregar Leaflet: es mostra l'error amb el botó de tornar-ho a provar
    if (requestId !== loadToken) return;
    error.value = err;
  }
};

watch(() => [routeIds.value, props.refreshKey], load);
onMounted(load);
onBeforeUnmount(() => {
  resizeObserver?.disconnect();
  map?.remove();
  map = null;
});
</script>

<template>
  <div>
  <Teleport to="body" :disabled="!expanded">
  <div :class="expanded ? 'fixed inset-0 z-[3000] flex flex-col gap-1 overflow-hidden bg-white p-3' : ''">
    <!-- Títol del mapa ampliat, a l'espai buit de baix a la dreta -->
    <span v-if="expanded" class="pointer-events-none absolute bottom-3 right-3 text-sm font-semibold text-slate-600">{{ mapTitle }}<template v-if="subtitle"> · {{ subtitle }}</template></span>
    <!-- Si el mapa no es veu (p. ex. ha fallat la càrrega amb la superposició oberta), es pot tancar igualment -->
    <button v-if="expanded && !drawnLayers.length" type="button" @click="toggleExpanded"
      :title="t('service_block.map_collapse')" :aria-label="t('service_block.map_collapse')"
      class="absolute right-3 top-3 z-[1001] flex h-8 w-8 items-center justify-center rounded border border-slate-300 bg-white text-slate-700 shadow hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500">
      <Icon name="fa6-solid:compress" aria-hidden="true" />
    </button>
    <div v-if="pending && !drawnLayers.length" :class="heightClass" role="status"
      class="flex items-center justify-center gap-2 rounded bg-slate-100 text-sm text-slate-500">
      <Icon name="fa6-solid:spinner" class="animate-spin motion-reduce:animate-none" aria-hidden="true" />{{ t('service_block.route_map_loading') }}
    </div>
    <p v-else-if="error" class="text-sm text-red-600" role="alert">
      {{ t('common.error') }}: {{ error.message }}
      <button type="button" class="ml-2 underline text-sky-500 hover:no-underline" @click="load">{{ t('common.load_again') }}</button>
    </p>
    <p v-else-if="!drawnLayers.length" class="py-6 text-center text-sm text-slate-400">
      {{ t('service_block.routes_map_empty') }}</p>
    <div v-show="drawnLayers.length" class="relative z-0" :class="{ 'min-h-0 flex-1 basis-0': expanded }">
      <div ref="mapEl" :key="mapKey" :class="[expanded ? 'absolute inset-0' : heightClass, { 'map-muted': progressMode }]" class="rounded border border-slate-200" />
      <button type="button" @click="toggleExpanded" :aria-pressed="expanded"
        :title="expanded ? t('service_block.map_collapse') : t('service_block.map_expand')"
        :aria-label="expanded ? t('service_block.map_collapse') : t('service_block.map_expand')"
        class="absolute right-2 top-2 z-[1000] flex h-8 w-8 items-center justify-center rounded border border-slate-300 bg-white text-slate-700 shadow hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500">
        <Icon :name="expanded ? 'fa6-solid:compress' : 'fa6-solid:expand'" aria-hidden="true" />
      </button>
      <div v-if="pending && drawnLayers.length" role="status"
        class="absolute right-12 top-2 z-[1000] flex items-center gap-1 rounded bg-white/90 px-2 py-0.5 text-xs text-slate-600 shadow">
        <Icon name="fa6-solid:spinner" class="animate-spin motion-reduce:animate-none" aria-hidden="true" />{{ t('common.loading') }}…
      </div>
    </div>
    <!-- Llegendes clicables: amaguen o mostren cada estat i cada ruta al mapa -->
    <ul v-if="progressMode && drawnLayers.length" class="mt-2 flex flex-wrap items-center gap-x-1 gap-y-1 text-xs text-slate-600">
      <li v-for="(color, status) in STATUS_COLORS" :key="status">
        <button type="button" :aria-pressed="!hiddenStatuses.has(status)" @click="toggleStatus(status)"
          class="inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500"
          :class="{ 'opacity-40 line-through': hiddenStatuses.has(status) }">
          <span class="inline-block h-2.5 w-2.5 rounded-full" :style="{ backgroundColor: color }" aria-hidden="true" />
          {{ t('service_block.' + STATUS_KEYS[status]) }}: <span class="tabular-nums font-semibold">{{ statusCounts[status] }}</span>
        </button>
      </li>
    </ul>
    <ul v-if="drawnLayers.length" class="mt-1 flex flex-wrap items-center gap-x-1 gap-y-1 text-xs text-slate-600">
      <li v-for="route in layers" :key="route.id">
        <button type="button" :disabled="!route.positions.length" :aria-pressed="!hiddenRoutes.has(route.id)" @click="toggleRoute(route.id)"
          class="inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 hover:bg-slate-100 disabled:hover:bg-transparent disabled:cursor-default focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500"
          :class="{ 'opacity-40 line-through': hiddenRoutes.has(route.id) }">
          <span class="inline-block h-1 w-5 rounded" :class="{ 'opacity-40': progressMode }" :style="{ backgroundColor: route.color }" aria-hidden="true" />
          {{ route.name }}
          <span v-if="!route.positions.length" class="text-slate-400">({{ t('service_block.routes_map_route_empty') }})</span>
        </button>
      </li>
      <li v-if="hasFilters">
        <button type="button" @click="resetFilters"
          class="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-sky-600 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500">
          <Icon name="fa6-solid:rotate-right" aria-hidden="true" />{{ t('service_block.routes_map_show_all') }}
        </button>
      </li>
    </ul>
    <p v-if="withoutCoordinates > 0" class="mt-1 text-xs text-slate-500">
      {{ t('service_block.route_map_without_coordinates', { count: withoutCoordinates }) }}
    </p>
  </div>
  </Teleport>
  </div>
</template>

<style scoped>
/* Mapa de progrés: fons en grisos perquè destaquin els colors d'estat */
.map-muted :deep(.leaflet-tile-pane) {
  filter: grayscale(1) opacity(0.75);
}
</style>
