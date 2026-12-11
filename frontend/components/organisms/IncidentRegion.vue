<script setup>
import { useRouter } from 'vue-router';
import H1Region from '~/components/atoms/H1Region.vue';
import OptionsDropdown from '~/components/molecules/OptionsDropdown.vue';
import DropdownOption from '~/components/atoms/DropdownOption.vue';
import ContractRegion from './ContractRegion.vue';
import IncidentDetail from '../molecules/IncidentDetail.vue';
import InvoiceRegion from './InvoiceRegion.vue';
import IncidentEdit from '../molecules/IncidentEdit.vue';
import ChangeStatus from '../molecules/ChangeStatus.vue';
import CalendarTaskList from '../molecules/CalendarTaskList.vue';
import CalendarTaskEdit from '../molecules/CalendarTaskEdit.vue';
import IncidentReportMiniDetail from '../molecules/IncidentReportMiniDetail.vue';
import IncidentReportEdit from '../molecules/IncidentReportEdit.vue';
import OrderEdit from './OrderEdit.vue';
import OrderMiniDetail from '../molecules/OrderMiniDetail.vue';
import OrderRegion from './OrderRegion.vue';
import CommitmentDepositRegion from './CommitmentDepositRegion.vue';
import SupplyPointRegion from './SupplyPointRegion.vue';
import ClusterRegion from './ClusterRegion.vue';
import SupplyCutRegion from './SupplyCutRegion.vue';
import IncidentCallEdit from '../molecules/IncidentCallEdit.vue';
import IncidentSacAction from '../molecules/IncidentSacAction.vue';
import IncidentTimeline from '../molecules/IncidentTimeline.vue';
import CommunicationMiniDetail from '../molecules/CommunicationMiniDetail.vue';
import CommunicationRegion from './CommunicationRegion.vue';
import { formatDateTime } from '~/utils/date';
import AppLoading from '~/components/atoms/AppLoading.vue';
import { useToast } from 'vue-toastification';
import { usePermissions } from '~/middleware/permission';

const { t } = useI18n();
const toast = useToast();
const { permissions, loading } = usePermissions();
const props = defineProps({
  id: Number, // ID de l'element
  isSubRegion: false,
  isSubRegionOpen: Boolean
});

const emit = defineEmits(['show-subregion', 'changed', 'close-subregion']);

const router = useRouter();
const { $IncidentApiService, $ConfigProjectApiService, $CommunicationApiService } = useNuxtApp();
const pending = ref(true);
const error = ref(null);
const data = ref(null);
const activeTab = ref('tasks');
const objectPermissions = ref(null);
const observationNumber = ref(0)
const reportNumber = ref(0)
const logNumber = ref(0)
const orderNumber = ref(0)
const callNumber = ref(0)
const communicationNumber = ref(0)
const communicationReload = ref(false)
const communicationPermissions = ref(null)
const callReload = ref(false)
const timelineNumber = ref(0)
const timelineReload = ref(false)
// Mateix valor per defecte que el backend si la configuració no existeix
const incidentStatusClosedToken = ref('2')

const SubRegion = ref(props.isSubRegionOpen);
const showRegionDetailComponent = ref(null);
const regionDetailId = ref(null);

const updateObservationCount = (num) => {
  observationNumber.value = num;
}

const updateReportCount = (num) => {
  reportNumber.value = num;
}

const updateLogCount = (num) => {
  logNumber.value = num;
}

const updateOrderCount = (num) => {
  orderNumber.value = num;
}

const updateCallCount = (num) => {
  callNumber.value = num;
}

const updateCommunicationCount = (num) => {
  communicationNumber.value = num;
}

// Reaprofita l'assistent de comunicacions: hi arriba amb la incidència (i el contracte, si en té)
// perquè la comunicació quedi vinculada i en tornar es vegi a la pestanya de comunicacions.
const newCommunication = () => {
  const query = { incident_id: props.id };
  if (data.value?.contract?.id) query.contract_id = data.value.contract.id;
  return navigateTo({ path: '/communication/communications/add', query });
}

