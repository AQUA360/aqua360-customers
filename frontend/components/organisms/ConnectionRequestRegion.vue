<script setup>
import { ref, watch, computed } from 'vue';
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import H1Region from '~/components/atoms/H1Region.vue';
import ButtonAcceptarRegion from '~/components/atoms/ButtonAcceptarRegion.vue';
import FieldDetail from '~/components/atoms/FieldDetail.vue';
import OptionsDropdown from '~/components/molecules/OptionsDropdown.vue';
import DropdownOption from '~/components/atoms/DropdownOption.vue';
import ChangeStatus from '~/components/molecules/ChangeStatus.vue';
import AddInvoiceBudget from '~/components/molecules/AddInvoiceBudget.vue';
import OrderMiniDetail from '~/components/molecules/OrderMiniDetail.vue';
import ConnectionInvoicesTab from '~/components/molecules/ConnectionInvoicesTab.vue';
import ConnectionRequestDetail from '~/components/molecules/ConnectionRequestDetail.vue';
import ConnectionRequestDocumentsData from '~/components/molecules/ConnectionRequestDocumentsData.vue';
import OrderRegion from '~/components/organisms/OrderRegion.vue';
import InvoiceRegion from './InvoiceRegion.vue';
import { useToast } from 'vue-toastification';
import { usePermissions } from '~/middleware/permission';

const { t } = useI18n();
const toast = useToast();
const { permissions, loading } = usePermissions();

const props = defineProps({
  id: Number, // ID de l'element
  isSubRegion: { type: Boolean, default: false },
  // Només des del llistat de sol·licituds: dins d'un altre panell (ordre, escomesa, factura) no té sentit.
  allowDelete: { type: Boolean, default: false },
});

const emit = defineEmits(['accept', 'show-subregion', 'changed', 'close-subregion']);

const router = useRouter();
const { $ConnectionRequestApiService, $ConfiglistApiService, $LoggerApiService } = useNuxtApp();
const pending = ref(true);
const error = ref(null);
const data = ref(null);
const activeTab = ref('observations');
const observationNumber = ref(0)
const logNumber = ref(0)
const ordersNumber = ref(0)
const invoicesNumber = ref(0)
const documentNumber = ref(0)

const objectPermissions = ref(null);
const editingChangeStatus = ref(false);
const SubRegion = ref(false);
const statuses = ref([]);
const reload = ref(false);

const updateObservationCount = (num) => {
  observationNumber.value = num;
}

const updateLogCount = (num) => {
  logNumber.value = num;
}

const updateOrdersCount = (num) => {
  ordersNumber.value = num;
}

const updateDocuments = (files) => {
  documentNumber.value = (files || []).length;
}

const fetchConfigData = async (entity, targetArray) => {
  try {
    const data = await $ConfiglistApiService.getAll('service/' + entity);
    targetArray.value = data.results;
  } catch (error) {
    console.error(`Error fetching ${entity}:`, error);
  }
}

const getPermissions = async () => {
  error.value = null;
  try {
    const data = await $ConnectionRequestApiService.getPermissions();
    objectPermissions.value = data;
  } catch (err) {
    error.value = err;
  }
}

const getData = async () => {
  if (!objectPermissions.value?.can_view) {
    emit('close-subregion');
    return
  }
  pending.value = true;
  error.value = null;
  try {

    // agafem la llista d'statuses
    ({ results: statuses.value } = await $ConfiglistApiService.getAll('service/connection-request-status'));

    // agafem els valors de l'entitat
    const result = await $ConnectionRequestApiService.getDetail(props.id);

    data.value = result;
    updateDocuments(result.documentation_files);

  } catch (err) {
    error.value = err;
  } finally {
    pending.value = false;
  }
}

watch(() => props.id, () => {
  if (!objectPermissions.value?.can_view) {
    emit('close-subregion');
    return
  }
  getData();
});

const setActiveTab = (tab) => {
  activeTab.value = tab;
}

onMounted(async () => {
  await getPermissions();
  if (objectPermissions.value?.can_view) {
    await getData();
  } else {
    toast.error(t('common.no_permissions'));
    emit('close-subregion');
  }
});

const closeSubRegion = function () {
  SubRegion.value = false;
  regionDetailId.value = null;
  emit('show-subregion', false);
  emit('changed');
}
const showSubRegion = function () {
  SubRegion.value = true;
  emit('show-subregion', true);
}

// subregions details

const showRegionDetailComponent = ref(null);
const regionDetailId = ref(null);

const showDetail = function (component, id) {
  showRegionDetailComponent.value = component;
  regionDetailId.value = id;
  showSubRegion();
}

