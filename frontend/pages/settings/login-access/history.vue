<script setup>
import { ref, computed, onMounted, watch } from 'vue';
import { useRoute } from 'vue-router';
import debounce from 'lodash.debounce';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';
import H1 from '~/components/atoms/H1.vue';
import Pagination from '~/components/molecules/Pagination.vue';
import LoginAccessTabs from '~/components/molecules/LoginAccessTabs.vue';
import LoginAccessUserSelect from '~/components/molecules/LoginAccessUserSelect.vue';
import DataTable from '~/components/organisms/DataTable.vue';
import { usePermissions } from '~/middleware/permission';
import { getUserRole } from '~/utils/roles';

// Historial de logins, intents, logouts i finals de sessió. Només lectura i només per als superusuaris.
// `?login_access=<id>` filtra pels esdeveniments d'una parella del llistat d'accessos.

const { t, locale } = useI18n();
const toast = useToast();
const route = useRoute();
const { permissions, loading } = usePermissions();
const { $LoginAccessApiService } = useNuxtApp();

const isSuperuser = computed(() => getUserRole(permissions.value?.user) === 'superuser');

const pending = ref(true);
const error = ref(null);
const items = ref([]);
const searchInput = ref('');
const eventFilter = ref('');
const outcomeFilter = ref('');
const userFilter = ref(null);
const dateFrom = ref('');
const dateTo = ref('');
const loginAccessFilter = ref(typeof route.query.login_access === 'string' ? route.query.login_access : '');

const pagination = ref({
  page: 1,
  perPage: 50,
  total: 0,
  totalPages: 0,
  previous: null,
  next: null,
  isFiltered: false,
});

const EVENTS = ['login', 'request', 'logout', 'session_end'];
const OUTCOMES = [
  'success', 'bad_credentials', 'locked_out', 'throttled', 'wrong_group',
  'pending', 'blocked', 'network_denied', 'expired', 'revoked',
];

const eventOptions = computed(() => [
  { value: '', label: t('login_access.all_events') },
  ...EVENTS.map(value => ({ value, label: t(`login_access.event.${value}`) })),
]);
const outcomeOptions = computed(() => [
  { value: '', label: t('login_access.all_outcomes') },
  ...OUTCOMES.map(value => ({ value, label: t(`login_access.outcome.${value}`) })),
]);

// Només la darrera petició actualitza la llista: una resposta endarrerida es descarta
let lastRequestId = 0;

const getData = async (page = 1) => {
  if (!isSuperuser.value) return;
  const requestId = ++lastRequestId;
  pending.value = true;
  error.value = null;
  try {
    const data = await $LoginAccessApiService.getEvents(searchInput.value, page, {
      event: eventFilter.value,
      outcome: outcomeFilter.value,
      user: userFilter.value?.value,
      date_from: dateFrom.value,
      date_to: dateTo.value,
      login_access: loginAccessFilter.value,
    });
    if (requestId !== lastRequestId) return;
    items.value = data.results || [];
    Object.assign(pagination.value, {
      page,
      total: data.count,
      totalPages: Math.ceil(data.count / pagination.value.perPage),
      previous: data.previous,
      next: data.next,
      isFiltered: Boolean(
        searchInput.value.trim() || eventFilter.value || outcomeFilter.value
        || dateFrom.value || dateTo.value || loginAccessFilter.value || userFilter.value
      ),
    });
  } catch (err) {
    if (requestId === lastRequestId) error.value = err;
  } finally {
    if (requestId === lastRequestId) pending.value = false;
  }
};

const debouncedGetData = debounce(() => getData(1), 300);

watch([eventFilter, outcomeFilter, dateFrom, dateTo, loginAccessFilter, userFilter], () => getData(1));

const clearLoginAccessFilter = () => {
  loginAccessFilter.value = '';
  navigateTo({ query: {} }, { replace: true });
};

const handlePageChange = (newPage) => getData(newPage);

const formatDate = (value) => {
  if (!value) return '-';
  return new Date(value).toLocaleString(locale.value, { dateStyle: 'short', timeStyle: 'medium' });
};

const OK_OUTCOMES = ['success'];
const WARN_OUTCOMES = ['pending', 'expired', 'throttled'];
const outcomeClass = (outcome) => ({
  'bg-green-100 text-green-800': OK_OUTCOMES.includes(outcome),
  'bg-amber-100 text-amber-800': WARN_OUTCOMES.includes(outcome),
  'bg-red-100 text-red-800': !OK_OUTCOMES.includes(outcome) && !WARN_OUTCOMES.includes(outcome),
});

