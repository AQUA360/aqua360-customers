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

// Control d'accés per dispositiu i adreça IP: dispositius de les persones, adreces dels usuaris
// d'integració i rangs dels usuaris restringits. Només per als superusuaris. Els rangs (network)
// només es mostren: es gestionen amb l'ordre `login_access` al servidor.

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
const statusFilter = ref(typeof route.query.status === 'string' ? route.query.status : '');
const kindFilter = ref('');
const userFilter = ref(null);
// Files amb una decisió en curs (n'hi pot haver més d'una alhora)
const busyIds = ref(new Set());
// Estat del control (servidor): null fins que es carrega
const mode = ref(null);

const pagination = ref({
  page: 1,
  perPage: 50,
  total: 0,
  totalPages: 0,
  previous: null,
  next: null,
  isFiltered: false,
});

const statusOptions = computed(() => [
  { value: '', label: t('login_access.all_statuses') },
  { value: 'pending', label: t('login_access.status.pending') },
  { value: 'trusted', label: t('login_access.status.trusted') },
  { value: 'blocked', label: t('login_access.status.blocked') },
]);
const kindOptions = computed(() => [
  { value: '', label: t('login_access.all_kinds') },
  { value: 'device', label: t('login_access.kind.device') },
  { value: 'address', label: t('login_access.kind.address') },
  { value: 'network', label: t('login_access.kind.network') },
]);

// Només la darrera petició actualitza la llista: una resposta endarrerida es descarta
let lastRequestId = 0;

const getData = async (page = 1) => {
  if (!isSuperuser.value) return;
  const requestId = ++lastRequestId;
  pending.value = true;
  error.value = null;
  try {
    const data = await $LoginAccessApiService.getAll(searchInput.value, page, {
      status: statusFilter.value,
      kind: kindFilter.value,
      user: userFilter.value?.value,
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
        searchInput.value.trim() || statusFilter.value || kindFilter.value || userFilter.value
      ),
    });
  } catch (err) {
    if (requestId === lastRequestId) error.value = err;
  } finally {
    if (requestId === lastRequestId) pending.value = false;
  }
};

const debouncedGetData = debounce(() => getData(1), 300);

watch([statusFilter, kindFilter, userFilter], () => getData(1));

const handlePageChange = (newPage) => getData(newPage);

const decide = async (item, action) => {
  if (action === 'block' && !window.confirm(t('login_access.confirm_block', { username: item.username }))) {
    return;
  }
  busyIds.value = new Set(busyIds.value).add(item.id);
  try {
    if (action === 'approve') {
      await $LoginAccessApiService.approve(item.id);
      toast.success(t('login_access.approved'));
    } else {
      await $LoginAccessApiService.block(item.id);
      toast.success(t('login_access.blocked'));
    }
    await getData(pagination.value.page);
  } catch (err) {
    // L'api-manager ja mostra l'error
  } finally {
    const next = new Set(busyIds.value);
    next.delete(item.id);
    busyIds.value = next;
  }
};

const formatDate = (value) => {
  if (!value) return '-';
  return new Date(value).toLocaleString(locale.value, { dateStyle: 'short', timeStyle: 'short' });
};

const statusClass = (status) => ({
  'bg-amber-100 text-amber-800': status === 'pending',
  'bg-green-100 text-green-800': status === 'trusted',
  'bg-red-100 text-red-800': status === 'blocked',
});

// Columnes compactes: les menys importants s'amaguen en pantalles estretes (sense scroll horitzontal)
const tableColumns = computed(() => [
  { key: 'user', label: t('user'), width: 220, min: 140, grow: 1, priority: 1, removable: false },
  { key: 'access', label: t('login_access.access'), width: 240, min: 150, grow: 1, priority: 1, removable: false },
  { key: 'status', label: t('common.status'), width: 120, min: 100, grow: 0, priority: 1, removable: false },
  { key: 'seen', label: t('login_access.last_seen'), width: 170, min: 130, grow: 0, priority: 2 },
  { key: 'actions', label: '', width: 220, min: 190, grow: 0, priority: 1, removable: false },
]);