const handleStatusChanged = (close) => {
  if (close) {
    closeSubRegion();
  }
  getData();
  reload.value = !reload.value;
  emit('changed');
}

const handleClickChangeStatus = () => {
  showSubRegion();
  editingChangeStatus.value = true;
}

// Només es pot eliminar en esborrany o pendent (el servidor també ho comprova).
const DELETABLE_STATUS_TOKENS = ['draft', 'pending'];
const canDelete = computed(() =>
  props.allowDelete && objectPermissions.value?.can_delete && DELETABLE_STATUS_TOKENS.includes(data.value?.status?.token)
);

const remove = async () => {
  if (!confirm(t('confirmation_text_block.confirm_delete'))) return;
  try {
    const deletedId = props.id;
    await $ConnectionRequestApiService.remove(deletedId);
    toast.success(t('common.deleted_successfully'));
    emit('changed');
    // Si mentrestant s'ha obert una altra sol·licitud, no se li tanca el panell.
    if (props.id === deletedId) emit('close-subregion');
  } catch (err) {
    const code = err?.response?._data?.error;
    const messages = {
      not_deletable_status: 'service_block.connection_request_form.delete_not_allowed_status',
      has_related_records: 'service_block.connection_request_form.delete_has_related_records',
    };
    toast.error(t(messages[code] || 'common.delete_failed'));
  }
}

const handleClickModify = () => {
  router.push(`/service/connection-requests/edit/${props.id}`);
}

const newOrder = () => {
  return navigateTo({
    path: '/order/orders/add',
    query: { connection_request_id: props.id }
  })
}

</script>

