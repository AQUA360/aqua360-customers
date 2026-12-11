<script setup>
import { useI18n } from 'vue-i18n';
import CommunicationMiniDetail from '~/components/molecules/CommunicationMiniDetail.vue';
import MessagesVisualization from '~/components/molecules/MessagesVisualization.vue';

const { t } = useI18n();

const props = defineProps({
  processId: { type: Number, required: true },
  // Dades del procés (type_summary i messages)
  data: { type: Object, required: true },
  // Es poden fer accions d'enviament (permís i procés no ocupat)
  canAct: { type: Boolean, default: false },
  // Es poden editar els missatges
  canModify: { type: Boolean, default: false },
  // El procés s'està generant: les comunicacions encara no es poden obrir
  isProcessing: { type: Boolean, default: false },
  reload: { type: Boolean, default: false },
});

const emit = defineEmits(['show-detail', 'open-download', 'send', 'send-returned', 'download-einvoices']);

const types = computed(() => props.data?.type_summary || []);

const selectedId = ref(null);
watch(types, (list) => {
  if (!list.some((type) => type.id === selectedId.value)) selectedId.value = list[0]?.id ?? null;
}, { immediate: true });

const selected = computed(() => types.value.find((type) => type.id === selectedId.value) || null);

const typeName = (type) => {
  if (type.token === 'letter') return t('customer_service_block.letters');
  if (type.token === 'email') return t('common.email_long');
  if (type.token === 'electronic_inv') return t('billing_block.einvoices');
  return type.name;
};

const typeIcon = (type) => ({
  letter: 'fa6-solid:envelope',
  email: 'fa6-solid:at',
  electronic_inv: 'fa6-solid:file-invoice',
  sms: 'fa6-solid:comment-sms',
}[type.token] || 'fa6-solid:paper-plane');

// Barra d'estat del tipus: enviades, pendents i rebutjades
const segments = (type) => [
  { key: 'sent', n: type.sent, cls: 'bg-green-500' },
  { key: 'pending', n: type.pending, cls: 'bg-amber-500' },
  { key: 'rejected', n: type.rejected, cls: 'bg-red-500' },
].filter((segment) => segment.n > 0)
  .map((segment) => ({ ...segment, width: `${(segment.n / type.total) * 100}%` }));

const legend = (type) => [
  { key: 'sent', n: type.sent, label: t('customer_service_block.type_sent') },
  { key: 'pending', n: type.pending, label: t('customer_service_block.type_pending') },
  { key: 'rejected', n: type.rejected, label: t('customer_service_block.type_rejected') },
].filter((item) => item.n > 0);

// Accions pròpies de cada tipus
const actions = computed(() => {
  const type = selected.value;
  if (!type || !props.canAct) return [];
  if (type.token === 'letter') {
    return [{ key: 'download', label: t('customer_service_block.type_download_letters'), primary: true, event: 'open-download' }];
  }
  // Correu i SMS comparteixen l'enviament de pendents i el reintent de rebutjats
  if (type.token === 'email' || type.token === 'sms') {
    return [
      { key: 'send', label: t('customer_service_block.type_send_pending'), primary: true, event: 'send', disabled: type.pending === 0 },
      { key: 'resend', label: t('customer_service_block.type_resend_rejected'), primary: false, event: 'send-returned', disabled: type.rejected === 0 },
    ];
  }
  if (type.token === 'electronic_inv') {
    return [{ key: 'xml', label: t('customer_service_block.type_download_xml'), primary: true, event: 'download-einvoices' }];
  }
  return [];
});

// Missatge del procés que correspon al tipus seleccionat
const messages = computed(() => (props.data?.messages || []).filter((item) => item.type?.token === selected.value?.token));
const showMessage = ref(false);
watch(selectedId, () => { showMessage.value = false; });
</script>

<template>
  <div v-if="types.length === 0" class="text-slate-500 p-2">
    {{ t('customer_service_block.no_comms') }}
  </div>

  <div v-else class="mt-3">
    <!-- Un mosaic per tipus de comunicació -->
    <div class="grid grid-cols-[repeat(auto-fit,minmax(150px,1fr))] gap-2" role="tablist">
      <button v-for="type in types" :key="type.id" type="button" role="tab" :aria-selected="type.id === selectedId"
        @click="selectedId = type.id"
        class="flex flex-col justify-start text-left rounded border px-3 py-2 transition-colors duration-150"
        :class="type.id === selectedId ? 'border-sky-500 bg-sky-50' : 'border-gray-200 bg-white hover:bg-gray-50'">
        <div class="flex items-center justify-between gap-2">
          <span class="flex items-center gap-2 text-sm font-semibold text-slate-700 min-w-0">
            <Icon :name="typeIcon(type)" class="text-slate-500 shrink-0" />
            <span class="truncate">{{ typeName(type) }}</span>
          </span>
          <span class="text-xl font-bold text-gray-900">{{ type.total }}</span>
        </div>
        <div class="flex h-1.5 rounded overflow-hidden bg-gray-200 mt-2 mb-1.5" aria-hidden="true">
          <span v-for="segment in segments(type)" :key="segment.key" :class="segment.cls"
            :style="{ width: segment.width }"></span>
        </div>
        <div class="text-xs text-gray-600 leading-snug">
          <div v-for="item in legend(type)" :key="item.key">{{ item.n }} {{ item.label }}</div>
        </div>
      </button>
    </div>

    <template v-if="selected">
      <!-- Accions del tipus -->
      <div class="flex flex-wrap items-center justify-between gap-2 mt-4">
        <h2 class="text-base font-bold text-gray-900">{{ typeName(selected) }}</h2>
        <div class="flex flex-wrap gap-2">
          <button v-for="action in actions" :key="action.key" type="button" :disabled="action.disabled"
            @click="emit(action.event)"
            class="rounded px-3 py-1 text-sm font-semibold border border-sky-500 disabled:opacity-50 disabled:cursor-not-allowed transition-colors duration-150"
            :class="action.primary
              ? 'bg-sky-500 text-white enabled:hover:bg-sky-600'
              : 'bg-white text-sky-600 enabled:hover:bg-sky-500 enabled:hover:text-white'">
            {{ action.label }}
          </button>
        </div>
      </div>

      <!-- Missatge d'aquest tipus (plegable) -->
      <div v-if="messages.length" class="mt-2 border-l-2 border-sky-500 bg-sky-50 rounded px-3 py-2">
        <button type="button" class="w-full flex items-center justify-between text-sm font-medium text-sky-800"
          :aria-expanded="showMessage" @click="showMessage = !showMessage">
          <span class="truncate">{{ t('customer_service_block.type_message') }}: {{ messages[0].subject }}<template v-if="messages.length > 1"> (+{{ messages.length - 1 }})</template></span>
          <Icon :name="showMessage ? 'fa6-solid:chevron-up' : 'fa6-solid:chevron-down'" class="text-xs shrink-0 ml-2" />
        </button>
        <MessagesVisualization v-if="showMessage" :messages="messages" :modify="canModify"
          @show-detail="(component, id) => emit('show-detail', component, id)" />
      </div>

      <!-- Llista de comunicacions del tipus -->
      <div class="mt-2">
        <CommunicationMiniDetail :key="selected.id" :id="processId" :type-id="selected.id" :reload="reload"
          max_height="max(320px, calc(100vh - 560px))" :isSubRegion="isProcessing" @show-detail="(component, id) => emit('show-detail', component, id)" />
      </div>
    </template>
  </div>
</template>
