<script setup>
// Regió d'una liquidació de facturació: dades, factures, pestanyes i accions. Les accions es fan
// sobre una de les factures i el servidor les aplica a totes les de la liquidació.
import { computed, ref, watch, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';
import { formatDate } from '~/utils/date';
import { formatMoneyWithCurrency } from '~/utils/money';
import H1Region from '~/components/atoms/H1Region.vue';
import FieldDetail from '~/components/atoms/FieldDetail.vue';
import DropdownOption from '~/components/atoms/DropdownOption.vue';
import AppLoading from '~/components/atoms/AppLoading.vue';
import OptionsDropdown from '~/components/molecules/OptionsDropdown.vue';
import InvoicePaymentDetail from '~/components/molecules/InvoicePaymentDetail.vue';
import InvoiceLineItemDetailInvoice from '~/components/molecules/InvoiceLineItemDetailInvoice.vue';
import AddInvoiceBudget from '~/components/molecules/AddInvoiceBudget.vue';
import PersonBankSelect from '~/components/molecules/PersonBankSelect.vue';
import InvoiceRegionModals from '~/components/organisms/InvoiceRegionModals.vue';
import InvoiceRegion from '~/components/organisms/InvoiceRegion.vue';
import PaymentRegion from '~/components/organisms/PaymentRegion.vue';
import ContractRegion from '~/components/organisms/ContractRegion.vue';
import { usePinnedContractCoversPage } from '~/composables/usePinnedContractLayer';

const props = defineProps({
  id: { type: Number, required: true },
  isSubRegion: { type: Boolean, default: false },
});

const emit = defineEmits(['show-subregion', 'changed', 'close-subregion']);

const { t } = useI18n();
const toast = useToast();
const config = useRuntimeConfig();
const pinnedContractCoversPage = usePinnedContractCoversPage();
const { $apiManager, $InvoiceApiService, $ContractApiService, $PersonApiService, $ConfigProjectApiService } = useNuxtApp();

const settlement = ref(null);
// Detall complet de cada factura: és el que decideix quines accions es poden fer
const invoices = ref([]);
const statusTokens = ref({});
const permissions = ref(null);
const pending = ref(true);
const error = ref(null);
const reload = ref(0);

const activeTab = ref('payments');
const subRegion = ref(null);
const subRegionId = ref(null);

const modalsRef = ref(null);
const modalInvoice = ref(null);
const refactorInvoice = ref(null);
const persons = ref([]);

const getData = async (load = true) => {
  if (load) pending.value = true;
  error.value = null;
  try {
    for (const name of ['confirmed', 'paid', 'pending', 'cancelled', 'dropped']) {
      statusTokens.value[name] = await $ConfigProjectApiService.get(`invoice_status_${name}_token`);
    }
    settlement.value = await $apiManager.fetch(`${config.public.apiHost}/billing/invoice-settlement/${props.id}/`, 'GET');
    invoices.value = await Promise.all(settlement.value.invoices.map((invoice) => $InvoiceApiService.getDetail(invoice.id)));
    modalInvoice.value = invoices.value.find((invoice) => invoice.id === modalInvoice.value?.id)
      ?? invoices.value[0] ?? null;
    reload.value += 1;
  } catch (err) {
    console.error(err);
    error.value = err;
  } finally {
    pending.value = false;
  }
};

const statusOf = (invoice) => invoice.status?.token;
const isClosed = (invoice) => [statusTokens.value.cancelled, statusTokens.value.dropped].includes(statusOf(invoice));
// Amb una remesa sense enviar o un cobrament agrupat no es pot tocar, com a la regió de la factura
const isBlocked = computed(() => invoices.value.some((invoice) =>
  invoice.remittances?.some((remittance) => !remittance.sent_at)
  || invoice.joined_payments?.some((joined) => !joined.allow_change)));

const toConfirm = computed(() => invoices.value.find((invoice) => statusOf(invoice) === statusTokens.value.pending));
const toPay = computed(() => invoices.value.find((invoice) =>
  !toConfirm.value && !isClosed(invoice) && statusOf(invoice) !== statusTokens.value.paid
  && Number(invoice.left_to_pay) !== 0 && invoice.total_payments > 0));
const toReturn = computed(() => invoices.value.find((invoice) =>
  statusOf(invoice) !== statusTokens.value.pending && !isClosed(invoice)
  && !invoice.return_invoice && !invoice.returned_invoice));
const toRefactor = computed(() => invoices.value.find((invoice) =>
  statusOf(invoice) !== statusTokens.value.pending && !invoice.refactor_invoice && invoice.contract));

const changed = async (load = false) => {
  await getData(load);
  emit('changed');
};

const confirmSettlement = async () => {
  const numbers = invoices.value.map((invoice) => invoice.serie_final || invoice.token).join(', ');
  if (!confirm(`${t('confirmation_text_block.confirm_confirm_invoice')}\n\n${t('billing_block.settlement_joint_action', { invoices: numbers })}`)) return;
  try {
    await $InvoiceApiService.save({ id: toConfirm.value.id, status_token: statusTokens.value.confirmed });
    await changed();
  } catch (err) {
    console.error(err);
    toast.error(t('common.error_save'));
  }
};

const withModals = async (invoice, open) => {
  modalInvoice.value = invoice;
  await nextTick();
  modalsRef.value?.[open]();
};

const openSubRegion = (component, id) => {
  subRegion.value = component;
  subRegionId.value = id;
  emit('show-subregion', true);
};

const closeSubRegion = () => {
  subRegion.value = null;
  emit('show-subregion', false);
};

const loadPersons = async () => {
  const contract = modalInvoice.value?.contract;
  const ids = [...new Set([contract?.holder_id, contract?.tenant_id, contract?.owner_id].filter(Boolean))];
  try {
    persons.value = await Promise.all(ids.map((id) => $PersonApiService.getFullDetail(id)));
  } catch (err) {
    console.error(err);
  }
};

const openRefactor = () => {
  refactorInvoice.value = toRefactor.value;
  openSubRegion('Refactor', toRefactor.value.id);
};

const onRefactored = async () => {
  closeSubRegion();
  await changed();
};

const contractPersons = computed(() => {
  const contract = refactorInvoice.value?.contract;
  return contract ? [contract.holder, contract.tenant, contract.owner] : [];
});

const onPersonBankSelected = (bank) => {
  modalsRef.value?.onPersonBankSelected(bank);
  closeSubRegion();
};

watch(() => props.id, async () => {
  closeSubRegion();
  modalInvoice.value = null;
  await getData();
  await loadPersons();
});

onMounted(async () => {
  try {
    permissions.value = await $InvoiceApiService.getPermissions();
  } catch (err) {
    console.error(err);
  }
  await getData();
  await loadPersons();
});

const tabClass = (tab) => (activeTab.value === tab
  ? 'text-sky-600 border-sky-600' : 'hover:text-gray-600 hover:border-gray-300');
</script>

<template>
  <div class="region__content h-full">
    <AppLoading v-if="pending" :text="t('common.loading')" />
    <div v-else-if="error">
      <p>Error: {{ error.message }}</p>
      <p><button class="underline text-sky-500 hover:no-underline" @click="getData()">{{ t('common.load_again') }}</button></p>
    </div>
    <div v-else-if="settlement" class="pr-2 relative pb-24 transition-all duration-500 ease"
      :class="{ 'h-full overflow-y-auto': !isSubRegion, 'mr-[48vw]': !isSubRegion && subRegion && subRegion !== 'PersonBankSelect' }">
      <InvoiceRegionModals v-if="modalInvoice" ref="modalsRef" class="overflow-x-hidden" :invoice-id="modalInvoice.id"
        :data="modalInvoice" :local-persons="persons" :is_paid="statusOf(modalInvoice) === statusTokens.paid"
        @refresh-data="changed()" @open-person-bank-select="openSubRegion('PersonBankSelect', null)"
        @close-person-bank-select="closeSubRegion" />

      <div class="flex justify-between relative">
        <H1Region class="mb-3">{{ t('invoice_settlement') }} {{ settlement.serie_final || `#${settlement.id}` }}</H1Region>
        <OptionsDropdown v-if="permissions?.can_change && !(isSubRegion && subRegion)" id="InvoiceSettlementOptions">
          <DropdownOption v-if="toConfirm" :name="t('common.confirm')" @click="confirmSettlement">
            <Icon name="fa6-solid:check" class="display-inline mr-2" /> {{ t('common.confirm') }}
          </DropdownOption>
          <DropdownOption :disabled="!toPay || isBlocked" :name="t('billing_block.single_pay')"
            @click="withModals(toPay, 'openManualPayment')">
            <Icon name="fa6-solid:coins" class="display-inline mr-2" /> {{ t('billing_block.single_pay') }}
          </DropdownOption>
          <DropdownOption :disabled="!toReturn || isBlocked" :name="t('billing_block.return')"
            @click="withModals(toReturn, 'openLiquidate')">
            <Icon name="fa6-solid:arrow-left" class="display-inline mr-2" /> {{ t('billing_block.return') }}
          </DropdownOption>
          <DropdownOption :disabled="!toRefactor || isBlocked" :name="t('billing_block.refactor')"
            @click="openRefactor">
            <Icon name="fa6-solid:arrows-rotate" class="display-inline mr-2" /> {{ t('billing_block.refactor') }}
          </DropdownOption>
        </OptionsDropdown>
      </div>

      <div class="grid grid-cols-2 gap-x-6 mb-4">
        <div>
          <FieldDetail :label="t('common.status')">
            <span><AtomsColorBadge v-if="settlement.status_name" :value="settlement.status_name"
                :color="settlement.status_color" /><template v-else>-</template></span>
          </FieldDetail>
          <FieldDetail :label="t('common.date')" :value="settlement.issue_date ? formatDate(settlement.issue_date) : null" />
          <FieldDetail :label="t('common.due_date')" :value="settlement.due_date ? formatDate(settlement.due_date) : null" />
          <FieldDetail :label="t('billing')" :value="settlement.billing_name" />
          <FieldDetail :label="t('contract')">
            <button v-if="settlement.contract" type="button" class="text-sky-500 underline text-start"
              @click="openSubRegion('ContractRegion', settlement.contract)">{{ settlement.contract_token }}</button>
            <span v-else>-</span>
          </FieldDetail>
        </div>
        <div>
          <FieldDetail :label="t('contract_block.holder')"
            :value="`${settlement.customer_final || ''} ${settlement.customer_token_final || ''}`" />
          <FieldDetail :label="t('contract_block.payer')" :value="settlement.payer_final" />
          <FieldDetail :label="t('address_block.address')" :value="settlement.address_final" />
          <FieldDetail :label="t('payment_types')" :value="settlement.payment_type_final" />
          <FieldDetail label="IBAN" :value="settlement.payment_iban_final" />
        </div>
      </div>

      <h2 class="font-semibold mb-1">{{ t('invoices') }}</h2>
      <ul class="divide-y border-y mb-2 text-sm">
        <li v-for="invoice in settlement.invoices" :key="invoice.id" class="flex items-center justify-between gap-3 py-1.5">
          <button type="button" class="text-sky-500 text-left" @click="openSubRegion('InvoiceRegion', invoice.id)">
            {{ invoice.serie_final || invoice.token }}
          </button>
          <span class="grow truncate">{{ invoice.company_name }}</span>
          <span class="text-slate-500">{{ t('billing_block.total_to_pay') }}:
            {{ formatMoneyWithCurrency(invoice.left_to_pay) }}</span>
          <span class="font-semibold">{{ formatMoneyWithCurrency(invoice.total_final) }}</span>
        </li>
      </ul>
      <div class="flex justify-end gap-6 text-sm mb-3">
        <span>{{ t('billing_block.total_to_pay') }}: {{ formatMoneyWithCurrency(settlement.left_to_pay) }}</span>
        <span class="font-semibold">{{ t('billing_block.total_invoice') }}:
          {{ formatMoneyWithCurrency(settlement.total_final) }}</span>
      </div>

      <AtomsTabs class="py-2">
        <li class="me-2">
          <a href="#tab_settlement_payments" :class="tabClass('payments')" @click.prevent="activeTab = 'payments'">
            <Icon name="fa6-solid:credit-card" class="display-inline mr-2" /> {{ t('billing_block.payments') }}
          </a>
        </li>
        <li class="me-2">
          <a href="#tab_settlement_lines" :class="tabClass('lines')" @click.prevent="activeTab = 'lines'">
            <Icon name="fa6-solid:tags" class="display-inline mr-2" /> {{ t('pricing_block.line_items') }}
          </a>
        </li>
      </AtomsTabs>

      <div v-for="invoice in settlement.invoices" :key="`tab-${invoice.id}`" class="mb-4">
        <h3 class="text-sm font-semibold text-slate-600">
          {{ invoice.company_name }} · {{ invoice.serie_final || invoice.token }}
        </h3>
        <InvoicePaymentDetail v-if="activeTab === 'payments'" :invoice_id="invoice.id" :reload="reload"
          :isSubRegion="isSubRegion" @show-detail="openSubRegion"
          @generate-payment-proof="(id, date) => modalsRef?.openPaymentProof(id, date)" />
        <InvoiceLineItemDetailInvoice v-else :invoice_id="invoice.id" :isSubRegion="isSubRegion"
          @show-detail="openSubRegion" />
      </div>
    </div>

    <Teleport to="body">
      <Transition enter-active-class="transition-transform duration-500 ease-out"
        leave-active-class="transition-transform duration-500 ease-in" enter-from-class="translate-x-full"
        enter-to-class="translate-x-0" leave-from-class="translate-x-0" leave-to-class="translate-x-full">
        <div v-if="subRegion" role="region" id="subregion"
          class="h-full border-l border-gray-100 text-base bg-white flex flex-col overflow-hidden shadow-2xl fixed top-0 right-0 w-[48vw]"
          :class="{
            'z-[105]': isSubRegion && !pinnedContractCoversPage,
            'z-[44]': isSubRegion && pinnedContractCoversPage,
            'z-40': !isSubRegion && pinnedContractCoversPage,
            'z-50': !isSubRegion && !pinnedContractCoversPage,
          }">
          <div id="region_nav" class="mb-3 px-3">
            <button class="px-2 py-1 text-sky-500 hover:bg-slate-200 active:bg-slate-300" @click="closeSubRegion">
              <Icon name="fa6-solid:angles-right" class="text-slate-500" />
            </button>
          </div>
          <div class="pl-10 flex-1 overflow-y-auto pb-24 pr-2">
            <InvoiceRegion v-if="subRegion === 'InvoiceRegion'" :id="subRegionId" :isSubRegion="true"
              @changed="changed()" />
            <PaymentRegion v-else-if="subRegion === 'PaymentRegion'" :id="subRegionId" :isSubRegion="true"
              @changed="changed()" @close="closeSubRegion" />
            <ContractRegion v-else-if="subRegion === 'ContractRegion'" :id="subRegionId" :isSubRegion="true" />
            <AddInvoiceBudget :object_id="refactorInvoice.contract.id" v-else-if="subRegion === 'Refactor'"
              :in_invoice="refactorInvoice" :service="$ContractApiService" entity="contract" :persons="contractPersons"
              :isSubRegion="true" :isSubSubRegion="true" :reset="true" @change="onRefactored" @close="closeSubRegion" />
            <PersonBankSelect v-else-if="subRegion === 'PersonBankSelect'"
              :title="`${t('common.select')} ${t('common.iban')}`" :persons="persons"
              @selected-item="onPersonBankSelected" />
          </div>
        </div>
      </Transition>
    </Teleport>
  </div>
</template>
