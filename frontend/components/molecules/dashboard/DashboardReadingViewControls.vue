<script setup>
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';

// Controls de la card de lots de lectures: vista (mapa, llista o tots dos) i,
// amb tots dos, la disposició i l'ordre.
const view = defineModel('view', { type: String, required: true });
const layout = defineModel('layout', { type: String, required: true });
const order = defineModel('order', { type: String, required: true });

const { t } = useI18n();

const VIEWS = ['map', 'list', 'both'];
const LAYOUTS = ['side', 'stacked'];
const both = computed(() => view.value === 'both');
const mapFirst = computed(() => order.value === 'map_first');
const viewOptions = computed(() => VIEWS.map(v => ({ value: v, label: t(`home_dashboard.reading_view.${v}`) })));
const layoutOptions = computed(() => LAYOUTS.map(v => ({ value: v, label: t(`home_dashboard.reading_view.${v}`) })));
</script>

<template>
  <div class="flex flex-wrap items-center gap-2 text-xs">
    <div role="group" :aria-label="t('home_dashboard.reading_view.view')" class="inline-flex overflow-hidden rounded border border-slate-300">
      <button v-for="option in viewOptions" :key="option.value" type="button" :aria-pressed="view === option.value"
        class="px-2 py-1 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500"
        :class="view === option.value ? 'bg-sky-600 text-white' : 'bg-white text-slate-600 hover:bg-slate-100'"
        @click="view = option.value">{{ option.label }}</button>
    </div>
    <div v-if="both" role="group" :aria-label="t('home_dashboard.reading_view.layout')" class="inline-flex overflow-hidden rounded border border-slate-300">
      <template v-for="option in layoutOptions" :key="option.value">
        <!-- L'opció activa du dins un botó d'icona per intercanviar l'ordre del mapa i la llista -->
        <span v-if="layout === option.value" class="inline-flex items-center gap-1 bg-sky-600 py-0.5 pr-1 text-white">
          <button type="button" aria-pressed="true"
            class="py-0.5 pl-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-white">{{ option.label }}</button>
          <button type="button" :title="t('home_dashboard.reading_view.swap')" :aria-label="t('home_dashboard.reading_view.swap')"
            class="inline-flex h-5 w-5 cursor-pointer items-center justify-center rounded bg-white/20 hover:bg-white/35 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-white"
            @click="order = mapFirst ? 'list_first' : 'map_first'">
            <Icon :name="option.value === 'side' ? 'fa6-solid:arrows-left-right' : 'fa6-solid:arrows-up-down'" class="block text-[11px] leading-none" aria-hidden="true" />
          </button>
        </span>
        <button v-else type="button" aria-pressed="false"
          class="bg-white px-2 py-1 text-slate-600 hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-sky-500"
          @click="layout = option.value">{{ option.label }}</button>
      </template>
    </div>
  </div>
</template>