const deleteIncident = async () => {
  if (!confirm(t('incident_block.confirm_delete'))) return;
  try {
    await $IncidentApiService.deleteItem(props.id);
    toast.success(t('incident_block.deleted'));
    emit('changed');
    emit('close-subregion');
  } catch (err) {
    console.error('Error esborrant la incidència:', err);
  }
}

// Plantilla de resolució del tipus amb les variables substituïdes (la resposta motivada la revisa l'agent)
const resolutionDefault = computed(() => {
  const template = data.value?.type?.resolution_template;
  if (!template) return '';
  const cut = data.value.supply_cut;
  const values = {
    referencia: data.value.token || '',
    titol: data.value.name || '',
    data: data.value.created_at ? formatDateTime(data.value.created_at) : '',
    data_limit: data.value.due_at ? formatDateTime(data.value.due_at) : '',
    tall_causa: cut?.cause_name || '',
    tall_previsio: cut?.date_end ? formatDateTime(cut.date_end) : '',
  };
  return Object.entries(values).reduce((text, [key, value]) => text.replaceAll(`{${key}}`, value), template);
});

// Primer pas: genera el justificant (es pot revisar abans d'enviar-lo)
const generateReceipt = async () => {
  try {
    await $IncidentApiService.generateReceipt(props.id);
    toast.success(t('incident_block.receipt_only_generated'));
    await refresh(false);
  } catch (err) {
    console.error('Error generant el justificant:', err);
  }
}

// Segon pas: enviament per correu, amb confirmació de l'adreça
const sendReceipt = async () => {
  if (!data.value?.receipt_email) {
    toast.warning(t('incident_block.no_receipt_email'));
    return;
  }
  if (!confirm(t('incident_block.confirm_send_receipt', { email: data.value.receipt_email }))) return;
  try {
    const result = await $IncidentApiService.sendReceipt(props.id);
    if (result.email_error) {
      toast.warning(t('incident_block.receipt_email_error'));
    } else if (!result.sent) {
      toast.warning(t('incident_block.no_receipt_email'));
    } else {
      toast.success(t('incident_block.receipt_sent'));
    }
    await refresh(false);
  } catch (err) {
    console.error('Error enviant el justificant:', err);
    // L'error del servidor ja surt com a avís; sense resposta no se sap si s'ha generat i es recarrega
    if (!err?.response?.status) {
      toast.warning(t('incident_block.receipt_unknown'));
      await refresh(false);
    }
  }
}

// La trucada pot omplir la primera resposta i crear una tasca: es recarreguen les dades i la cronologia
const onCallChanged = async () => {
  callReload.value = !callReload.value;
  await refresh();
}

watch(() => props.isSubRegionOpen, (newValue) => {
  SubRegion.value = newValue;
});

