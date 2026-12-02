<script setup>
// Comptes bancaris i pagadors amb què s'han emès les factures del contracte.
// Serveix per veure els comptes antics després d'un canvi de llogater, una
// subrogació o un canvi de compte. Es carrega en obrir el desplegable.
import { ref, watch, nextTick, onBeforeUnmount } from 'vue';
import { useI18n } from 'vue-i18n';
import { formatDate } from '~/utils/date';
import IBAN from '~/components/atoms/IBAN.vue';

const props = defineProps({
  contractId: { type: Number, required: true },
});

const { t } = useI18n();
const { $ContractApiService } = useNuxtApp();

const PANEL_WIDTH = 384;
const PANEL_MAX_HEIGHT = 320;
const open = ref(false);
const anchor = ref(null);
const panel = ref(null);
const panelStyle = ref({});
const accounts = ref([]);
const loading = ref(false);
const error = ref(false);
const loadedFor = ref(null);
// Cada consulta té un número: només la darrera pot escriure el resultat, perquè
// una resposta endarrerida d'un altre contracte no el sobreescrigui.
let requestSeq = 0;

const load = async () => {
  const contractId = props.contractId;
  if (loadedFor.value === contractId) return;
  const seq = ++requestSeq;
  loading.value = true;
  error.value = false;
  try {
    const data = await $ContractApiService.getBilledAccounts(contractId);
    if (seq !== requestSeq) return;
    accounts.value = data || [];
    loadedFor.value = contractId;
  } catch (e) {
    if (seq !== requestSeq) return;
    error.value = true;
    accounts.value = [];
  } finally {
    if (seq === requestSeq) loading.value = false;
  }
};

const updatePosition = () => {
  const el = anchor.value;
  if (!el || typeof window === 'undefined') return;
  const rect = el.getBoundingClientRect();
  const margin = 8;
  let left = rect.right - PANEL_WIDTH;
  if (left < margin) left = margin;
  if (left + PANEL_WIDTH + margin > window.innerWidth) {
    left = Math.max(margin, window.innerWidth - PANEL_WIDTH - margin);
  }
  // S'obre per sota del botó; si no hi cap i a sobre hi ha més espai, per sobre.
  const below = window.innerHeight - rect.bottom - 4 - margin;
  const above = rect.top - 4 - margin;
  if (below >= PANEL_MAX_HEIGHT || below >= above) {
    panelStyle.value = { top: `${rect.bottom + 4}px`, left: `${left}px`, maxHeight: `${Math.min(PANEL_MAX_HEIGHT, below)}px` };
  } else {
    panelStyle.value = { bottom: `${window.innerHeight - rect.top + 4}px`, left: `${left}px`, maxHeight: `${Math.min(PANEL_MAX_HEIGHT, above)}px` };
  }
};

// Es tanca en fer scroll a la pàgina, però no en fer-ne dins el desplegable.
const onScroll = (event) => {
  const el = panel.value;
  if (el && (event.target === el || el.contains(event.target))) return;
  open.value = false;
};

const removeListeners = () => {
  if (typeof window === 'undefined') return;
  window.removeEventListener('resize', updatePosition);
  window.removeEventListener('scroll', onScroll, true);
};

watch(open, async (isOpen) => {
  if (typeof window === 'undefined') return;
  if (isOpen) {
    load();
    await nextTick();
    updatePosition();
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', onScroll, true);
  } else {
    removeListeners();
  }
});

watch(() => props.contractId, () => {
  requestSeq++;
  loadedFor.value = null;
  loading.value = false;
  error.value = false;
  accounts.value = [];
  open.value = false;
});

onBeforeUnmount(removeListeners);

const period = (account) => {
  const first = formatDate(account.first_date);
  const last = formatDate(account.last_date);
  return first === last ? first : `${first} - ${last}`;
};
</script>

<template>
  <div class="relative flex-shrink-0">
    <button ref="anchor" type="button"
      class="px-1.5 py-1 text-slate-400 hover:text-sky-600 rounded bg-white/80 border-2 border-slate-400 flex items-center justify-center hover:bg-white hover:border-sky-600"
      :aria-expanded="open" :title="t('contract_block.billed_accounts_history')" @click.stop="open = !open">
      <Icon name="uix-sharp:billing-history" class="w-3.5 h-3.5 scale-150" />
    </button>

    <Teleport to="body">
      <div v-if="open" class="fixed inset-0 z-50">
        <button type="button" class="absolute inset-0 w-full h-full bg-transparent"
          :aria-label="t('common.close')" @click.stop="open = false" />

        <div ref="panel"
          class="absolute bg-white border border-slate-200 shadow-lg rounded-md text-xs overflow-auto"
          :style="{ ...panelStyle, width: PANEL_WIDTH + 'px' }"
          @click.stop @mousedown.stop>
          <div class="px-3 py-2 border-b border-slate-100 sticky top-0 bg-white z-10">
            <div class="font-medium text-slate-600">{{ t('contract_block.billed_accounts') }}</div>
            <div class="text-slate-400">{{ t('contract_block.billed_accounts_hint') }}</div>
          </div>

          <div v-if="loading" class="px-3 py-4 text-center text-slate-400">
            <Icon name="fa6-solid:spinner" class="animate-spin" />
          </div>
          <div v-else-if="error" class="px-3 py-4 text-center text-red-500">
            {{ t('common.error') }}
          </div>
          <ul v-else-if="accounts.length" class="divide-y divide-slate-100">
            <li v-for="account in accounts" :key="`${account.iban}-${account.payer_token}`" class="px-3 py-2 space-y-0.5"
              :class="{ 'bg-sky-50': account.is_current }">
              <div class="flex items-center justify-between gap-2">
                <IBAN :value="account.iban" />
                <span v-if="account.is_current" class="text-sky-600 uppercase font-bold whitespace-nowrap">
                  {{ t('contract_block.billed_accounts_current') }}
                </span>
              </div>
              <div class="text-slate-700 truncate">
                <template v-if="account.payer_name || account.payer_token">
                  {{ account.payer_name || '-' }}<span v-if="account.payer_token" class="text-slate-400"> ({{ account.payer_token }})</span>
                </template>
                <span v-else class="text-slate-400">{{ t('contract_block.billed_accounts_no_payer') }}</span>
              </div>
              <div class="flex items-center justify-between gap-2 text-slate-500">
                <span>{{ period(account) }}</span>
                <span class="text-slate-400 whitespace-nowrap">{{ t('contract_block.billed_accounts_invoices', account.invoices) }}</span>
              </div>
            </li>
          </ul>
          <div v-else class="px-3 py-4 text-center text-slate-400">
            {{ t('common.no_data') }}
          </div>
        </div>
      </div>
    </Teleport>
  </div>
</template>
