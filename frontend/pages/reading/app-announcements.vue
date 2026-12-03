<script setup>
// Avisos a la LecturApp: els administradors en creen i l'app els mostra un sol
// cop a cada dispositiu (p. ex. «cal actualitzar l'app» o una incidència en un carrer).
import { ref, computed, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';
import H1 from '~/components/atoms/H1.vue';
import Pagination from '~/components/molecules/Pagination.vue';

const { t } = useI18n();
const toast = useToast();
const { $AppAnnouncementApiService } = useNuxtApp();

const permissions = ref(null);
const canAdd = computed(() => !!permissions.value?.can_add);
const canChange = computed(() => !!permissions.value?.can_change);
const canDelete = computed(() => !!permissions.value?.can_delete);

const items = ref([]);
const pending = ref(true);
const error = ref(null);
const pagination = ref({ page: 1, perPage: 50, total: 0, totalPages: 0, previous: null, next: null, isFiltered: false });

const KINDS = ['update', 'info', 'warning'];
const KIND_COLORS = { update: 'blue', info: 'gray', warning: 'orange' };

// Només s'aplica la resposta de la darrera càrrega (una d'anterior pot portar
// dades d'abans d'un canvi d'estat ja confirmat)
let loadId = 0;
let loadingPage = null; // pàgina de la càrrega en curs (null si no n'hi ha cap)
const getData = async (page = 1) => {
  const id = ++loadId;
  loadingPage = page;
  pending.value = true;
  error.value = null;
  try {
    const data = await $AppAnnouncementApiService.getAll(page);
    if (id !== loadId) return;
    items.value = data.results || [];
    Object.assign(pagination.value, {
      page,
      total: data.count || 0,
      totalPages: Math.ceil((data.count || 0) / pagination.value.perPage),
      previous: data.previous,
      next: data.next,
    });
  } catch (err) {
    if (id === loadId) error.value = err;
  } finally {
    if (id === loadId) {
      pending.value = false;
      loadingPage = null;
    }
  }
};

// Formulari (crear o editar)
const editing = ref(null); // null: tancat; {}: nou; {id,...}: edició
const saving = ref(false);
const form = ref({});

// datetime-local treballa en hora local sense zona
const toLocalInput = (iso) => {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
};
const fromLocalInput = (value) => (value ? new Date(value).toISOString() : null);

const openForm = (item = null) => {
  // No s'edita un avís mentre se'n canvia l'estat
  if (item?.id && toggling.value.has(item.id)) return;
  editing.value = item || {};
  form.value = {
    title: item?.title || '',
    message: item?.message || '',
    kind: item?.kind || 'update',
    link_url: item?.link_url || '',
    below_version: item?.below_version || '',
    starts_at: toLocalInput(item?.starts_at || new Date().toISOString()),
    expires_at: toLocalInput(item?.expires_at),
    is_active: item ? item.is_active : true,
  };
};
const closeForm = () => { editing.value = null; };

const save = async () => {
  if (!form.value.title.trim()) {
    toast.error(t('lecturapp_announcements.title_required'));
    return;
  }
  saving.value = true;
  try {
    const payload = {
      ...form.value,
      title: form.value.title.trim(),
      link_url: form.value.link_url.trim(),
      below_version: form.value.below_version.trim(),
      starts_at: fromLocalInput(form.value.starts_at) || new Date().toISOString(),
      expires_at: fromLocalInput(form.value.expires_at),
    };
    if (editing.value?.id) await $AppAnnouncementApiService.update(editing.value.id, payload);
    else await $AppAnnouncementApiService.create(payload);
    toast.success(t('common.saved_successfully'));
    closeForm();
    getData(pagination.value.page);
  } catch (err) {
    // $apiManager ja mostra l'error del servidor
    console.error(err);
  } finally {
    saving.value = false;
  }
};

// Avisos amb un canvi d'estat en curs (no se n'envia un altre fins que acabi)
const toggling = ref(new Set());
// Si l'avís s'està editant al formulari (no es canvia l'estat per sota)
const isEditing = (item) => editing.value?.id === item.id;
const toggleActive = async (item) => {
  if (toggling.value.has(item.id) || isEditing(item)) return;
  const requested = !item.is_active;
  toggling.value.add(item.id);
  try {
    await $AppAnnouncementApiService.update(item.id, { is_active: requested });
    // La llista es pot haver recarregat mentrestant: s'actualitza l'element vigent
    const current = items.value.find((candidate) => candidate.id === item.id);
    if (current) current.is_active = requested;
    // Una càrrega en curs pot haver començat abans del canvi: es torna a demanar
    if (loadingPage !== null) getData(loadingPage);
  } catch (err) {
    console.error(err);
  } finally {
    toggling.value.delete(item.id);
  }
};

const removeItem = async (item) => {
  if (!confirm(t('lecturapp_announcements.confirm_delete'))) return;
  try {
    await $AppAnnouncementApiService.remove(item.id);
    getData(pagination.value.page);
  } catch (err) {
    console.error(err);
  }
};

const formatDateTime = (iso) => (iso ? new Date(iso).toLocaleString() : '—');
// Estat que veu l'administrador: programat, en curs, caducat o inactiu
const state = (item) => {
  if (!item.is_active) return 'inactive';
  const now = Date.now();
  if (item.starts_at && new Date(item.starts_at).getTime() > now) return 'scheduled';
  if (item.expires_at && new Date(item.expires_at).getTime() <= now) return 'expired';
  return 'live';
};
const STATE_COLORS = { live: 'green', scheduled: 'blue', expired: 'gray', inactive: 'red' };

onMounted(async () => {
  try {
    permissions.value = await $AppAnnouncementApiService.getPermissions();
  } catch {
    permissions.value = null;
  }
  if (!permissions.value?.can_view) {
    toast.error(t('common.no_permissions'));
    return navigateTo('/');
  }
  getData();
});
</script>

<template>
  <div v-if="permissions?.can_view" id="wrapper" class="text-base max-w-5xl">
    <div class="flex justify-between items-center mb-2">
      <H1 class="mb-2">{{ $t('lecturapp_announcements.title') }}</H1>
      <button v-if="canAdd && !editing" type="button" class="button-primary" @click="openForm()">
        {{ $t('lecturapp_announcements.new') }}
      </button>
    </div>
    <p class="text-slate-600 mb-4">{{ $t('lecturapp_announcements.intro') }}</p>

    <!-- Formulari -->
    <section v-if="editing" class="mb-6 p-4 rounded-lg border border-slate-200 bg-slate-50">
      <h2 class="font-semibold text-slate-700 mb-3">
        {{ editing.id ? $t('lecturapp_announcements.edit') : $t('lecturapp_announcements.new') }}
      </h2>
      <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
        <label class="block md:col-span-2">
          <span class="block text-sm font-medium text-gray-700">{{ $t('lecturapp_announcements.field_title') }} *</span>
          <input v-model="form.title" type="text" maxlength="150" class="input w-full" :disabled="saving" />
        </label>
        <label class="block md:col-span-2">
          <span class="block text-sm font-medium text-gray-700">{{ $t('lecturapp_announcements.field_message') }}</span>
          <textarea v-model="form.message" rows="4" class="input w-full" :disabled="saving" />
        </label>
        <label class="block">
          <span class="block text-sm font-medium text-gray-700">{{ $t('common.type') }}</span>
          <select v-model="form.kind" class="input w-full" :disabled="saving">
            <option v-for="kind in KINDS" :key="kind" :value="kind">{{ $t('lecturapp_announcements.kind_' + kind) }}</option>
          </select>
        </label>
        <label class="block">
          <span class="block text-sm font-medium text-gray-700">{{ $t('lecturapp_announcements.field_below_version') }}</span>
          <input v-model="form.below_version" type="text" placeholder="2.0.0" class="input w-full" :disabled="saving" />
          <span class="block text-xs text-slate-500 mt-0.5">{{ $t('lecturapp_announcements.below_version_help') }}</span>
        </label>
        <label class="block md:col-span-2">
          <span class="block text-sm font-medium text-gray-700">{{ $t('lecturapp_announcements.field_link') }}</span>
          <input v-model="form.link_url" type="url" placeholder="https://" class="input w-full" :disabled="saving" />
          <span class="block text-xs text-slate-500 mt-0.5">{{ $t('lecturapp_announcements.link_help') }}</span>
        </label>
        <label class="block">
          <span class="block text-sm font-medium text-gray-700">{{ $t('lecturapp_announcements.field_starts_at') }}</span>
          <input v-model="form.starts_at" type="datetime-local" class="input w-full" :disabled="saving" />
        </label>
        <label class="block">
          <span class="block text-sm font-medium text-gray-700">{{ $t('lecturapp_announcements.field_expires_at') }}</span>
          <input v-model="form.expires_at" type="datetime-local" class="input w-full" :disabled="saving" />
        </label>
        <label class="inline-flex items-center gap-2">
          <input v-model="form.is_active" type="checkbox" :disabled="saving" />
          <span class="text-sm text-gray-700">{{ $t('common.active') }}</span>
        </label>
      </div>
      <div class="flex justify-end gap-2 mt-4">
        <button type="button" class="button button-secondary" :disabled="saving" @click="closeForm">{{ $t('common.cancel') }}</button>
        <button type="button" class="button-primary flex items-center gap-2" :disabled="saving" @click="save">
          <Icon v-if="saving" name="fa6-solid:spinner" class="animate-spin" aria-hidden="true" />{{ $t('common.save') }}
        </button>
      </div>
    </section>

    <!-- Llista -->
    <div v-if="pending" class="py-6 text-sm text-slate-500" role="status">{{ $t('common.loading') }}…</div>
    <p v-else-if="error" class="text-sm text-red-600" role="alert">
      {{ $t('common.error') }}: {{ error.message }}
      <button type="button" class="ml-2 underline text-sky-500 hover:no-underline" @click="getData()">{{ $t('common.load_again') }}</button>
    </p>
    <p v-else-if="!items.length" class="py-6 text-sm text-slate-500">{{ $t('lecturapp_announcements.empty') }}</p>
    <div v-else class="divide-y divide-slate-200 border-y border-slate-200">
      <div v-for="item in items" :key="item.id" class="py-3 grid grid-cols-[1fr,auto] gap-3">
        <div class="min-w-0">
          <div class="flex flex-wrap items-center gap-2">
            <span class="font-semibold text-slate-800">{{ item.title }}</span>
            <AtomsColorBadge :value="$t('lecturapp_announcements.kind_' + item.kind)" :color="KIND_COLORS[item.kind]" />
            <AtomsColorBadge :value="$t('lecturapp_announcements.state_' + state(item))" :color="STATE_COLORS[state(item)]" />
          </div>
          <p v-if="item.message" class="text-sm text-slate-600 mt-1 whitespace-pre-line">{{ item.message }}</p>
          <p class="text-xs text-slate-500 mt-1">
            {{ formatDateTime(item.starts_at) }} → {{ item.expires_at ? formatDateTime(item.expires_at) : $t('lecturapp_announcements.no_expiry') }}
            <template v-if="item.below_version"> · {{ $t('lecturapp_announcements.only_below', { version: item.below_version }) }}</template>
            <template v-if="item.link_url"> · <a :href="item.link_url" target="_blank" rel="noopener" class="text-sky-500 hover:underline">{{ $t('lecturapp_announcements.field_link') }}</a></template>
            <template v-if="item.created_by_name"> · {{ item.created_by_name }}</template>
          </p>
        </div>
        <div class="flex items-start gap-1">
          <button v-if="canChange" type="button" class="px-2 py-1 text-slate-500 hover:text-slate-700 hover:bg-slate-100 rounded"
            :title="item.is_active ? $t('lecturapp_announcements.deactivate') : $t('lecturapp_announcements.activate')"
            :aria-label="item.is_active ? $t('lecturapp_announcements.deactivate') : $t('lecturapp_announcements.activate')"
            :disabled="toggling.has(item.id) || isEditing(item)" @click="toggleActive(item)">
            <Icon :name="item.is_active ? 'fa6-solid:eye-slash' : 'fa6-solid:eye'" />
          </button>
          <button v-if="canChange" type="button" class="px-2 py-1 text-slate-500 hover:text-slate-700 hover:bg-slate-100 rounded"
            :title="$t('common.modify')" :aria-label="$t('common.modify')" :disabled="saving || toggling.has(item.id)" @click="openForm(item)">
            <Icon name="fa6-solid:pencil" />
          </button>
          <button v-if="canDelete" type="button" class="px-2 py-1 text-slate-500 hover:text-red-600 hover:bg-slate-100 rounded"
            :title="$t('common.delete')" :aria-label="$t('common.delete')" @click="removeItem(item)">
            <Icon name="fa6-solid:trash" />
          </button>
        </div>
      </div>
    </div>
    <div v-if="items.length" class="mt-4">
      <Pagination :pagination="pagination" @update:page="getData" />
    </div>
  </div>
</template>