const getPermissions = async () => {
  error.value = null;
  try {
    const data = await $IncidentApiService.getPermissions();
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
  const requestedId = props.id;
  try {
    const result = await $IncidentApiService.getDetail(requestedId);
    // Una resposta d'una incidència anterior no ha de substituir la que s'està veient
    if (requestedId !== props.id) return;
    data.value = result;
  } catch (err) {
    if (requestedId === props.id) error.value = err;
  } finally {
    if (requestedId === props.id) pending.value = false;
  }
}

const newOrder = (order) => {
  //?
}

const closeSubRegion = function () {
  SubRegion.value = false;
  showRegionDetailComponent.value = null;
  emit('show-subregion', false);
}
const showSubRegion = function () {
  SubRegion.value = true;
  emit('show-subregion', true);
}

const showDetail = async function (component, id) {
  await closeSubRegion()
  showRegionDetailComponent.value = component
  regionDetailId.value = id;
  showSubRegion();
}

const refresh = async (close = true) => {
  await getData()
  timelineReload.value = !timelineReload.value
  if (close) closeSubRegion()
  emit('changed')
}

const onOrderChanged = () => {
  closeSubRegion();
  return refresh(false);
}

const setActiveTab = (tab) => {
  activeTab.value = tab;
}

watch(() => props.id, () => {
  if (!objectPermissions.value?.can_view) {
    emit('close-subregion');
    return
  }
  getData();
});

onMounted(async () => {
  $ConfigProjectApiService.get('incident_status_closed_token').then(token => {
    incidentStatusClosedToken.value = token || '2';
  }).catch(() => {
    incidentStatusClosedToken.value = '2';
  });
  await getPermissions();
  $CommunicationApiService.getPermissions().then(result => {
    communicationPermissions.value = result;
  }).catch(() => {
    communicationPermissions.value = null;
  });
  if (objectPermissions.value?.can_view) {
    getData();
  } else {
    toast.error(t('common.no_permissions'));
    emit('close-subregion');
  }
});
</script>

<template>
  <div class="region__content h-full">
    <div v-if="pending || loading" class="h-full min-h-[400px]">
      <AppLoading :text="$t('common.loading')" />
    </div>
    <div v-else-if="error">
      <p>Error: {{ error.message }}</p>
      <p><button @click="getData" class="underline text-sky-500 hover:no-underline">
        {{ $t('common.load_again') }}</button></p>
    </div>
    <div v-else-if="objectPermissions?.can_view" class="pr-2 relative pb-24 transition-all duration-500 ease"
      :class="{ 'h-full overflow-y-auto': !isSubRegion, 'mr-[48vw]': SubRegion }">
      <div class="flex justify-between relative mb-3">
        <H1Region class="mb-3">{{ $t('incident') }}</H1Region>
        <OptionsDropdown v-if="objectPermissions?.can_change || objectPermissions?.can_delete" id="FraudRegionOptions">
          <template v-if="objectPermissions?.can_change">
          <DropdownOption :name="`${t('common.modify')}`" @click="showDetail('IncidentEdit', props.id)">
            <Icon name="fa6-solid:pencil" class="display-inline mr-2" /> {{ t('common.modify') }}
          </DropdownOption>
          <DropdownOption :name="`${t('common.change')} ${t('common.status')}`" @click="showDetail('StatusChange', props.id)">
            <Icon name="fa6-solid:arrows-rotate" class="display-inline mr-2" /> {{ t('common.change') }} {{ t('common.status') }}
          </DropdownOption>
          <DropdownOption :name="`${t('common.add')} ${t('dashboard.task')}`" @click="showDetail('CalendarTaskEdit', null)">
            <Icon name="fa6-solid:calendar" class="display-inline mr-2" /> {{ t('common.add') }} {{ t('dashboard.task') }}
          </DropdownOption>
          <DropdownOption :name="`${t('common.add')} ${t('common.report_detail')}`" @click="showDetail('IncidentReportEdit', null)">
            <Icon name="fa6-solid:paperclip" class="display-inline mr-2" /> {{ t('common.add') }} {{ t('common.report_detail') }}
          </DropdownOption>
          <DropdownOption v-if="data.contract || data.order_incident" :name="`${t('common.add')} ${t('common.work_order')}`" @click="showDetail('OrderEdit', props.id)">
            <Icon name="fa6-solid:screwdriver-wrench" class="display-inline mr-2" /> {{ t('common.add') }} {{ t('common.work_order') }}
          </DropdownOption>
          <DropdownOption v-if="data.contract" :name="t('incident_block.new_call')" @click="showDetail('IncidentCallEdit', props.id)">
            <Icon name="fa6-solid:phone" class="display-inline mr-2" /> {{ t('incident_block.new_call') }}
          </DropdownOption>
          <DropdownOption v-if="communicationPermissions?.can_add" :name="t('incident_block.new_comm')" @click="newCommunication">
            <Icon name="fa6-solid:envelope" class="display-inline mr-2" /> {{ t('incident_block.new_comm') }}
          </DropdownOption>
          <DropdownOption :name="t('incident_block.register_interaction')" @click="showDetail('IncidentSacAction', 'interaction')">
            <Icon name="fa6-solid:comment-dots" class="display-inline mr-2" /> {{ t('incident_block.register_interaction') }}
          </DropdownOption>
          <DropdownOption :name="data.resolution ? t('incident_block.edit_resolution') : t('incident_block.write_resolution')" @click="showDetail('IncidentSacAction', 'resolution')">
            <Icon name="fa6-solid:circle-check" class="display-inline mr-2" /> {{ data.resolution ? t('incident_block.edit_resolution') : t('incident_block.write_resolution') }}
          </DropdownOption>
          <DropdownOption v-if="data.type?.is_customer_service && (data.resolved_at || data.closed_at)" :name="t('incident_block.rate')" @click="showDetail('IncidentSacAction', 'rating')">
            <Icon name="fa6-solid:star" class="display-inline mr-2" /> {{ t('incident_block.rate') }}
          </DropdownOption>
          <DropdownOption :name="t('incident_block.generate_receipt')" @click="generateReceipt">
            <Icon name="fa6-solid:file-pdf" class="display-inline mr-2" /> {{ t('incident_block.generate_receipt') }}
          </DropdownOption>
          <DropdownOption v-if="data.receipt_document" :name="t('incident_block.send_receipt_email')" @click="sendReceipt">
            <Icon name="fa6-solid:paper-plane" class="display-inline mr-2" /> {{ t('incident_block.send_receipt_email') }}
          </DropdownOption>
          </template>
          <DropdownOption v-if="objectPermissions?.can_delete" :name="t('incident_block.delete')" @click="deleteIncident">
            <Icon name="fa6-solid:trash-can" class="display-inline mr-2" /> {{ t('incident_block.delete') }}
          </DropdownOption>
        </OptionsDropdown>
      </div>

      <div v-if="data" id="item_data" :data-rel=id>
        <IncidentDetail :id="props.id" :data="data" @show-detail="showDetail" :isSubRegion="isSubRegion" />
      </div>

      <AtomsTabs>

        <li class="me-2">
          <a href="#tab_tasks" @click.prevent="setActiveTab('tasks')"
            :class="{ 'text-sky-600 border-sky-600': activeTab === 'tasks', 'hover:text-gray-600 hover:border-gray-300': activeTab !== 'tasks' }"
            aria-current="page">
            <Icon name="fa6-solid:calendar-check" class="display-inline mr-2" />
            {{ $t('dashboard.tasks') }} ({{ data.tasks?.length || 0 }})
          </a>
        </li>

        <li class="me-2">
          <a href="#tab_reports" @click.prevent="setActiveTab('reports')"
            :class="{ 'text-sky-600 border-sky-600': activeTab === 'reports', 'hover:text-gray-600 hover:border-gray-300': activeTab !== 'reports' }"
            aria-current="page">
            <Icon name="fa6-solid:newspaper" class="display-inline mr-2" />
            {{ $t('common.reports') }} ({{ reportNumber }})
          </a>
        </li>
        <li v-if="(data.contract || data.order_incident) && permissions?.permissions?.view_order" class="me-2">
          <a href="#tab_orders" @click.prevent="setActiveTab('orders')"
            :class="{ 'text-sky-600 border-sky-600': activeTab === 'orders', 'hover:text-gray-600 hover:border-gray-300': activeTab !== 'orders' }"
            aria-current="page">
            <Icon name="fa6-solid:screwdriver-wrench" class="display-inline mr-2" />
            {{ $t('work_orders') }} ({{ orderNumber || 0 }})
          </a>
        </li>

        <li class="me-2">
          <a href="#tab_calls" @click.prevent="setActiveTab('calls')"
            :class="{ 'text-sky-600 border-sky-600': activeTab === 'calls', 'hover:text-gray-600 hover:border-gray-300': activeTab !== 'calls' }">
            <Icon name="fa6-solid:phone" class="display-inline mr-2" />
            {{ $t('incident_block.calls') }} ({{ callNumber }})
          </a>
        </li>

        <li v-if="communicationPermissions?.can_view" class="me-2">
          <a href="#tab_communications" @click.prevent="setActiveTab('communications')"
            :class="{ 'text-sky-600 border-sky-600': activeTab === 'communications', 'hover:text-gray-600 hover:border-gray-300': activeTab !== 'communications' }">
            <Icon name="fa6-solid:envelope" class="display-inline mr-2" /> {{ $t('incident_block.comms') }} ({{ communicationNumber }})
          </a>
        </li>

        <li class="me-2">
          <a href="#tab_observations" @click.prevent="setActiveTab('observations')"
            :class="{ 'text-sky-600 border-sky-600': activeTab === 'observations', 'hover:text-gray-600 hover:border-gray-300': activeTab !== 'observations' }"
            aria-current="page">
            <Icon name="fa6-solid:note-sticky" class="display-inline mr-2" /> {{ $t('common.observations') }} ({{
              observationNumber }})
          </a>
        </li>

        <li class="me-2">
          <a href="#tab_timeline" @click.prevent="setActiveTab('timeline')"
            :class="{ 'text-sky-600 border-sky-600': activeTab === 'timeline', 'hover:text-gray-600 hover:border-gray-300': activeTab !== 'timeline' }">
            <Icon name="fa6-solid:timeline" class="display-inline mr-2" /> {{ $t('incident_block.timeline') }} ({{ timelineNumber }})
          </a>
        </li>

        <li class="me-2">
          <a href="#tab_log" @click.prevent="setActiveTab('log')"
            :class="{ 'text-sky-600 border-sky-600': activeTab === 'log', 'hover:text-gray-600 hover:border-gray-300': activeTab !== 'log' }">
            <Icon name="fa6-solid:list" class="display-inline mr-2" /> {{ $t('common.history') }} ({{ logNumber }})
          </a>
        </li>

      </AtomsTabs>

      <section v-show="activeTab === 'observations'" role="tabpanel" id="tab_observations" class="bg-white antialiased">
        <MoleculesObservationList v-if="data" @update:observation-count="updateObservationCount"
          parent_entity="incident" url_entity="incident" :id="props.id" module="notification">
        </MoleculesObservationList>
      </section>

      <section v-show="activeTab === 'tasks'" role="tabpanel" id="tab_tasks" class="bg-white antialiased">
        <CalendarTaskList :id="props.id" :data="data?.tasks" @show-detail="showDetail" />
      </section>

      <section v-show="activeTab === 'reports'" role="tabpanel" id="tab_reports" class="bg-white antialiased">
        <IncidentReportMiniDetail v-if="data" @show-detail="showDetail" :id="props.id" :canDelete="!!objectPermissions?.can_delete" @update:count="updateReportCount" />
      </section>

      <section v-if="permissions?.permissions?.view_order" v-show="activeTab === 'orders'" role="tabpanel" id="tab_orders" class="bg-white antialiased">
        <OrderMiniDetail v-if="data" @show-detail="showDetail" :incident_id="props.id" 
        @update:count="updateOrderCount" :isSubRegion="isSubRegion" />
      </section>

      <section v-show="activeTab === 'calls'" role="tabpanel" id="tab_calls" class="bg-white antialiased">
        <MoleculesCallRegisterList v-if="data" :incident_id="props.id" :reload="callReload"
          @update:count="updateCallCount" :incident="data" :contract="data.contract" />
      </section>

      <section v-if="communicationPermissions?.can_view" v-show="activeTab === 'communications'" role="tabpanel" id="tab_communications" class="bg-white antialiased">
        <div v-if="objectPermissions?.can_change && communicationPermissions?.can_add" class="flex justify-end mt-2 mb-2">
          <button type="button" @click="newCommunication" class="button-primary !px-2.5 !py-1 text-xs">
            <Icon name="fa6-solid:envelope" />
            <span class="ml-1">{{ t('incident_block.new_comm') }}</span>
          </button>
        </div>
        <CommunicationMiniDetail v-if="data" :incident_id="props.id" :reload="communicationReload"
          :isSubRegion="isSubRegion" :exportable="false" max_height="40vh"
          @update:count="updateCommunicationCount" @show-detail="showDetail" />
      </section>

      <section v-show="activeTab === 'timeline'" role="tabpanel" id="tab_timeline" class="bg-white antialiased">
        <IncidentTimeline v-if="data" :id="props.id" :reload="timelineReload" @update:count="(num) => timelineNumber = num" />
      </section>

      <section v-show="activeTab === 'log'" role="tabpanel" id="tab_log" class="bg-white antialiased">
        <MoleculesLogList v-if="data" entity="incident-status" parent_entity="incident" :id="props.id"
          @update:count="updateLogCount" :service="$LoggerApiService">
        </MoleculesLogList>
      </section>

    </div><!-- end if pending -->

    <div v-if="SubRegion == true" role="region" id="subregion"
      class="h-full border-l border-gray-100 transition-all duration-500 ease text-base bg-white flex flex-col overflow-hidden fixed top-0 right-0 w-[48vw] z-50"
      :class="{
        'translate-x-0': SubRegion,
        'translate-x-full': !SubRegion,
      }">
      <div id="region_nav" class="mb-3 px-3">
        <button @click="closeSubRegion()" class="px-2 py-1 text-sky-500 hover:bg-slate-200 active:bg-slate-300">
          <Icon name="fa6-solid:angles-right" class="text-slate-500" />
        </button>
      </div>
      <div class="pl-10 flex-1 overflow-y-auto pb-24 pr-2">
        <ContractRegion v-if="showRegionDetailComponent === 'ContractRegion'" :id="regionDetailId"
          :isSubRegion="true" />
        <InvoiceRegion v-if="showRegionDetailComponent === 'InvoiceRegion'" :id="regionDetailId" :isSubRegion="true" @update-id="(newId) => regionDetailId = newId" />
        <IncidentEdit v-if="showRegionDetailComponent === 'IncidentEdit'" :id="regionDetailId" :isSubRegion="true"
          @change="refresh" />
        <ChangeStatus v-if="showRegionDetailComponent === 'StatusChange'" parent_entity="incident" :id="props.id"
          :status="data.status?.id" module="notification" @changed="refresh" entity="incident"
          :reasonToken="incidentStatusClosedToken" reasonLabel="incident_block.resolution" :reasonRequired="true"
          :reasonDefault="resolutionDefault" :allowedTokens="data.status?.allowed_next_tokens || []" />
        <CalendarTaskEdit v-if="showRegionDetailComponent === 'CalendarTaskEdit'" :id="regionDetailId" default_now
          :object_id="props.id" :object_service="$IncidentApiService" @change="refresh" />
        <IncidentReportEdit v-if="showRegionDetailComponent === 'IncidentReportEdit'" :id="regionDetailId"
          :incident_id="props.id" @changed="refresh" />
        <OrderEdit v-if="showRegionDetailComponent === 'OrderEdit'" :isSubRegion="true" :incident_id="props.id"
          :contract_id="data.contract?.id" @changed="onOrderChanged" />
        <OrderRegion v-if="showRegionDetailComponent === 'OrderRegion'" :id="regionDetailId" :isSubRegion="true"
          @changed="refresh" />
        <CommitmentDepositRegion v-if="showRegionDetailComponent === 'CommitmentDepositRegion'" :id="regionDetailId"
          :isSubRegion="true" @changed="refresh" />
        <SupplyPointRegion v-if="showRegionDetailComponent === 'SupplyPointRegion'" :id="parseInt(regionDetailId)"
          :isSubRegion="true" />
        <ClusterRegion v-if="showRegionDetailComponent === 'ClusterRegion'" :id="parseInt(regionDetailId)"
          :isSubRegion="true" />
        <SupplyCutRegion v-if="showRegionDetailComponent === 'SupplyCutRegion'" :id="parseInt(regionDetailId)" />
        <CommunicationRegion v-if="showRegionDetailComponent === 'CommunicationRegion'" :id="regionDetailId"
          :isSubRegion="true" @changed="communicationReload = !communicationReload; timelineReload = !timelineReload" />
        <IncidentCallEdit v-if="showRegionDetailComponent === 'IncidentCallEdit'" :incident="data"
          @changed="onCallChanged" />
        <IncidentSacAction v-if="showRegionDetailComponent === 'IncidentSacAction'" :key="`${data.id}-${regionDetailId}`"
          :incident="data" :mode="regionDetailId" @changed="refresh" />
      </div>
    </div>
  </div>
</template>
