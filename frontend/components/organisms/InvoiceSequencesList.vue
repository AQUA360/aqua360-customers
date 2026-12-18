<script setup>
import { ref, onMounted } from 'vue';
import H1Region from '~/components/atoms/H1Region.vue';

const { $apiManager } = useNuxtApp();
const apiHost = useRuntimeConfig().public.apiHost;

const pending = ref(true);
const error = ref(false);
const sequences = ref([]);
const desynced = ref(new Set());

const getData = async () => {
  pending.value = true;
  error.value = false;
  try {
    const [response, desyncedResponse] = await Promise.all([
      $apiManager.fetch(`${apiHost}/billing/invoice-sequence/?page_size=500`, 'GET'),
      $apiManager.fetch(`${apiHost}/billing/invoice-sequence/desynced/`, 'GET'),
    ]);
    sequences.value = Array.isArray(response) ? response : (response?.results ?? []);
    desynced.value = new Set((desyncedResponse || []).map((item) => item.prefix));
  } catch (e) {
    error.value = true;
  } finally {
    pending.value = false;
  }
};

onMounted(getData);
</script>

<template>
  <div v-if="pending"><p>{{ $t('common.loading') }}...</p></div>
  <div v-else-if="error">
    <p>{{ $t('common.error') }}</p>
    <button @click="getData" class="underline text-sky-500 hover:no-underline">{{ $t('common.load_again') }}</button>
  </div>
  <div v-else class="pr-4">
    <H1Region class="mb-3">{{ $t('billing_block.series_counters') }}</H1Region>
    <p class="text-sm text-slate-500 mb-3">{{ $t('billing_block.series_counters_help') }}</p>
    <div class="grid grid-cols-[1fr,8rem,12rem] gap-3 border-b text-slate-400 p-1 text-sm">
      <span>{{ $t('billing_block.series_counters_prefix') }}</span>
      <span>{{ $t('billing_block.series_counters_last') }}</span>
      <span></span>
    </div>
    <div v-for="sequence in sequences" :key="sequence.id"
      class="grid grid-cols-[1fr,8rem,12rem] gap-3 border-b items-center bg-white p-1">
      <span class="font-mono">{{ sequence.prefix }}</span>
      <span>{{ sequence.last_number }}</span>
      <span v-if="desynced.has(sequence.prefix)" class="text-red-600 text-sm">
        <Icon name="fa6-solid:triangle-exclamation" /> {{ $t('billing_block.series_counters_desynced') }}
      </span>
    </div>
    <p v-if="!sequences.length" class="text-slate-500 p-2">{{ $t('common.no_results') }}</p>
  </div>
</template>
