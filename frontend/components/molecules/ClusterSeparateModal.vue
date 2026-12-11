<script setup>
// Separa punts de subministrament d'una bateria: els punts triats deixen de
// penjar de la bateria i queden com a punts individuals.
import { ref, computed, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';

const props = defineProps({
  clusterId: { type: Number, required: true },
  // Sortides de la bateria, cadascuna amb `supply_points`
  nozzles: { type: Array, default: () => [] }
});

const { t } = useI18n();
const toast = useToast();
const { $ClusterApiService } = useNuxtApp();

const open = defineModel('open', { type: Boolean, default: false });
const emit = defineEmits(['saved']);

const selected = ref([]);
const saving = ref(false);

const items = computed(() => props.nozzles.flatMap(nozzle =>
  (nozzle.supply_points || []).map(sp => ({ id: sp.id, token: sp.token, nozzle: nozzle.token, meter: sp.meter_code }))
));

watch(open, (isOpen) => {
  if (isOpen) {
    selected.value = [];
    saving.value = false;
  }
}, { immediate: true });

const allSelected = computed(() => items.value.length > 0 && selected.value.length === items.value.length);
const toggleAll = () => {
  selected.value = allSelected.value ? [] : items.value.map(item => item.id);
};

const handleCancel = () => {
  if (saving.value) return;
  open.value = false;
};

const handleSave = async () => {
  if (saving.value || selected.value.length === 0) return;
  saving.value = true;
  try {
    const result = await $ClusterApiService.separateSupplyPoints(props.clusterId, selected.value);
    toast.success(t('service_block.cluster_separate_done', { count: result?.separated ?? selected.value.length }));
    emit('saved');
    open.value = false;
  } catch (err) {
    console.error(err);
  } finally {
    saving.value = false;
  }
};
</script>

<template>
  <Teleport to="body">
    <div v-if="open">
      <div class="fixed inset-0 bg-black bg-opacity-50 z-[60]" @click="handleCancel" />
      <div class="fixed inset-0 z-[70] flex items-center justify-center overflow-y-auto p-4" role="dialog"
        aria-modal="true" aria-labelledby="cluster-separate-title" @click="handleCancel">
        <div class="bg-white rounded-lg shadow-xl p-6 max-w-lg w-full relative" @click.stop>
          <button type="button" class="absolute top-4 right-4 text-gray-500 hover:text-gray-700"
            :aria-label="t('common.cancel')" :disabled="saving" @click="handleCancel">
            <Icon name="fa6-solid:xmark" class="text-xl" />
          </button>

          <h2 id="cluster-separate-title" class="text-lg font-semibold text-slate-800 mb-1 pr-8">
            {{ t('service_block.cluster_separate') }}
          </h2>
          <p class="text-sm text-slate-600 mb-4">{{ t('service_block.cluster_separate_help') }}</p>

          <p v-if="items.length === 0" class="text-sm text-slate-500">{{ t('service_block.cluster_separate_empty') }}</p>
          <div v-else>
            <label class="flex items-center gap-2 text-sm font-medium text-slate-700 cursor-pointer mb-2">
              <input type="checkbox" :checked="allSelected" @change="toggleAll" />
              {{ t('service_block.cluster_separate_all') }}
            </label>
            <ul class="max-h-72 overflow-y-auto border border-slate-200 rounded divide-y divide-slate-100">
              <li v-for="item in items" :key="item.id">
                <label class="flex items-center gap-2 px-3 py-2 text-sm cursor-pointer hover:bg-slate-50">
                  <input v-model="selected" type="checkbox" :value="item.id" />
                  <span class="font-medium text-slate-800">{{ item.token }}</span>
                  <span class="text-slate-400">{{ item.nozzle }}<template v-if="item.meter"> · {{ item.meter }}</template></span>
                </label>
              </li>
            </ul>
          </div>

          <div class="flex justify-end gap-2 mt-6 pt-4 border-t border-slate-100">
            <button type="button" class="button-default" :disabled="saving" @click="handleCancel">
              {{ t('common.cancel') }}
            </button>
            <button type="button" class="button-primary flex items-center gap-2"
              :disabled="saving || selected.length === 0" @click="handleSave">
              <Icon :name="saving ? 'fa6-solid:spinner' : 'fa6-solid:link-slash'" :class="{ 'animate-spin': saving }" />
              {{ t('service_block.cluster_separate_action', { count: selected.length }) }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>