// Columnes compactes: les menys importants s'amaguen en pantalles estretes (sense scroll horitzontal)
const tableColumns = computed(() => [
  { key: 'date', label: t('login_access.date'), width: 170, min: 130, grow: 0, priority: 1, removable: false },
  { key: 'user', label: t('user'), width: 200, min: 130, grow: 1, priority: 1, removable: false },
  { key: 'event', label: t('login_access.event_label'), width: 220, min: 150, grow: 0, priority: 1, removable: false },
  { key: 'access', label: t('login_access.access'), width: 260, min: 150, grow: 1, priority: 2 },
]);

onMounted(async () => {
  while (loading.value) {
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  if (!isSuperuser.value) {
    toast.error(t('common.no_permissions'));
    return navigateTo('/');
  }
  await getData();
});
</script>

<template>
  <div id="wrapper" class="text-base">
    <div class="flex justify-between items-center mb-2">
      <H1 class="mb-2">{{ t('login_access.title') }}</H1>
    </div>
    <LoginAccessTabs active="history" />
    <p class="mb-3 text-sm text-slate-600">{{ t('login_access.history_intro') }}</p>

    <form id="form_filter" role="search"
      class="mb-3 text-base border-b border-gray-400 flex flex-wrap gap-4 justify-start items-center"
      @submit.prevent="getData(1)">
      <span class="input-group flex flex-start items-center gap-2 w-80">
        <Icon name="fa6-solid:magnifying-glass" class="text-slate-500" />
        <input v-model="searchInput" @input="debouncedGetData" id="searchInput" type="text" name="search"
          :placeholder="t('dashboard.search')" class="w-full p-1 rounded-md focus:outline-none focus-visible:border-0"
          autocomplete="off" />
      </span>
      <LoginAccessUserSelect v-model="userFilter" />
      <select v-model="eventFilter" :aria-label="t('login_access.event_label')" class="p-1 rounded-md border-gray-300 text-sm">
        <option v-for="option in eventOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
      </select>
      <select v-model="outcomeFilter" :aria-label="t('login_access.outcome_label')" class="p-1 rounded-md border-gray-300 text-sm">
        <option v-for="option in outcomeOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
      </select>
      <label class="flex items-center gap-2 text-sm">
        {{ t('login_access.date_from') }}
        <input v-model="dateFrom" type="date" class="p-1 rounded-md border-gray-300 text-sm" />
      </label>
      <label class="flex items-center gap-2 text-sm">
        {{ t('login_access.date_to') }}
        <input v-model="dateTo" type="date" class="p-1 rounded-md border-gray-300 text-sm" />
      </label>
      <button v-if="loginAccessFilter" type="button"
        class="px-2 py-1 text-sm rounded-md bg-sky-50 text-sky-800 ring-1 ring-sky-200 hover:bg-sky-100"
        @click="clearLoginAccessFilter">
        {{ t('login_access.filtered_by_access') }}
        <Icon name="fa6-solid:xmark" class="ml-1" />
      </button>
    </form>

    <DataTable
      v-if="isSuperuser"
      table-key="login-event"
      :columns="tableColumns"
      :items="items"
      :pending="pending"
      :error="error"
      :is-empty="items.length === 0"
      @retry="getData(pagination.page)">
      <template #cell-date="{ item }">
        <span class="text-sm">{{ formatDate(item.created_at) }}</span>
      </template>
      <template #cell-user="{ item }">
        <div class="min-w-0">
          <div class="truncate font-medium" :title="item.username">{{ item.username || '-' }}</div>
          <div class="text-xs text-slate-500">{{ t(`login_access.channel.${item.channel}`) }}</div>
        </div>
      </template>
      <template #cell-event="{ item }">
        <div class="min-w-0">
          <div class="text-sm">{{ t(`login_access.event.${item.event}`) }}</div>
          <span class="px-2 py-0.5 rounded text-xs font-semibold" :class="outcomeClass(item.outcome)">
            {{ t(`login_access.outcome.${item.outcome}`) }}
          </span>
        </div>
      </template>
      <template #cell-access="{ item }">
        <div class="min-w-0">
          <div class="truncate font-mono text-sm" :title="item.ip">{{ item.ip || '-' }}</div>
          <div v-if="item.device || item.user_agent" class="truncate text-xs text-slate-500" :title="item.user_agent">
            <span v-if="item.device">{{ t('login_access.device') }} {{ item.device }}</span>
            <span v-if="item.device && item.user_agent"> · </span>
            <span v-if="item.user_agent">{{ item.user_agent }}</span>
          </div>
        </div>
      </template>
    </DataTable>

    <div id="list__footer">
      <Pagination v-if="items.length > 0" :pagination="pagination" @update:page="handlePageChange" />
    </div>
  </div>
</template>
