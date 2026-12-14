<script setup>
import { ref, watch, onMounted } from 'vue';
import { useToast } from 'vue-toastification';
import { useI18n } from 'vue-i18n';
import InvoiceMiniDetail from '~/components/molecules/InvoiceMiniDetail.vue';
import Pagination from '~/components/molecules/Pagination.vue';

// Factures i pressupostos d'una sol·licitud d'escomesa (connectionRequestId)
// o de totes les sol·licituds d'una escomesa (connectionId).
const props = defineProps({
  connectionRequestId: { type: Number, default: null },
  connectionId: { type: Number, default: null },
  isSubRegion: { type: Boolean, default: false },
  // Es canvia des del pare per tornar a carregar la llista
  reload: Boolean,
});

const emit = defineEmits(['show-detail', 'update:count']);

const { t } = useI18n();
const toast = useToast();
const { $InvoiceApiService } = useNuxtApp();

const items = ref([]);
const pending = ref(false);
const pagination = ref({
  page: 1,
  perPage: 50,
  total: 0,
  totalPages: 0,
  previous: null,
  next: null,
  isFiltered: false,
});

const loadItems = async (page = 1) => {
  if (!props.connectionRequestId && !props.connectionId) return;
  pending.value = true;
  try {
    const response = props.connectionRequestId
      ? await $InvoiceApiService.getConnectionRequestInvoicesPage(props.connectionRequestId, page)
      : await $InvoiceApiService.getConnectionInvoicesPage(props.connectionId, page);
    items.value = response.results || [];
    const total = response.count ?? items.value.length;
    const totalPages = Math.ceil(total / pagination.value.perPage) || 0;
    Object.assign(pagination.value, {
      page,
      total,
      totalPages,
      previous: page > 1 ? page - 1 : null,
      next: page < totalPages ? page + 1 : null,
    });
    emit('update:count', total);
  } catch (err) {
    console.error(err);
    toast.error(t('common.error'));
  } finally {
    pending.value = false;
  }
};

const showDetail = (component, id) => {
  emit('show-detail', component, id);
};

onMounted(() => loadItems(1));
watch(() => [props.connectionRequestId, props.connectionId, props.reload], () => loadItems(1));
</script>

<template>
  <div>
    <p v-if="!pending && items.length === 0" class="py-3 text-slate-500">{{ $t('common.no_data') }}</p>
    <InvoiceMiniDetail v-else :item="items" :isSubRegion="isSubRegion" @show-detail="showDetail" />
    <Pagination v-if="items.length > 0" :pagination="pagination" @update:page="loadItems" />
  </div>
</template>
