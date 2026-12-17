<script setup>
import { ref, computed, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';
import H1Region from '~/components/atoms/H1Region.vue';

const props = defineProps({
  // Només el compte customers pot modificar sèries i regles; la resta, només ho veu.
  readOnly: { type: Boolean, default: false },
});

const { t } = useI18n();
const toast = useToast();
const { $apiManager } = useNuxtApp();
const apiHost = useRuntimeConfig().public.apiHost;

const BUSINESS_KINDS = ['consumption', 'registration', 'connection', 'supply', 'other', 'unpaid_fee', 'bail'];

const pending = ref(true);
const error = ref(false);
const rules = ref([]);
const series = ref([]);
const origins = ref([]);
const invoiceTypes = ref([]);
const savingId = ref(null);
const logs = ref([]);
const CANCELLED = Symbol('cancelled');

const emptyRule = () => ({ name: '', origin: null, invoice_type: null, business_kind: null, product: null, serie: null });
const newRule = ref(emptyRule());
const productResults = ref([]);
const selectedProduct = ref(null);
const productLoading = ref(false);
let productSearchTimer = null;
let productSearchCounter = 0;

const asList = (response) => (Array.isArray(response) ? response : (response?.results ?? []));
const url = (path) => `${apiHost}${path}`;
const kindLabel = (kind) => (kind ? t(`billing_block.invoice_kind_${kind}`) : '');

// Els canvis que poden afectar la numeració de les factures noves els confirma l'usuari:
// el servidor respon 409 amb l'avís i només desa si es repeteix la petició amb ?confirm=1.
const sendChange = async (path, method, body = null) => {
  const call = (suffix = '') => $apiManager.fetch(url(path + suffix), method, body, null, true);
  try {
    return await call();
  } catch (e) {
    const data = e?.response?._data;
    if (e?.response?.status === 409 && data?.code === 'confirmation_required') {
      if (!confirm(data.detail)) return CANCELLED;
      return await call(path.includes('?') ? '&confirm=1' : '?confirm=1');
    }
    throw e;
  }
};

const loadLogs = async () => {
  try {
    logs.value = asList(await $apiManager.fetch(url('/billing/invoice-serie-rule-log/?page_size=50'), 'GET', null, null, true));
  } catch (e) {
    logs.value = [];
  }
};

const formatDate = (value) => (value ? new Date(value).toLocaleString() : '');

// El paginador de l'API no accepta `page_size`: se segueix `next` fins a tenir totes les files,
// perquè ni les opcions ni la reordenació treballin amb només la primera pàgina.
const fetchAll = async (path) => {
  let next = url(path);
  const all = [];
  for (let guard = 0; next && guard < 200; guard += 1) {
    const response = await $apiManager.fetch(next, 'GET');
    if (Array.isArray(response)) return response;
    all.push(...(response?.results ?? []));
    next = response?.next || null;
  }
  return all;
};

const getData = async () => {
  pending.value = true;
  error.value = false;
  try {
    const [ruleList, serieList, originList, typeList] = await Promise.all([
      fetchAll('/billing/invoice-serie-rule/'),
      fetchAll('/billing/invoice-serie/'),
      fetchAll('/pricing/product-origin/'),
      fetchAll('/billing/invoice-type/'),
    ]);
    rules.value = ruleList;
    series.value = serieList;
    origins.value = originList;
    invoiceTypes.value = typeList;
    await loadLogs();
  } catch (e) {
    error.value = true;
  } finally {
    pending.value = false;
  }
};

const toId = (value) => (value === '' || value === null || value === undefined ? null : Number(value));

const patchRule = async (rule, field, event) => {
  const previous = rule[field];
  const value = field === 'business_kind' ? (event.target.value || null) : toId(event.target.value);
  const body = { [field]: value };
  // Una regla antiga per tipus de negoci passa a ser per origen en triar-ne un.
  if (field === 'origin' && value && rule.business_kind) {
    if (rule.business_kind === 'unpaid_fee' && !confirm(t('billing_block.series_rules_unpaid_fee_origin_confirm'))) {
      event.target.value = previous ?? '';
      return;
    }
    body.business_kind = null;
  }
  savingId.value = rule.id;
  try {
    const updated = await sendChange(`/billing/invoice-serie-rule/${rule.id}/`, 'PATCH',
      JSON.stringify(body));
    if (updated === CANCELLED) {
      event.target.value = previous ?? '';
      return;
    }
    Object.assign(rule, updated);
    await loadLogs();
  } catch (e) {
    event.target.value = previous ?? '';
    toast.error(t('billing_block.series_rules_error'));
  } finally {
    savingId.value = null;
  }
};

const toggleActive = async (rule) => {
  savingId.value = rule.id;
  try {
    const updated = await sendChange(`/billing/invoice-serie-rule/${rule.id}/`, 'PATCH',
      JSON.stringify({ is_active: !rule.is_active }));
    if (updated !== CANCELLED) {
      Object.assign(rule, updated);
      await loadLogs();
    }
  } catch (e) {
    toast.error(t('billing_block.series_rules_error'));
  } finally {
    savingId.value = null;
  }
};

const removeRule = async (rule) => {
  try {
    const result = await sendChange(`/billing/invoice-serie-rule/${rule.id}/`, 'DELETE');
    if (result === CANCELLED) return;
    await getData();
  } catch (e) {
    toast.error(t('billing_block.series_rules_error'));
  }
};

const move = async (index, delta) => {
  const target = index + delta;
  if (target < 0 || target >= rules.value.length) return;
  const reordered = [...rules.value];
  [reordered[index], reordered[target]] = [reordered[target], reordered[index]];
  try {
    const result = await sendChange('/billing/invoice-serie-rule/update-positions/', 'POST',
      JSON.stringify(reordered.map((rule) => rule.id)));
    if (result === CANCELLED) return;
    rules.value = reordered;
    await loadLogs();
  } catch (e) {
    toast.error(t('billing_block.series_rules_error'));
  }
};

// Desplegable de productes: en obrir-lo mostra els primers; en escriure, cerca al servidor.
const searchProducts = (term = '') => {
  clearTimeout(productSearchTimer);
  productSearchTimer = setTimeout(async () => {
    const current = ++productSearchCounter;
    productLoading.value = true;
    try {
      const query = term.trim() ? `&search=${encodeURIComponent(term.trim())}` : '';
      const response = await $apiManager.fetch(url(`/pricing/product/?page=1${query}`), 'GET', null, null, true);
      if (current !== productSearchCounter) return; // resposta d'una cerca antiga
      productResults.value = asList(response).slice(0, 30);
    } catch (e) {
      if (current === productSearchCounter) productResults.value = [];
    } finally {
      if (current === productSearchCounter) productLoading.value = false;
    }
  }, term ? 300 : 0);
};

const onProductSelected = (product) => {
  selectedProduct.value = product;
  newRule.value.product = product ? product.id : null;
};

const canCreate = computed(() => {
  const rule = newRule.value;
  return Boolean(rule.serie && (rule.origin || rule.invoice_type || rule.business_kind || rule.product));
});

const createRule = async () => {
  if (!canCreate.value) return;
  try {
    const result = await sendChange('/billing/invoice-serie-rule/', 'POST', JSON.stringify({
      ...newRule.value,
      position: rules.value.length + 1,
      is_active: true,
    }));
    if (result === CANCELLED) return;
    newRule.value = emptyRule();
    selectedProduct.value = null;
    productResults.value = [];
    await getData();
  } catch (e) {
    toast.error(t('billing_block.series_rules_error'));
  }
};

const newSerie = ref({ token: '', name: '' });
const newSerieToken = computed(() => newSerie.value.token.trim());
const newSerieError = computed(() => {
  const token = newSerieToken.value;
  if (!token) return '';
  if (token.includes('/') || /\s/.test(token)) return t('billing_block.series_new_invalid');
  if (series.value.some((serie) => serie.token === token)) return t('billing_block.series_new_duplicated');
  return '';
});
const canCreateSerie = computed(() => Boolean(newSerieToken.value && newSerie.value.name.trim() && !newSerieError.value));

const createSerie = async () => {
  if (!canCreateSerie.value) return;
  try {
    const created = await $apiManager.fetch(url('/billing/invoice-serie/'), 'POST', JSON.stringify({
      token: newSerieToken.value,
      name: newSerie.value.name.trim(),
      position: series.value.length + 1,
      is_default: false,
    }));
    newSerie.value = { token: '', name: '' };
    await getData();
    if (created?.id) newRule.value.serie = created.id;
  } catch (e) {
    toast.error(t('billing_block.series_new_error'));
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
  <div v-else class="pr-4">
    <H1Region class="mb-3">{{ $t('billing_block.series_rules') }}</H1Region>
    <p v-if="readOnly" class="mb-2 inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-xs border-amber-200 bg-amber-50 text-amber-800">
      <Icon name="fa6-solid:lock" class="h-3 w-3" />{{ $t('billing_block.series_read_only_customers') }}
    </p>
    <p class="text-sm text-slate-500 mb-1">{{ $t('billing_block.series_rules_help') }}</p>
    <p class="text-sm text-slate-500 mb-3">{{ $t('billing_block.series_rules_counter_help') }}</p>

    <details class="mb-3 rounded-md border border-sky-200 bg-sky-50 px-3 py-2 text-sm text-sky-800">
      <summary class="cursor-pointer font-medium">{{ $t('billing_block.series_rules_columns_title') }}</summary>
      <ul class="mt-2 space-y-1 list-disc pl-5">
        <li><b>{{ $t('common.origins') }}:</b> {{ $t('billing_block.series_rules_col_origin') }}</li>
        <li><b>{{ $t('billing_block.series_rules_invoice_type') }}:</b> {{ $t('billing_block.series_rules_col_invoice_type') }}</li>
        <li><b>{{ $t('billing_block.series_rules_product') }}:</b> {{ $t('billing_block.series_rules_col_product') }}</li>
        <li><b>{{ $t('billing_block.series') }}:</b> {{ $t('billing_block.series_rules_col_serie') }}</li>
      </ul>
    </details>

    <div class="grid grid-cols-[4rem,1fr,1fr,1fr,1fr,5rem] gap-2 border-b text-slate-400 p-1 text-sm">
      <span>#</span>
      <span :title="$t('billing_block.series_rules_col_origin')">{{ $t('common.origins') }}</span>
      <span :title="$t('billing_block.series_rules_col_invoice_type')">{{ $t('billing_block.series_rules_invoice_type') }}</span>
      <span :title="$t('billing_block.series_rules_col_product')">{{ $t('billing_block.series_rules_product') }}</span>
      <span :title="$t('billing_block.series_rules_col_serie')">{{ $t('billing_block.series') }}</span>
      <span></span>
    </div>

    <div v-for="(rule, index) in rules" :key="rule.id"
      :class="['grid grid-cols-[4rem,1fr,1fr,1fr,1fr,5rem] gap-2 border-b items-center p-1', rule.is_active ? 'bg-white' : 'bg-slate-100 text-slate-400']">
      <span class="flex gap-1">
        <button class="px-1 hover:bg-slate-200 rounded disabled:opacity-30" :disabled="readOnly" :title="$t('common.move_up')" @click="move(index, -1)">
          <Icon name="fa6-solid:arrow-up" />
        </button>
        <button class="px-1 hover:bg-slate-200 rounded disabled:opacity-30" :disabled="readOnly" @click="move(index, 1)">
          <Icon name="fa6-solid:arrow-down" />
        </button>
      </span>
      <select class="input !py-1" :value="rule.origin ?? ''" :disabled="readOnly || savingId === rule.id"
        :title="rule.business_kind && !rule.origin ? $t('billing_block.series_rules_kind_rule_hint') : ''"
        @change="patchRule(rule, 'origin', $event)">
        <option value="">{{ rule.business_kind && !rule.origin ? kindLabel(rule.business_kind) : '—' }}</option>
        <option v-for="origin in origins" :key="origin.id" :value="origin.id">{{ origin.name }}</option>
      </select>
      <select class="input !py-1" :value="rule.invoice_type ?? ''" :disabled="readOnly || savingId === rule.id"
        @change="patchRule(rule, 'invoice_type', $event)">
        <option value="">—</option>
        <option v-for="type in invoiceTypes" :key="type.id" :value="type.id">{{ type.name }}</option>
      </select>
      <span class="text-sm truncate" :title="rule.product_name">{{ rule.product_name || '—' }}</span>
      <select class="input !py-1" :value="rule.serie ?? ''" :disabled="readOnly || savingId === rule.id"
        @change="patchRule(rule, 'serie', $event)">
        <option v-for="serie in series" :key="serie.id" :value="serie.id">{{ serie.token }} · {{ serie.name }}</option>
      </select>
      <span class="flex gap-2 justify-end">
        <button class="hover:bg-slate-200 rounded px-1 disabled:opacity-30" :disabled="readOnly" :title="$t('common.active')" @click="toggleActive(rule)">
          <Icon :name="rule.is_active ? 'fa6-solid:toggle-on' : 'fa6-solid:toggle-off'" class="text-slate-500" />
        </button>
        <button class="hover:bg-slate-200 rounded px-1 disabled:opacity-30" :disabled="readOnly" @click="removeRule(rule)">
          <Icon name="fa6-solid:trash-can" class="text-slate-500" />
        </button>
      </span>
    </div>
    <p v-if="!rules.length" class="text-slate-500 p-2">{{ $t('common.no_results') }}</p>

    <template v-if="!readOnly">
    <H1Region class="mt-6 mb-2">{{ $t('billing_block.series_rules_new') }}</H1Region>
    <div class="grid grid-cols-[1fr,1fr,1fr,1fr] gap-2 items-start">
      <select v-model="newRule.origin" class="input !py-1">
        <option :value="null">{{ $t('common.origins') }}</option>
        <option v-for="origin in origins" :key="origin.id" :value="origin.id">{{ origin.name }}</option>
      </select>
      <select v-model="newRule.invoice_type" class="input !py-1">
        <option :value="null">{{ $t('billing_block.series_rules_invoice_type') }}</option>
        <option v-for="type in invoiceTypes" :key="type.id" :value="type.id">{{ type.name }}</option>
      </select>
      <v-select :model-value="selectedProduct" :options="productResults" label="name" :filterable="false"
        :loading="productLoading" :placeholder="$t('billing_block.series_rules_product_placeholder')"
        class="block w-full" @open="searchProducts('')" @search="(term) => searchProducts(term)"
        @update:modelValue="onProductSelected">
        <template #no-options>{{ $t('billing_block.series_rules_product_no_results') }}</template>
      </v-select>
      <select v-model="newRule.serie" class="input !py-1">
        <option :value="null">{{ $t('billing_block.series') }}</option>
        <option v-for="serie in series" :key="serie.id" :value="serie.id">{{ serie.token }} · {{ serie.name }}</option>
      </select>
    </div>
    <div class="flex items-center gap-3 mt-3">
      <button class="button-secondary" :disabled="!canCreate" @click="createRule">{{ $t('common.add') }}</button>
    </div>

    <H1Region class="mt-6 mb-2">{{ $t('billing_block.series_new') }}</H1Region>
    <p class="text-sm text-slate-500 mb-2">{{ $t('billing_block.series_new_help') }}</p>
    <div class="grid grid-cols-[12rem,1fr,auto] gap-2 items-start">
      <input v-model="newSerie.token" type="text" maxlength="20" class="input !py-1 font-mono"
        :placeholder="$t('billing_block.series_new_token')" />
      <input v-model="newSerie.name" type="text" class="input !py-1" :placeholder="$t('common.name')"
        @keyup.enter="createSerie" />
      <button class="button-secondary" :disabled="!canCreateSerie" @click="createSerie">
        {{ $t('billing_block.series_new_create') }}
      </button>
    </div>
    <p v-if="newSerieError" class="text-sm text-red-600 mt-1">{{ newSerieError }}</p>

    </template>

    <H1Region class="mt-6 mb-2">{{ $t('billing_block.series_history') }}</H1Region>
    <p class="text-sm text-slate-500 mb-2">{{ $t('billing_block.series_history_help') }}</p>
    <p v-if="!logs.length" class="text-sm text-slate-500">{{ $t('billing_block.series_history_empty') }}</p>
    <ul v-else class="text-sm divide-y">
      <li v-for="log in logs" :key="log.id" class="py-2">
        <div class="flex flex-wrap gap-x-3">
          <span class="text-slate-500">{{ formatDate(log.created_at) }}</span>
          <span class="font-medium">{{ log.user_name || '—' }}</span>
          <span>{{ log.action_label }}</span>
          <span v-if="log.affects_numbering" class="text-amber-600">{{ $t('billing_block.series_history_affects') }}</span>
        </div>
        <div>{{ log.description }}</div>
        <div v-for="change in (log.changes || [])" :key="change.field" class="text-slate-500">
          {{ change.label }}: {{ change.old }} → {{ change.new }}
        </div>
      </li>
    </ul>
  </div>
</template>
