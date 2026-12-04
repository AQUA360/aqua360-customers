<script setup>
// Reobertura ràpida d'un tall: factura de reconnexió, ordre de reposar el
// subministrament i treure els punts del tall, per a diversos punts alhora.
import { ref, computed, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';

const { t } = useI18n();
const toast = useToast();
const { $SupplyCutApiService } = useNuxtApp();

const open = defineModel('open', { type: Boolean, default: false });

const props = defineProps({
  supplyCutId: { type: Number, required: true },
});

const emit = defineEmits(['done']);

const loading = ref(false);
const saving = ref(false);
const options = ref(null);
const selectedPoints = ref([]);
const selectedRates = ref([]);
const paymentType = ref('');
const generateInvoice = ref(true);
const createOrders = ref(true);
const restoreNow = ref(true);
const observation = ref('');
const rateSearch = ref('');
const results = ref(null);

const points = computed(() => options.value?.supply_points || []);
const allPointsSelected = computed(() => points.value.length > 0 && selectedPoints.value.length === points.value.length);

// Les marcades com a reobertura, sempre a dalt; la resta, filtrades per la cerca.
const visibleRates = computed(() => {
  const rates = options.value?.price_rates || [];
  const query = rateSearch.value.trim().toLowerCase();
  return rates.filter((rate) =>
    rate.is_supply_reopen_fee
    || selectedRates.value.includes(rate.id)
    || (query && `${rate.name || ''} ${rate.product || ''}`.toLowerCase().includes(query)),
  );
});

const pointsWithoutContract = computed(() =>
  points.value.filter((p) => selectedPoints.value.includes(p.id) && !p.contract),
);

const canSubmit = computed(() => {
  if (saving.value || !selectedPoints.value.length) return false;
  if (!generateInvoice.value && !createOrders.value && !restoreNow.value) return false;
  if (generateInvoice.value && (!selectedRates.value.length || pointsWithoutContract.value.length)) return false;
  if (createOrders.value && !options.value?.order_type) return false;
  return true;
});

const load = async () => {
  loading.value = true;
  results.value = null;
  try {
    const response = await $SupplyCutApiService.getReopenOptions(props.supplyCutId);
    options.value = response;
    selectedPoints.value = (response.supply_points || []).map((p) => p.id);
    selectedRates.value = (response.price_rates || []).filter((r) => r.is_supply_reopen_fee).map((r) => r.id);
    // Seguretat, manteniment o obres: per defecte no es cobra; l'usuari la pot activar.
    generateInvoice.value = !!response.can_add_invoice && response.invoice_by_default !== false;
    createOrders.value = !!response.can_add_order && !!response.order_type;
  } catch (err) {
    console.error(err);
    toast.error(t('common.error'));
    open.value = false;
  } finally {
    loading.value = false;
  }
};

watch(open, (isOpen) => {
  if (isOpen) {
    paymentType.value = '';
    restoreNow.value = true;
    observation.value = '';
    rateSearch.value = '';
    load();
  }
});

// Si el tall canvia amb la finestra oberta (per exemple, amb enrere/endavant del
// navegador), les opcions carregades són de l'altre tall: es tanca.
watch(() => props.supplyCutId, () => {
  if (open.value && !saving.value) open.value = false;
});

const toggleAllPoints = () => {
  selectedPoints.value = allPointsSelected.value ? [] : points.value.map((p) => p.id);
};

const close = () => {
  if (saving.value) return;
  open.value = false;
};

const submit = async () => {
  if (!canSubmit.value) return;
  if (!confirm(t('supply_cut_reopen.confirm', { n: selectedPoints.value.length }))) return;
  saving.value = true;
  try {
    const response = await $SupplyCutApiService.reopen(props.supplyCutId, {
      supply_points: selectedPoints.value,
      price_rates: generateInvoice.value ? selectedRates.value : [],
      payment_type: paymentType.value || null,
      generate_invoice: generateInvoice.value,
      create_orders: createOrders.value,
      restore_now: restoreNow.value,
      observation: observation.value || null,
    });
    results.value = response?.results || [];
    toast.success(response?.check_response?.message || t('common.correct_save'));
    emit('done', response);
  } catch (err) {
    console.error(err);
    toast.error(err?.response?.data?.message || err?.data?.message || err?.message || t('common.error_save'));
  } finally {
    saving.value = false;
  }
};
</script>

<template>
  <Teleport to="body">
    <div v-if="open">
      <div class="fixed inset-0 bg-black bg-opacity-50 z-[60]" @click="close" />
      <div class="fixed inset-0 z-[70] flex items-center justify-center overflow-y-auto p-4" role="dialog"
        aria-modal="true" aria-labelledby="supply-cut-reopen-title" @click="close">
        <div class="bg-white rounded-lg shadow-xl p-6 max-w-3xl w-full relative" @click.stop>
          <button type="button" class="absolute top-4 right-4 text-gray-500 hover:text-gray-700"
            :aria-label="t('common.cancel')" @click="close">
            <Icon name="fa6-solid:xmark" class="text-xl" />
          </button>

          <p id="supply-cut-reopen-title" class="text-base font-semibold text-slate-700 mb-3 pr-8">
            <Icon name="fa6-solid:faucet-drip" class="mr-2" />{{ t('supply_cut_reopen.title') }}
          </p>

          <div v-if="loading" class="py-8 text-center text-slate-400">
            <Icon name="fa6-solid:spinner" class="animate-spin text-xl" />
          </div>

          <!-- Resultat -->
          <div v-else-if="results">
            <div class="max-h-80 overflow-y-auto border border-slate-200 rounded-md divide-y text-sm">
              <div class="grid grid-cols-4 gap-2 px-3 py-2 font-semibold text-slate-600 bg-slate-50">
                <span>{{ t('supply_point') }}</span>
                <span>{{ t('contract') }}</span>
                <span>{{ t('supply_cut_reopen.invoice') }}</span>
                <span>{{ t('common.work_order') }}</span>
              </div>
              <div v-for="row in results" :key="row.supply_point.id" class="grid grid-cols-4 gap-2 px-3 py-2 text-slate-600">
                <span>{{ row.supply_point.token }}</span>
                <span>{{ row.contract?.token || '—' }}</span>
                <span>{{ row.invoice?.serie_final || '—' }}</span>
                <span>{{ row.order?.token || '—' }}</span>
              </div>
            </div>
            <div class="flex justify-end mt-4">
              <button type="button" class="button-default" @click="close">{{ t('common.close') }}</button>
            </div>
          </div>

          <div v-else-if="options" class="space-y-4 text-sm">
            <!-- Punts -->
            <fieldset class="border rounded px-3 py-2">
              <legend class="px-2 font-semibold text-slate-700">{{ t('common.supply_points') }}</legend>
              <label class="flex items-center gap-2 text-slate-500 mb-2">
                <input type="checkbox" class="checkbox" :checked="allPointsSelected" @change="toggleAllPoints" />
                {{ t('supply_cut_reopen.select_all') }} ({{ selectedPoints.length }}/{{ points.length }})
              </label>
              <div class="max-h-48 overflow-y-auto divide-y border border-slate-200 rounded-md">
                <label v-for="p in points" :key="p.id"
                  class="grid grid-cols-[24px,120px,1fr,1fr] gap-2 items-center px-2 py-1.5 cursor-pointer hover:bg-slate-50">
                  <input v-model="selectedPoints" :value="p.id" type="checkbox" class="checkbox" />
                  <span class="text-slate-700">{{ p.token }}</span>
                  <span class="text-slate-500 truncate">{{ p.address_complete }}</span>
                  <span v-if="p.contract" class="text-slate-500 truncate">
                    {{ p.contract.token }} · {{ p.contract.holder }}
                  </span>
                  <span v-else class="text-amber-700">{{ t('supply_cut_reopen.no_contract') }}</span>
                </label>
              </div>
            </fieldset>

            <!-- Factura -->
            <fieldset class="border rounded px-3 py-2">
              <legend class="px-2 font-semibold text-slate-700">
                <label class="flex items-center gap-2">
                  <input v-model="generateInvoice" type="checkbox" class="checkbox" :disabled="!options.can_add_invoice" />
                  {{ t('supply_cut_reopen.generate_invoice') }}
                </label>
              </legend>
              <p v-if="options.invoice_by_default === false" class="text-xs text-slate-500 mb-2">
                <Icon name="fa6-solid:circle-info" class="mr-1" />
                {{ t('supply_cut_reopen.no_charge_cause', { cause: options.cause || '' }) }}
              </p>
              <div v-if="generateInvoice" class="space-y-2">
                <p v-if="pointsWithoutContract.length" class="text-amber-700">
                  {{ t('supply_cut_reopen.points_without_contract', { n: pointsWithoutContract.length }) }}
                </p>
                <input v-model="rateSearch" type="text" :placeholder="t('supply_cut_reopen.search_rate')" autocomplete="off"
                  class="w-full border border-slate-300 rounded-md px-3 py-1.5 text-sm" />
                <div class="max-h-40 overflow-y-auto divide-y border border-slate-200 rounded-md">
                  <label v-for="rate in visibleRates" :key="rate.id"
                    class="flex items-center gap-2 px-2 py-1.5 cursor-pointer hover:bg-slate-50">
                    <input v-model="selectedRates" :value="rate.id" type="checkbox" class="checkbox" />
                    <span class="text-slate-700">{{ rate.name }}</span>
                    <span v-if="rate.product" class="text-xs text-slate-400">{{ rate.product }}</span>
                    <span v-if="rate.is_supply_reopen_fee" class="text-xs text-sky-600 ml-auto">{{ t('supply_reopen_fee') }}</span>
                  </label>
                  <p v-if="!visibleRates.length" class="px-2 py-2 text-slate-400">
                    {{ t('supply_cut_reopen.no_reopen_rates') }}
                  </p>
                </div>
                <div class="flex items-center gap-2">
                  <label for="reopen_payment_type" class="text-slate-600">{{ t('supply_cut_reopen.payment_type') }}</label>
                  <select id="reopen_payment_type" v-model="paymentType" class="border border-slate-300 rounded-md px-2 py-1">
                    <option value="">{{ t('supply_cut_reopen.contract_payment') }}</option>
                    <option v-for="pt in options.payment_types" :key="pt.id" :value="pt.id">{{ pt.name }}</option>
                  </select>
                </div>
                <p class="text-xs text-slate-400">{{ t('supply_cut_reopen.one_invoice_per_contract') }}</p>
              </div>
            </fieldset>

            <!-- Ordre i tall -->
            <fieldset class="border rounded px-3 py-2 space-y-2">
              <legend class="px-2 font-semibold text-slate-700">{{ t('supply_cut_reopen.actions') }}</legend>
              <label class="flex items-center gap-2">
                <input v-model="createOrders" type="checkbox" class="checkbox"
                  :disabled="!options.can_add_order || !options.order_type" />
                {{ t('supply_cut_reopen.create_orders') }}
                <span v-if="options.order_type" class="text-xs text-slate-400">({{ options.order_type.name }})</span>
                <span v-else class="text-xs text-amber-700">{{ t('supply_cut_reopen.no_order_type') }}</span>
              </label>
              <label class="flex items-center gap-2">
                <input v-model="restoreNow" type="checkbox" class="checkbox" />
                {{ t('supply_cut_reopen.restore_now') }}
              </label>
              <textarea v-model="observation" rows="2" :placeholder="t('common.observations')"
                class="w-full border border-slate-300 rounded-md px-3 py-1.5 text-sm" />
            </fieldset>

            <div class="flex justify-end gap-2">
              <button type="button" class="button-default" :disabled="saving" @click="close">{{ t('common.cancel') }}</button>
              <button type="button" class="button-primary disabled:opacity-50" :disabled="!canSubmit" @click="submit">
                <Icon v-if="saving" name="fa6-solid:spinner" class="animate-spin mr-1" />
                {{ t('supply_cut_reopen.submit', { n: selectedPoints.length }) }}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>
