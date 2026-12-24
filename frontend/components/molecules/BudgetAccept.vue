<script setup>
import { ref, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';
import ButtonOutline from '~/components/atoms/ButtonOutline.vue';
import AddContracts from '~/components/molecules/AddContracts.vue';
import AddSupplyPoints from '~/components/molecules/AddSupplyPoints.vue';

// Acceptar un pressupost (passar-lo a factura) vinculant-lo opcionalment a un contracte o a un
// punt de subministrament existent. Si es tria contracte, el punt és el del contracte.
// Per defecte es proposen els contractes de la mateixa persona.
const props = defineProps({
  invoiceId: { type: [Number, String], required: true },
  personId: { type: [Number, String], default: null },
});
const emit = defineEmits(['accepted']);

const { t } = useI18n();
const toast = useToast();
const { $ContractApiService, $InvoiceApiService } = useNuxtApp();

const view = ref('form'); // form | contracts | supply_points
const personContracts = ref([]);
const contract = ref(null);
const supplyPoint = ref(null);
const saving = ref(false);

const contractLabel = (item) => `${item.token}${item.holder_name ? ` - ${item.holder_name}` : ''}`;

onMounted(async () => {
  if (!props.personId) return;
  try {
    personContracts.value = await $ContractApiService.getByPerson(props.personId);
  } catch (error) {
    console.error(error);
  }
});

const onContractChange = (event) => {
  const id = Number(event.target.value) || null;
  contract.value = id ? personContracts.value.find((item) => item.id === id) : null;
  if (contract.value) supplyPoint.value = null;
};
const onContractPicked = (item) => {
  contract.value = item;
  supplyPoint.value = null;
  view.value = 'form';
};
const onSupplyPointPicked = (item) => {
  supplyPoint.value = item;
  contract.value = null;
  view.value = 'form';
};

const accept = async () => {
  if (!confirm(t('confirmation_text_block.confirm_budget_invoice'))) return;
  saving.value = true;
  try {
    const response = await $InvoiceApiService.generateInvoiceBudget({
      entity: 'invoice',
      object_id: props.invoiceId,
      is_budget: false,
      link_contract_id: contract.value?.id || null,
      link_supply_point_id: supplyPoint.value?.id || null,
    });
    if (response) {
      toast.success(t('billing_block.generated_invoice'));
      emit('accepted');
    }
  } catch (error) {
    console.error(error);
  } finally {
    saving.value = false;
  }
};
</script>

<template>
  <div class="text-base">
    <button v-if="view !== 'form'" type="button" class="mb-2 text-sky-500 hover:underline flex items-center gap-1"
      @click="view = 'form'">
      <Icon name="fa6-solid:arrow-left" /> {{ $t('common.go_back') }}
    </button>
    <AddContracts v-if="view === 'contracts'" :multiple="false" :selected_items="contract ? [contract] : []"
      @item-clicked="onContractPicked" />
    <AddSupplyPoints v-else-if="view === 'supply_points'" :multiple="false" :selected_items="supplyPoint ? [supplyPoint] : []"
      @item-clicked="onSupplyPointPicked" />
    <div v-else class="space-y-3">
      <h2 class="text-xl font-semibold">{{ $t('billing_block.to_invoice') }}</h2>
      <p class="text-sm text-slate-500">{{ $t('billing_block.link_budget_title') }}</p>
      <select class="input" :value="contract?.id || ''" @change="onContractChange">
        <option value="">{{ $t('billing_block.link_no_contract') }}</option>
        <option v-for="item in personContracts" :key="item.id" :value="item.id">{{ contractLabel(item) }}</option>
        <option v-if="contract && !personContracts.some((item) => item.id === contract.id)" :value="contract.id">
          {{ contractLabel(contract) }}
        </option>
      </select>
      <div v-if="supplyPoint" class="flex items-center gap-2">
        {{ $t('billing_block.link_supply_point') }}: {{ supplyPoint.token }}
        <button type="button" class="text-red-500 hover:underline" @click="supplyPoint = null">{{ $t('common.delete') }}</button>
      </div>
      <div class="flex gap-3">
        <ButtonOutline @click="view = 'contracts'">{{ $t('billing_block.link_search_contract') }}</ButtonOutline>
        <ButtonOutline @click="view = 'supply_points'">{{ $t('billing_block.link_search_supply_point') }}</ButtonOutline>
      </div>
      <button class="button-primary" :disabled="saving" @click="accept">{{ $t('billing_block.to_invoice') }}</button>
    </div>
  </div>
</template>
