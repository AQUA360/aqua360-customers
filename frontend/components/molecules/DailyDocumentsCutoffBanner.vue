<script setup lang="ts">
// Avís flotant (fixed): no ocupa espai al layout, que les pàgines calculen amb
// alçades fixes tipus calc(100vh - 200px). Avís visible de l'hora de generació dels documents diaris fins a mitjanit.
import { onMounted, ref } from 'vue';
import { useDailyDocumentsCutoff } from '~/composables/useDailyDocumentsCutoff';

const props = defineProps<{ hasActiveTemplates: boolean }>();

const { isAfterCutoff, cutoffLabel } = useDailyDocumentsCutoff();

// L'usuari pot moure l'avís a dalt o a baix perquè no li tapi botons; es recorda al navegador.
const POSITION_KEY = 'dailyDocumentsCutoffBannerPosition';
const position = ref<'top' | 'bottom'>('bottom');

onMounted(() => {
  if (localStorage.getItem(POSITION_KEY) === 'top') position.value = 'top';
});

const togglePosition = () => {
  position.value = position.value === 'bottom' ? 'top' : 'bottom';
  localStorage.setItem(POSITION_KEY, position.value);
};
</script>

<template>
  <div
    v-if="isAfterCutoff && props.hasActiveTemplates"
    role="alert"
    :class="position === 'top' ? 'top-20' : 'bottom-4'"
    class="pointer-events-none fixed right-4 z-30 flex w-[min(32rem,calc(100vw-2rem))] items-center gap-4 rounded-xl border border-amber-300 bg-gradient-to-r from-amber-50 via-amber-100 to-orange-100 px-5 py-4 text-amber-950 shadow-lg"
  >
    <span class="relative flex h-12 w-12 shrink-0 items-center justify-center" aria-hidden="true">
      <span class="absolute inline-flex h-full w-full rounded-full bg-amber-400 opacity-60 animate-ping"></span>
      <span class="relative inline-flex h-12 w-12 items-center justify-center rounded-full bg-amber-500 text-white shadow">
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class="h-6 w-6">
          <circle cx="12" cy="12" r="9" />
          <path d="M12 7v5l3 2" />
        </svg>
      </span>
    </span>
    <div class="min-w-0 flex-1">
      <p class="text-base font-semibold leading-tight">{{ $t('daily_documents_cutoff.title') }}</p>
      <p class="mt-1 text-sm text-amber-900/80">{{ $t('daily_documents_cutoff.message') }}</p>
    </div>
    <span class="shrink-0 rounded-full bg-amber-500/15 px-3.5 py-1.5 text-base font-semibold tabular-nums text-amber-800 ring-1 ring-amber-500/30">
      {{ cutoffLabel }}
    </span>
    <button
      type="button"
      class="pointer-events-auto shrink-0 rounded-full p-1.5 text-amber-800 transition hover:bg-amber-500/20"
      :title="$t(position === 'bottom' ? 'daily_documents_cutoff.move_top' : 'daily_documents_cutoff.move_bottom')"
      :aria-label="$t(position === 'bottom' ? 'daily_documents_cutoff.move_top' : 'daily_documents_cutoff.move_bottom')"
      @click="togglePosition"
    >
      <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class="h-5 w-5">
        <path v-if="position === 'bottom'" d="M6 15l6-6 6 6" />
        <path v-else d="M6 9l6 6 6-6" />
      </svg>
    </button>
  </div>
</template>
