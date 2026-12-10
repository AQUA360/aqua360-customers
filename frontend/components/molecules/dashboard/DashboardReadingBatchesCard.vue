<script setup>
import { ref, toRef, computed, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import DashboardCardFrame from './DashboardCardFrame.vue';
import DashboardReadingViewControls from './DashboardReadingViewControls.vue';
import { useDashboardCardData } from '~/composables/useDashboardCardData';

// Lots de lectures en curs, amb el progrés de les lectures de cada un, i el mapa
// dels lots pendents. Es pot veure el mapa, la llista o els dos (un al costat de
// l'altre o un sobre l'altre); l'elecció es recorda per card en aquest navegador.
const props = defineProps({
  item: { type: Object, required: true },
  editing: { type: Boolean, default: false },
});
const emit = defineEmits(['configure', 'remove']);

const { t } = useI18n();
const refreshKey = ref(0);
const config = toRef(() => props.item.config);
const { data, loading, error } = useDashboardCardData(props.item.key, config, refreshKey);

const VIEWS = ['map', 'list', 'both'];
const LAYOUTS = ['side', 'stacked'];
const ORDERS = ['map_first', 'list_first'];
const wide = computed(() => props.item.size === 'lg');
const storageKey = (name) => `dashboard_reading_batches_${name}_${props.item.id}`;
const stored = (name, allowed, fallback) => {
  try {
    const value = localStorage.getItem(storageKey(name));
    return allowed.includes(value) ? value : fallback;
  } catch { return fallback; }
};
const view = ref(stored('view', VIEWS, 'list'));
const layout = ref(stored('layout', LAYOUTS, 'side'));
const order = ref(stored('order', ORDERS, 'map_first'));
watch([view, layout, order], () => {
  try {
    localStorage.setItem(storageKey('view'), view.value);
    localStorage.setItem(storageKey('layout'), layout.value);
    localStorage.setItem(storageKey('order'), order.value);
  } catch { /* sense emmagatzematge: l'elecció no es recorda */ }
});

const showMap = computed(() => view.value !== 'list');
const showList = computed(() => view.value !== 'map');
const both = computed(() => view.value === 'both');
const mapFirst = computed(() => order.value === 'map_first');
</script>

<template>
  <DashboardCardFrame :card-key="item.key" :editing="editing" :loading="loading"
    @refresh="refreshKey++" @configure="emit('configure')" @remove="emit('remove')">
    <template v-if="wide && data" #actions>
      <DashboardReadingViewControls v-model:view="view" v-model:layout="layout" v-model:order="order"
        class="hidden md:flex mr-1" />
    </template>
    <div v-if="loading && !data">
      <AtomsSkeleton class="w-full" :height="3" :has_icon="false" />
    </div>
    <div v-else-if="error" class="text-sm text-red-600">
      {{ t('common.error_load') }}
      <button class="underline ml-1" @click="refreshKey++">{{ t('common.load_again') }}</button>
    </div>
    <div v-else-if="data">
      <!-- Amb la card ampla, els controls van al capçal (a partir de md); si no, sota el títol -->
      <DashboardReadingViewControls v-model:view="view" v-model:layout="layout" v-model:order="order"
        class="mb-3" :class="wide ? 'md:hidden' : ''" />
      <div :class="both && layout === 'side' ? 'grid gap-4 lg:grid-cols-2' : 'flex flex-col gap-4'">
      <div v-if="showMap" class="min-w-0" :class="mapFirst ? 'order-1' : 'order-2'">
        <p v-if="!data.map_batches.length" class="text-sm text-slate-400">{{ t('home_dashboard.reading_view.map_empty') }}</p>
        <MoleculesRoutesMap v-else :batches="data.map_batches" :refreshKey="refreshKey" heightClass="h-96" />
      </div>
      <div v-if="showList" class="min-w-0" :class="mapFirst ? 'order-2' : 'order-1'">
      <p v-if="!data.items.length" class="text-sm text-slate-400">{{ t('home_dashboard.cards.reading_batches_in_progress.empty') }}</p>
      <ul v-else class="space-y-3">
        <li v-for="batch in data.items" :key="batch.id">
          <NuxtLink :to="`/reading/reading-batches?id=${batch.id}`" class="block hover:bg-slate-50 rounded px-1 py-1">
            <div class="flex items-center justify-between gap-2 text-sm">
              <span class="font-medium text-slate-700 truncate">{{ batch.name }}</span>
              <!-- El color de l'estat és un codi (yellow, green...), no un color CSS -->
              <AtomsColorBadge v-if="batch.status" :value="batch.status.name" :color="batch.status.color" class="shrink-0" />
            </div>
            <div class="mt-1 h-2 w-full rounded-full bg-slate-100 overflow-hidden">
              <div class="h-full bg-sky-500 transition-all" :style="{ width: `${batch.progress}%` }" />
            </div>
            <div class="mt-1 flex flex-wrap gap-x-3 text-xs text-slate-500">
              <span>{{ t('home_dashboard.readings_read', { read: batch.readings_read, total: batch.readings_total }) }} ({{ batch.progress }}%)</span>
              <span v-if="batch.readings_alerts" class="text-amber-600">
                <Icon name="fa6-solid:triangle-exclamation" class="text-[10px]" />
                {{ t('home_dashboard.readings_alerts', { count: batch.readings_alerts }) }}
              </span>
            </div>
          </NuxtLink>
        </li>
      </ul>
      <NuxtLink v-if="data.count > data.items.length" to="/reading/reading-batches" class="block text-xs text-sky-600 hover:underline mt-2">
        {{ t('home_dashboard.see_all', { count: data.count }) }}
      </NuxtLink>
      </div>
      </div>
    </div>
  </DashboardCardFrame>
</template>