onMounted(async () => {
  while (loading.value) {
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  if (!isSuperuser.value) {
    toast.error(t('common.no_permissions'));
    return navigateTo('/');
  }
  try {
    mode.value = await $LoginAccessApiService.getMode();
  } catch (err) {
    mode.value = null;
  }
  await getData();
});
</script>

<template>
  <div id="wrapper" class="text-base">
    <div class="flex justify-between items-center mb-2">
      <H1 class="mb-2">{{ t('login_access.title') }}</H1>
    </div>
    <LoginAccessTabs active="access" />
    <p class="mb-3 text-sm text-slate-600">{{ t('login_access.intro') }}</p>
    <div v-if="mode && !mode.control_enabled" role="status"
      class="mb-3 px-3 py-2 rounded-md text-sm bg-slate-100 text-slate-700 ring-1 ring-slate-200">
      <Icon name="fa6-solid:circle-info" class="mr-1" />{{ t('login_access.control_disabled') }}
    </div>
    <div v-else-if="mode && !mode.approval_enabled" role="status"
      class="mb-3 px-3 py-2 rounded-md text-sm bg-sky-50 text-sky-800 ring-1 ring-sky-200">
      <Icon name="fa6-solid:circle-info" class="mr-1" />{{ t('login_access.learning_mode') }}
    </div>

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
      <select v-model="statusFilter" :aria-label="t('common.status')" class="p-1 rounded-md border-gray-300 text-sm">
        <option v-for="option in statusOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
      </select>
      <select v-model="kindFilter" :aria-label="t('login_access.access')" class="p-1 rounded-md border-gray-300 text-sm">
        <option v-for="option in kindOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
      </select>
    </form>

    <DataTable
      v-if="isSuperuser"
      table-key="login-access"
      :columns="tableColumns"
      :items="items"
      :pending="pending"
      :error="error"
      :is-empty="items.length === 0"
      @retry="getData(pagination.page)">
      <template #cell-user="{ item }">
        <div class="min-w-0">
          <div class="truncate font-medium" :title="item.username">{{ item.username }}</div>
          <div class="text-xs text-slate-500">{{ t(`login_access.kind.${item.kind}`) }}</div>
        </div>
      </template>
      <template #cell-access="{ item }">
        <div class="min-w-0">
          <div class="truncate font-mono text-sm" :title="item.ip">{{ item.ip }}</div>
          <div v-if="item.device" class="truncate text-xs text-slate-500" :title="item.user_agent">
            {{ t('login_access.device') }} {{ item.device }}<span v-if="item.user_agent"> · {{ item.user_agent }}</span>
          </div>
        </div>
      </template>
      <template #cell-status="{ item }">
        <span class="px-2 py-0.5 rounded text-xs font-semibold" :class="statusClass(item.status)">
          {{ t(`login_access.status.${item.status}`) }}
        </span>
      </template>
      <template #cell-seen="{ item }">
        <div class="text-sm">
          <div>{{ formatDate(item.last_seen) }}</div>
          <div v-if="item.decided_by_username" class="truncate text-xs text-slate-500">
            {{ t('login_access.decided_by', { username: item.decided_by_username }) }}
          </div>
        </div>
      </template>
      <template #cell-actions="{ item }">
        <div class="flex gap-2 justify-end items-center">
          <NuxtLink :to="{ path: '/settings/login-access/history/', query: { login_access: item.id } }"
            class="p-1 text-slate-500 hover:text-sky-700" :title="t('login_access.view_history')"
            :aria-label="t('login_access.view_history')">
            <Icon name="fa6-solid:clock-rotate-left" />
          </NuxtLink>
          <span v-if="item.kind === 'network'" class="text-xs text-slate-500">{{ t('login_access.network_read_only') }}</span>
          <span v-else-if="item.range_controlled" class="text-xs text-slate-500" :title="t('login_access.range_controlled_hint')">
            {{ t('login_access.range_controlled') }}
          </span>
          <template v-else>
            <button v-if="item.status !== 'trusted'" type="button" class="button-primary text-sm"
              :disabled="busyIds.has(item.id)" @click="decide(item, 'approve')">
              {{ t('login_access.approve') }}
            </button>
            <button v-if="item.status !== 'blocked'" type="button"
              class="px-2 py-1 text-sm rounded-md text-red-700 ring-1 ring-red-300 hover:bg-red-50 disabled:opacity-60"
              :disabled="busyIds.has(item.id)" @click="decide(item, 'block')">
              {{ t('login_access.block') }}
            </button>
          </template>
        </div>
      </template>
    </DataTable>

    <div id="list__footer">
      <Pagination v-if="items.length > 0" :pagination="pagination" @update:page="handlePageChange" />
    </div>
  </div>
</template>
