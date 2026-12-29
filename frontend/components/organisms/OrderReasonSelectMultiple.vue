<script setup>
import { useI18n } from 'vue-i18n';
import H1Region from '~/components/atoms/H1Region.vue';
import { fetchAllPages } from '~/utils/pagination';
import { useToast } from 'vue-toastification';
import Draggable from 'vuedraggable';

const props = defineProps({
  modelValue: {
    type: Array,
    default: () => []
  }
});

const { t } = useI18n();
const { $OrderReasonApiService, $apiManager } = useNuxtApp();
const apiHost = useRuntimeConfig().public.apiHost;
const toast = useToast();

const emit = defineEmits(['update:modelValue']);

const columnClass = ref('grid-cols-[35px,120px,1fr]');

const pending = ref(true);
const error = ref(null);
const items = ref([]);

const selectedItems = computed({
  get() {
    return props.modelValue;
  },
  set(value) {
    emit('update:modelValue', value);
  }
});

const getData = async () => {
  pending.value = true;
  try {
    items.value = await fetchAllPages((page) => $OrderReasonApiService.getAll('', [], page));
    pending.value = false;
    error.value = null;
  } 
  catch (err) {
    error.value = err;
    pending.value = false;
  }
}

// Motiu nou des de la fitxa del tipus d'ordre: es crea i queda marcat.
const showNewForm = ref(false);
const saving = ref(false);
const newReason = reactive({ token: '', name: '' });

const createReason = async () => {
  const token = newReason.token.trim();
  if (!token || saving.value) return;

  saving.value = true;
  try {
    const created = await $apiManager.fetch(`${apiHost}/order/order-reason/`, 'POST',
      { token, name: newReason.name.trim() || token });
    items.value.push(created);
    selectedItems.value = [...selectedItems.value, created.id];
    Object.assign(newReason, { token: '', name: '' });
    showNewForm.value = false;
  }
  catch (err) {
    console.error('Error:', err);
    toast.error(t('common.error'));
  }
  finally {
    saving.value = false;
  }
}

onMounted(() => {
  getData();
});
</script>

<template>
    <div v-if="pending">
        <p>{{ $t('common.loading') }}...</p>
    </div>
    <div v-else-if="error">
        <p>Error: {{ error.message }}</p>
        <p>
        <button @click="getData" class="underline text-sky-500 hover:no-underline">
            {{ $t('common.load_again') }}
        </button>
        </p>
    </div>
    <div v-else>
        <H1Region class="mb-3">{{ $t('order_block.reasons') }}</H1Region>
        <div v-if="items">
            <div id="config__totals" class="text-sm text-right text-slate-500">
                {{ $t('common.total') }}: {{ items.length }}
            </div>
            <div id="config__items" class="text-base">
                <div :class="['heading', 'grid', columnClass, 'gap-3', 'text-base', 'border-b', 'items-center']">
                    <span class="text-slate-400 p-1">#</span>
                    <span class="text-slate-400 p-1">{{ $t('common.identification') }} </span>
                    <span class="text-slate-400 p-1">{{ $t('common.name') }} </span>
                </div>
                <Draggable v-model="items" itemKey="id" handle=".handle-move" class="dragArea">
                    <template #item="{ element: item }">
                        <div :class="['grid', columnClass, 'gap-3', 'text-base', 'border-b', 'items-center', 'bg-white']">
                            <span class="text-slate-900 p-1 border-r">
                                <input type="checkbox" :value="item.id" v-model="selectedItems" />
                            </span>
                            <span class="text-slate-900 p-1 border-r cursor-pointer relative">
                                {{ item.token }}
                            </span>
                            <span class="text-slate-900 p-1 border-r font-semibold">
                                {{ item.name }}
                            </span>
                        </div>
                    </template>
                </Draggable>

                <form v-if="showNewForm" :class="['grid', columnClass, 'gap-3', 'border-b', 'items-center', 'bg-white']"
                    @submit.prevent="createReason">
                    <span></span>
                    <input v-model="newReason.token" type="text" class="input !py-1" maxlength="255" required
                        :placeholder="t('common.identification')" />
                    <span class="flex gap-2 p-1">
                        <input v-model="newReason.name" type="text" class="input !py-1 flex-1" maxlength="255"
                            :placeholder="t('common.name')" />
                        <button type="submit" class="button-secondary !py-1" :disabled="saving">{{ t('common.save') }}</button>
                        <button type="button" class="button-default-xs !py-1" :disabled="saving"
                            @click="showNewForm = false">{{ t('common.cancel') }}</button>
                    </span>
                </form>
                <button v-else type="button" @click="showNewForm = true"
                    class="block w-full px-1 py-1 text-slate-400 border-b hover:bg-slate-200 text-left active:bg-slate-300">
                    <Icon name="fa6-solid:plus" class="text-slate-400" /> {{ t('common.new_register') }}
                </button>
            </div> <!-- end items -->
        </div> <!-- end if items -->
    </div>
</template>