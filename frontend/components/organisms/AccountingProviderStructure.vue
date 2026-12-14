<script setup>
import { computed, onMounted, ref } from 'vue';
import { useToast } from 'vue-toastification';

// Bloc genèric: pinta la taula que descriu el servidor ({ columns, results, count, notices }).
// No coneix cap ERP ni cap client; el plugin del servidor decideix columnes i textos.
const { t } = useI18n();
const toast = useToast();
const { $StratyaApiService } = useNuxtApp();

const open = ref(false);
const enabled = ref(false);
const loading = ref(false);
const loaded = ref(false);
const title = ref('');
const description = ref('');
const columns = ref([]);
const rows = ref([]);
const notices = ref([]);
const countLabel = ref('');
const searchQuery = ref('');

const columnKeys = computed(() => columns.value.map((column) => column.key));

const visibleRows = computed(() => {
  const query = searchQuery.value.trim().toLowerCase();
  if (!query) return rows.value;
  return rows.value.filter((row) =>
    columnKeys.value.some((key) => String(row[key] ?? '').toLowerCase().includes(query)),
  );
});

const displayCell = (value) => (value === null || value === undefined || value === '' ? '—' : value);

const load = async () => {
  open.value = true;
  loading.value = true;
  try {
    const response = await $StratyaApiService.getStructure();
    columns.value = response.columns ?? [];
    rows.value = response.results;
    notices.value = response.notices ?? [];
    countLabel.value = response.count_label ?? '';
    loaded.value = true;
  } catch (error) {
    console.error(error);
    toast.error(t('pricing_block.provider_load_error'));
  } finally {
    loading.value = false;
  }
};

onMounted(async () => {
  const status = await $StratyaApiService.getStatus();
  enabled.value = status.enabled;
  title.value = status.title || t('pricing_block.provider_structure');
  description.value = status.description || t('pricing_block.provider_structure_description');
});
</script>

<template>
  <section v-if="enabled" class="mt-8 overflow-hidden rounded-md border bg-white"
    style="--accent: #4338ca; --accent-soft: #c7d2fe; border-color: var(--accent-soft)">
    <header class="flex flex-wrap items-center justify-between gap-3 px-4 py-3" :class="{ 'border-b': open }" style="border-color: var(--accent-soft)">
      <div class="flex min-w-0 items-center gap-2.5">
        <span class="shrink-0 font-mono text-[11px] font-bold tracking-[0.14em]" style="color: var(--accent)">07</span>
        <div class="relative flex size-9 shrink-0 items-center justify-center">
          <span class="absolute left-0 top-0 h-2 w-2 border-l border-t border-indigo-200" />
          <span class="absolute right-0 top-0 h-2 w-2 border-r border-t border-indigo-200" />
          <span class="absolute bottom-0 left-0 h-2 w-2 border-b border-l border-indigo-200" />
          <span class="absolute bottom-0 right-0 h-2 w-2 border-b border-r border-indigo-200" />
          <Icon name="fa6-solid:diagram-project" class="size-3.5" style="color: var(--accent)" />
        </div>
        <div class="min-w-0">
          <p class="truncate text-sm font-bold text-sky-950">{{ title }}</p>
          <p class="max-w-3xl text-[11px] leading-snug text-slate-500">
            {{ description }}
          </p>
        </div>
      </div>

      <div class="flex shrink-0 items-center gap-2">
        <form v-if="loaded" role="search" class="flex min-w-0 items-center gap-1.5 rounded-md border bg-white px-2.5 py-1.5"
          style="border-color: var(--accent-soft)" @submit.prevent>
          <Icon name="fa6-solid:magnifying-glass" class="size-3 shrink-0" style="color: var(--accent)" />
          <input v-model="searchQuery" type="text" @input="open = true" :placeholder="t('dashboard.search')"
            class="w-32 bg-transparent text-[11px] text-sky-950 placeholder:text-slate-400 focus:outline-none sm:w-48"
            autocomplete="off" />
        </form>
        <button type="button" :disabled="loading"
          class="inline-flex items-center gap-1.5 rounded-md bg-[var(--accent-soft)] px-3 py-1.5 text-[11px] font-semibold text-[var(--accent)] transition-colors hover:bg-[var(--accent)] hover:text-white disabled:opacity-60"
          @click="load">
          <Icon name="fa6-solid:rotate" class="size-3" :class="{ 'animate-spin': loading }" />
          {{ loaded ? t('pricing_block.provider_refresh') : t('pricing_block.provider_fetch') }}
        </button>
        <button type="button" :aria-expanded="open" :title="open ? t('pricing_block.section_collapse') : t('pricing_block.section_expand')"
          :aria-label="open ? t('pricing_block.section_collapse') : t('pricing_block.section_expand')"
          class="inline-flex size-7 items-center justify-center rounded-md bg-[var(--accent-soft)] text-[var(--accent)] transition-colors hover:bg-[var(--accent)] hover:text-white"
          @click="open = !open">
          <Icon name="fa6-solid:chevron-down" class="size-3 transition-transform" :class="{ 'rotate-180': open }" />
        </button>
      </div>
    </header>

    <div v-show="open">
    <p v-if="!loaded && !loading" class="px-4 py-3 text-sm text-slate-500">
      {{ t('pricing_block.provider_not_loaded') }}
    </p>

    <div v-if="loading" class="space-y-2 px-4 py-3">
      <div v-for="n in 4" :key="n" class="h-6 animate-pulse rounded-sm bg-indigo-50" />
    </div>

    <template v-else-if="loaded">
      <p class="px-4 py-2 font-mono text-[10px] tracking-widest text-slate-500">
        {{ String(visibleRows.length).padStart(2, '0') }} {{ countLabel }}
        <span v-if="searchQuery.trim() && visibleRows.length !== rows.length">
          / {{ String(rows.length).padStart(2, '0') }}
        </span>
      </p>

      <div v-for="(notice, index) in notices" :key="index"
        class="mx-4 mb-3 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] text-amber-900">
        <p class="font-semibold">{{ notice.title }}</p>
        <p class="mt-1 font-mono">{{ notice.items.join(', ') }}</p>
      </div>

      <p v-if="!visibleRows.length" class="px-4 pb-4 text-sm text-slate-500">{{ t('common.no_records') }}</p>

      <div v-else class="max-h-[28rem] overflow-auto border-t" style="border-color: var(--accent-soft)">
        <table class="min-w-full border-separate border-spacing-0 text-left text-[11px]">
          <thead>
            <tr>
              <th v-for="column in columns" :key="column.key"
                class="sticky top-0 whitespace-nowrap border-b bg-indigo-50 px-3 py-2 font-mono text-[10px] font-semibold text-indigo-900"
                style="border-color: var(--accent-soft)">
                {{ column.label }}
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in visibleRows" :key="row.key" class="hover:bg-indigo-50/40" :class="{ 'opacity-50': row.muted }">
              <td v-for="column in columns" :key="column.key"
                class="whitespace-nowrap border-b px-3 py-1.5"
                :class="[column.mono ? 'font-mono' : '', displayCell(row[column.key]) === '—' ? 'text-slate-400' : 'text-slate-700']"
                style="border-color: #e0e7ff">
                {{ displayCell(row[column.key]) }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
    </div>
  </section>
</template>