<template>
  <div class="region__content h-full">
    <div v-if="pending || loading">
      <p>{{ $t('common.loading') }}...</p>
    </div>
    <div v-else-if="error">
      <p>Error: {{ error.message }}</p>
      <p><button @click="getData" class="underline text-sky-500 hover:no-underline">{{ $t('common.load_again')
      }}</button></p>
    </div>
    <div v-else-if="objectPermissions?.can_view" class="pr-2 relative pb-24 transition-all duration-500 ease"
      :class="{ 'h-full overflow-y-auto': !isSubRegion, 'mr-[48vw]': SubRegion }">
      <div class="flex justify-between">
        <H1Region class="mb-3">{{ $t('connection_request') }}</H1Region>
        <div class="relative" v-if="objectPermissions.can_change || canDelete">
          <OptionsDropdown id="ConnectionRequestRegionOptions">
            <template v-if="objectPermissions.can_change">
              <DropdownOption :name="`${t('common.modify')} ${t('connection_request')}`" 
              @click="handleClickModify"></DropdownOption>
              <DropdownOption :name="`${t('common.change')} ${t('common.status')}`" @click="handleClickChangeStatus"></DropdownOption>
              <DropdownOption :name="t('order_block.new_order')" @click="newOrder"></DropdownOption>
            </template>
            <DropdownOption v-if="canDelete" :name="t('common.delete')" @click="remove"></DropdownOption>
          </OptionsDropdown>
        </div>
      </div>

      <AtomsStatusesNav :statuses="statuses" :active="data.status" class="my-3 mb-6" />

      <ConnectionRequestDetail :id="props.id" @clickChangeStatus="handleClickChangeStatus" 
      @show-detail="showDetail" :isRegion="true" :canChange="objectPermissions?.can_change" :reload="reload" />

      <AtomsTabs>
        <li class="me-2">
          <a href="#tab_observations" @click.prevent="setActiveTab('observations')"
            :class="{ 'text-sky-600 border-sky-600': activeTab === 'observations', 'hover:text-gray-600 hover:border-gray-300': activeTab !== 'observations' }">
            <Icon name="fa6-solid:note-sticky" class="display-inline mr-2" /> {{ $t("common.observations") }} ({{
              observationNumber }})
          </a>
        </li>
        <li class="me-2">
          <a href="#tab_log" @click.prevent="setActiveTab('log')"
            :class="{ 'text-sky-600 border-sky-600': activeTab === 'log', 'hover:text-gray-600 hover:border-gray-300': activeTab !== 'log' }">
            <Icon name="fa6-solid:note-sticky" class="display-inline mr-2" /> {{ $t("common.history") }} ({{ logNumber }})
          </a>
        </li>
        <li class="me-2">
          <a href="#tab_orders" @click.prevent="setActiveTab('orders')"
            :class="{ 'text-sky-600 border-sky-600': activeTab === 'orders', 'hover:text-gray-600 hover:border-gray-300': activeTab !== 'orders' }">
            <Icon name="fa6-solid:screwdriver-wrench" class="display-inline mr-2" /> 
            {{ $t("work_orders") }} ({{ ordersNumber }})
          </a>
        </li>
        <li class="me-2">
          <a href="#tab_invoices" @click.prevent="setActiveTab('invoices')"
            :class="{ 'text-sky-600 border-sky-600': activeTab === 'invoices', 'hover:text-gray-600 hover:border-gray-300': activeTab !== 'invoices' }">
            <Icon name="fa6-solid:file-invoice" class="display-inline mr-2" /> {{ $t("invoices") }} ({{ invoicesNumber }})
          </a>
        </li>
        <li class="me-2">
          <a href="#tab_documents" @click.prevent="setActiveTab('documents')"
            :class="{ 'text-sky-600 border-sky-600': activeTab === 'documents', 'hover:text-gray-600 hover:border-gray-300': activeTab !== 'documents' }">
            <Icon name="fa6-solid:file" class="display-inline mr-2" /> {{ $t("common.docs") }} ({{ documentNumber }})
          </a>
        </li>
      </AtomsTabs>
      <div id="cluster_tabpanels">
        <section v-show="activeTab === 'observations'" role="tabpanel" id="tab_observations"
          class="bg-white antialiased">
          <MoleculesObservationList v-if="data" @update:observation-count="updateObservationCount"
            parent_entity="connection_request" url_entity="connection-request" :id="props.id" module="service">
          </MoleculesObservationList>
        </section>
        <section v-show="activeTab === 'log'" role="tabpanel" id="tab_log" class="bg-white antialiased">
          <MoleculesLogList v-if="data" entity="connection-request-status" parent_entity="connection_request"
            :id="props.id" @update:count="updateLogCount" :service="$LoggerApiService">
          </MoleculesLogList>
        </section>
        <section v-show="activeTab === 'orders'" role="tabpanel" id="tab_orders" class="bg-white antialiased">
          <div v-if="objectPermissions?.can_change" class="flex justify-end mt-2 mb-4">
            <button @click="newOrder" class="button-primary !px-2.5 !py-1 text-xs">
              <Icon name="fa6-solid:clipboard-list" />
              <span class="ml-1">{{ t('order_block.new_order') }}</span>
            </button>
          </div>
          <OrderMiniDetail :connection_request_id="props.id" @show-detail="showDetail" @update:count="updateOrdersCount"
            :isSubRegion="isSubRegion" />
        </section>
        <section v-show="activeTab === 'invoices'" role="tabpanel" id="tab_invoices" class="bg-white antialiased">
          <ConnectionInvoicesTab v-if="data" :connectionRequestId="props.id" :reload="reload" :isSubRegion="isSubRegion"
            @show-detail="showDetail" @update:count="invoicesNumber = $event" />
        </section>
        <section v-show="activeTab === 'documents'" role="tabpanel" id="tab_documents" class="bg-white antialiased pt-2">
          <ConnectionRequestDocumentsData v-if="data" :request="data" :readonly="!objectPermissions?.can_change"
            @update-files="updateDocuments" />
        </section>
      </div>
    </div><!-- end if pending -->


    <div v-if="SubRegion == true" role="region" id="subregion"
      class="h-full border-l border-gray-100 transition-all duration-500 ease text-base bg-white flex flex-col overflow-hidden fixed top-0 right-0 w-[48vw] z-50"
      :class="{ 'translate-x-0': SubRegion, 'translate-x-full': !SubRegion }">
      <div id="region_nav" class="mb-3 px-3">
        <button @click="closeSubRegion()" class="px-2 py-1 text-sky-500 hover:bg-slate-200 active:bg-slate-300">
          <Icon name="fa6-solid:angles-right" class="text-slate-500" />
        </button>
      </div>
      <div class="pl-10 flex-1 overflow-y-auto pb-24 pr-2">
        <ChangeStatus v-if="editingChangeStatus" entity="connection-request" parent_entity="connection_request"
          :id="props.id" :status="data.status?.id" module="service" @changed="handleStatusChanged" />
        <OrderRegion v-if="showRegionDetailComponent == 'OrderRegion'" :id="regionDetailId" :isSubRegion="true" />
        <AddInvoiceBudget v-if="showRegionDetailComponent == 'AddInvoiceContract'" :object_id="data.id"
          :service="$ConnectionRequestApiService" :entity="'connection_request'" :company="data.company"
          :persons="[data.person]" @change="handleStatusChanged" :isSubRegion="true" />
        <InvoiceRegion v-if="showRegionDetailComponent == 'InvoiceRegion' || showRegionDetailComponent == 'InvoiceView'" :id="regionDetailId" :isSubRegion="true" />
      </div>
    </div>

  </div>
</template>
