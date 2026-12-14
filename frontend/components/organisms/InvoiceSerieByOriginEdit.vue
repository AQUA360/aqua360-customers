<script setup>
import { ref, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';
import H1Region from '~/components/atoms/H1Region.vue';

const { t } = useI18n();
const toast = useToast();
const { $apiManager } = useNuxtApp();
const apiHost = useRuntimeConfig().public.apiHost;

const BAIL_ORIGIN_TOKEN = 'fianca';

const pending = ref(true);
const error = ref(false);
const origins = ref([]);
const series = ref([]);
const savingId = ref(null);

const asList = (response) => (Array.isArray(response) ? response : (response?.results ?? []));

const getData = async () => {
  pending.value = true;
  error.value = false;
  try {
    const [originResponse, serieResponse] = await Promise.all([
      $apiManager.fetch(`${apiHost}/pricing/product-origin/?page_size=200`, 'GET'),
      $apiManager.fetch(`${apiHost}/billing/invoice-serie/?page_size=200`, 'GET'),
    ]);
    origins.value = asList(originResponse);
    series.value = asList(serieResponse);
  } catch (e) {
    error.value = true;
  } finally {
    pending.value = false;
  }
};

const hasBailOrigin = () => origins.value.some((origin) => origin.token === BAIL_ORIGIN_TOKEN);

const createBailOrigin = async () => {
  try {
    await $apiManager.fetch(`${apiHost}/pricing/product-origin/`, 'POST',
      JSON.stringify({ token: BAIL_ORIGIN_TOKEN, name: t('billing_block.bail_origin_name') }));
    await getData();
  } catch (e) {
    toast.error(t('common.error'));
  }
};

const saveSerie = async (origin, event) => {
  const value = event.target.value;
  const serieId = value === '' ? null : Number(value);
  savingId.value = origin.id;
  try {
    await $apiManager.fetch(`${apiHost}/pricing/product-origin/${origin.id}/`, 'PATCH',
      JSON.stringify({ invoice_serie: serieId }));
    origin.invoice_serie = serieId;
  } catch (e) {
    event.target.value = origin.invoice_serie ?? '';
    toast.error(t('common.error'));
  } finally {
    savingId.value = null;
  }
};

onMounted(getData);
</script>

<template>
  <div v-if="pending">
    <p>{{ $t('common.loading') }}...</p>
  </div>
  <div v-else-if="error">
    <p>{{ $t('common.error') }}</p>
    <button @click="getData" class="underline text-sky-500 hover:no-underline">{{ $t('common.load_again') }}</button>
  </div>
  <div v-else>
    <H1Region class="mb-3">{{ $t('billing_block.series_by_origin') }}</H1Region>
    <p class="text-sm text-slate-500 mb-3">{{ $t('billing_block.series_by_origin_help') }}</p>
    <div class="grid grid-cols-[1fr,16rem] gap-3 border-b text-slate-400 p-1">
      <span>{{ $t('common.origins') }}</span>
      <span>{{ $t('billing_block.series') }}</span>
    </div>
    <div v-for="origin in origins" :key="origin.id"
      class="grid grid-cols-[1fr,16rem] gap-3 border-b items-center bg-white p-1">
      <span class="font-semibold">{{ origin.name }}</span>
      <select class="input !py-1" :value="origin.invoice_serie ?? ''" :disabled="savingId === origin.id"
        @change="saveSerie(origin, $event)">
        <option value="">{{ $t('billing_block.series_by_origin_default') }}</option>
        <option v-for="serie in series" :key="serie.id" :value="serie.id">{{ serie.token }} · {{ serie.name }}</option>
      </select>
    </div>
    <button v-if="!hasBailOrigin()" class="button-secondary mt-4" @click="createBailOrigin">
      {{ $t('billing_block.create_bail_origin') }}
    </button>
  </div>
</template>
