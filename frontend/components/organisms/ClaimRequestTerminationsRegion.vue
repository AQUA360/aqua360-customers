<script setup>
import { ref, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';
import { useNuxtApp } from '#app';
import { formatDate } from '~/utils/date';

const props = defineProps({
  request: Object
});

const { t } = useI18n();
const toast = useToast();
const emit = defineEmits(['close']);
const { $ClaimRequestApiService } = useNuxtApp();

const loading = ref(false);
const terminations = ref([]);

// Carregar les baixes associades a la reclamació
const loadTerminations = async () => {
  loading.value = true;
  try {
    // Aquí hauríem d'afegir la crida a l'API quan estigui disponible
    terminations.value = props.request.contract_termination_requests || [];
  } catch (error) {
    toast.error(t('common.error_load'));
    console.error(error);
  } finally {
    loading.value = false;
  }
};

// Carregar les baixes al iniciar
onMounted(async () => {
  await loadTerminations();
});
</script>

<template>
  <div class="region__content">
    <div class="h-full flex flex-col">
      <div class="flex justify-between items-center mb-4">
        <h3 class="text-lg font-semibold">{{ $t('common.contract_terminations') }}</h3>
      </div>

      <div class="flex-1 overflow-y-auto">
        <div v-if="loading" class="flex justify-center items-center h-full">
          <Icon name="fa6-solid:spinner" class="animate-spin text-2xl" />
        </div>
        <div v-else>
          <div v-if="terminations.length === 0" class="text-gray-500 text-center py-4">
            {{ $t('common.no_data_found') }}
          </div>
          <div v-else class="flex flex-col max-h-[70vh] resp-table">
            <div class="flex-1 overflow-y-auto divide-y divide-gray-200 border border-gray-200 rounded-md">
              <div
                class="sticky top-0 z-10 px-3 py-2 bg-slate-50 border-b border-gray-200 text-xs font-medium text-gray-500 uppercase tracking-wide">
                <div class="resp-grid">
                  <span>{{ $t('common.identification') }}</span>
                  <span>{{ $t('contract') }}</span>
                  <span class="rt-wide">{{ $t('contract_block.holder') }}</span>
                  <span class="rt-wide">{{ $t('common.identificator') }}</span>
                  <span class="rt-wide">{{ $t('common.type') }}</span>
                  <span>{{ $t('common.status') }}</span>
                  <span class="rt-wide">{{ $t('common.date') }}</span>
                </div>
              </div>
              <div v-for="(termination, index) in terminations" :key="termination.id" class="px-3 py-3 hover:bg-gray-50"
                :class="index % 2 === 0 ? 'bg-sky-50' : 'bg-white'">
                <div class="resp-grid">
                  <div class="min-w-0">
                    <div class="rt-clip">{{ termination.token }}</div>
                    <!-- Panell estret: les columnes amagades passen sota la dada principal -->
                    <div class="rt-narrow text-xs text-gray-600 mt-0.5 rt-clip">{{ termination.type?.name || '-' }}</div>
                  </div>
                  <div class="min-w-0">
                    <div class="rt-clip">{{ termination.contract?.token || '-' }}</div>
                    <div class="rt-narrow text-xs text-gray-600 mt-0.5 space-y-0.5">
                      <div class="rt-clip">{{ termination.contract?.holder || '-' }}</div>
                      <div class="rt-clip">{{ termination.contract?.holder_token || '-' }}</div>
                    </div>
                  </div>
                  <div class="rt-wide rt-clip">{{ termination.contract?.holder || '-' }}</div>
                  <div class="rt-wide rt-clip">{{ termination.contract?.holder_token || '-' }}</div>
                  <div class="rt-wide rt-clip">{{ termination.type?.name || '-' }}</div>
                  <div class="min-w-0 space-y-1">
                    <AtomsColorBadge :value="termination.status?.name || termination.status?.token" :color="termination.status?.color" />
                    <div class="rt-narrow text-xs text-gray-600">{{ formatDate(termination.created_at) }}</div>
                  </div>
                  <div class="rt-wide">{{ formatDate(termination.created_at) }}</div>
                </div>
              </div>
            </div>
          </div>
        </div>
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
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1.4fr) minmax(0, 1fr) minmax(0, 1fr) 100px minmax(0, 1fr);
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
