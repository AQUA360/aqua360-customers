<script setup>
import { useToast } from 'vue-toastification';
import { formatDate } from '~/utils/date';
import OrderRegion from './OrderRegion.vue';
import ContractRegion from './ContractRegion.vue';

const props = defineProps({
  request: Object,
  orderType: String,
  isSubRegionOpen: Boolean
});

const { t } = useI18n();
const toast = useToast();
const emit = defineEmits(['close', 'show-subregion']);
const { $ClaimRequestApiService } = useNuxtApp();

const SubRegion = ref(props.isSubRegionOpen);
const showRegionDetailComponent = ref(null);
const regionDetailId = ref(null);

const loading = ref(false);
const orders = ref([]);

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

// Carregar les ordres associades a la reclamació
const loadOrders = async () => {
  loading.value = true;
  try {
    const response = await $ClaimRequestApiService.getClaimRequestOrders(props.request.id, props.orderType);
    orders.value = response.results || [];
  } catch (error) {
    toast.error(t('common.error_load'));
    console.error(error);
  } finally {
    loading.value = false;
  }
};

// Carregar les ordres al iniciar
onMounted(async () => {
  await loadOrders();
});
</script>

<template>
  <div class="region__content">
    <div class="h-full flex flex-col transition-all duration-500 ease" :class="{ 'mr-[48vw]': SubRegion }">
      <div class="flex justify-between items-center mb-4">
        <h3 class="text-lg font-semibold">{{ $t('work_orders') }}</h3>
        <!-- <button @click="$emit('close')" class="text-gray-500 hover:text-gray-700">
          <Icon name="fa6-solid:xmark" class="text-xl" />
        </button> -->
      </div>

      <div class="flex-1 overflow-y-auto">
        <div v-if="loading" class="flex justify-center items-center h-full">
          <Icon name="fa6-solid:spinner" class="animate-spin text-2xl" />
        </div>
        <div v-else>
          <div v-if="orders.length === 0" class="text-gray-500 text-center py-4">
            {{ $t('common.no_data_found') }}
          </div>
          <div v-else class="flex flex-col max-h-[70vh] resp-table">
            <div class="flex-1 overflow-y-auto divide-y divide-gray-200 border border-gray-200 rounded-md">
              <div
                class="sticky top-0 z-10 px-3 py-2 bg-slate-50 border-b border-gray-200 text-xs font-medium text-gray-500 uppercase tracking-wide">
                <div class="resp-grid">
                  <span>{{ $t('common.identification') }}</span>
                  <span class="rt-wide">{{ $t('common.type') }}</span>
                  <span class="rt-wide">{{ $t('common.date') }}</span>
                  <span class="rt-wide">{{ $t('common.status') }}</span>
                  <span>{{ $t('contract') }}</span>
                  <span class="rt-wide">{{ $t('contract_block.holder') }}</span>
                  <span class="rt-narrow">{{ $t('common.status') }}</span>
                </div>
              </div>
              <div v-for="(order, index) in orders" :key="order.id" class="px-3 py-3 hover:bg-gray-50"
                :class="index % 2 === 0 ? 'bg-sky-50' : 'bg-white'">
                <div class="resp-grid">
                  <div class="min-w-0">
                    <button class="text-sky-500 hover:text-sky-700 underline text-left rt-clip block max-w-full"
                      @click="showDetail('OrderRegion', order.id)">
                      {{ order.token }}
                    </button>
                    <AtomsOrderExternalLink :url="order.external_url" />
                    <!-- Panell estret: les columnes amagades passen sota l'identificador -->
                    <div class="rt-narrow text-xs text-gray-600 mt-0.5 rt-clip">{{ order.type?.name }}</div>
                  </div>
                  <div class="rt-wide rt-clip">{{ order.type?.name }}</div>
                  <div class="rt-wide">{{ formatDate(order.created_at) }}</div>
                  <div class="rt-wide">
                    <AtomsColorBadge :value="order.status?.name || order.status?.token" :color="order.status?.color" />
                  </div>
                  <div class="min-w-0">
                    <button class="text-sky-500 hover:text-sky-700 underline text-left rt-clip block max-w-full"
                      @click="showDetail('ContractRegion', order.contract?.id)">
                      {{ order.contract?.token || '-' }}
                    </button>
                    <div class="rt-narrow text-xs text-gray-600 mt-0.5 rt-clip">{{ order.contract?.holder_token || '-' }}</div>
                  </div>
                  <div class="rt-wide rt-clip">{{ order.contract?.holder_token || '-' }}</div>
                  <div class="rt-narrow min-w-0 space-y-1">
                    <AtomsColorBadge :value="order.status?.name || order.status?.token" :color="order.status?.color" />
                    <div class="text-xs text-gray-600">{{ formatDate(order.created_at) }}</div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
    <div v-if="SubRegion == true" role="region" id="subregion"
      class="h-full border-l border-gray-100 py-2 text-base bg-white transition-all duration-500 ease fixed top-0 right-0 w-[48vw] z-50"
      :class="{ 'translate-x-0': SubRegion, 'translate-x-full': !SubRegion }">
      <div id="region_nav" class="mb-3 px-3">
        <button @click="closeSubRegion()" class="px-2 py-1 text-sky-500 hover:bg-slate-200 active:bg-slate-300">
          <Icon name="fa6-solid:angles-right" class="text-slate-500" />
        </button>
      </div>
      <div class="px-10">
        <ContractRegion v-if="showRegionDetailComponent === 'ContractRegion'" :id="regionDetailId"
          :isSubRegion="true" />
        <OrderRegion v-if="showRegionDetailComponent === 'OrderRegion'" :id="regionDetailId" :isSubRegion="true" />

      </div>
    </div>
  </div>
</template>

<style scoped>
/* Taula sensible a l'amplada del panell (no de la finestra): s'obre també en un subpanell */
.resp-table {
  container-type: inline-size;
}

.resp-grid {
  display: grid;
  align-items: start;
  column-gap: 0.5rem;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1fr);
}

.rt-wide {
  display: none;
}

.rt-clip {
  white-space: normal;
  overflow-wrap: anywhere;
}

@container (min-width: 680px) {
  .resp-grid {
    align-items: center;
    grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr) 100px minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1fr);
  }

  .rt-wide {
    display: block;
  }

  .rt-narrow {
    display: none;
  }

  .rt-clip {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}
</style>
