<script setup>
// components/molecules/InvoiceReportModal.vue
// Modal per triar el format (PDF o XLSX) d'un informe de factures i descarregar-lo.
import { ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useInvoiceReportDownload } from '~/composables/useInvoiceReportDownload';

const props = defineProps({
  show: { type: Boolean, default: false },
  title: { type: String, required: true },
  generate: { type: Function, required: true },
});
const emit = defineEmits(['close']);

const { t } = useI18n();
const { busyFormat, download } = useInvoiceReportDownload((format) => props.generate(format));

const format = ref('pdf');
const formatOptions = [
  { value: 'pdf', label: 'report_pdf', icon: 'fa6-solid:file-pdf' },
  { value: 'xlsx', label: 'report_xlsx', icon: 'fa6-solid:file-excel' },
];

// En obrir, sempre es parteix del PDF
watch(() => props.show, (isOpen) => {
  if (isOpen) format.value = 'pdf';
});

const close = () => {
  if (busyFormat.value) return;
  emit('close');
};

const submit = async () => {
  if (await download(format.value)) emit('close');
};
</script>

<template>
  <div v-if="show">
    <div class="fixed inset-0 bg-black bg-opacity-50 h-[150vh] z-40" @click="close"></div>
    <div class="fixed inset-0 z-50 flex items-center justify-center overflow-y-auto pointer-events-none">
      <div class="bg-white rounded-lg shadow-xl p-6 max-w-md w-full mx-4 my-auto relative pointer-events-auto"
        role="dialog" aria-modal="true">
        <button type="button" class="absolute top-4 right-4 text-gray-500 hover:text-gray-700" :disabled="!!busyFormat"
          @click="close">
          <Icon name="fa6-solid:xmark" class="text-xl" />
        </button>

        <h3 class="text-xl font-bold text-slate-800 mb-4 flex items-center gap-2">
          <Icon name="fa6-solid:download" class="text-slate-500" />
          {{ title }}
        </h3>

        <div class="space-y-2 mb-6">
          <label v-for="option in formatOptions" :key="option.value"
            class="flex cursor-pointer items-center gap-2 rounded border px-3 py-2 text-sm text-slate-700"
            :class="format === option.value ? 'border-sky-500 bg-sky-50' : 'border-slate-200 hover:bg-slate-50'">
            <input v-model="format" type="radio" :value="option.value" :disabled="!!busyFormat" />
            <Icon :name="option.icon" class="text-slate-500" />
            {{ t('common.' + option.label) }}
          </label>
        </div>

        <div class="flex justify-end gap-2">
          <button type="button" class="button-default" :disabled="!!busyFormat" @click="close">
            {{ t('common.cancel') }}
          </button>
          <button type="button" class="button-primary flex items-center gap-1" :disabled="!!busyFormat" @click="submit">
            <Icon :name="busyFormat ? 'fa6-solid:spinner' : 'fa6-solid:download'" :class="{ 'animate-spin': busyFormat }" />
            {{ busyFormat ? t('common.generating_report') : t('common.download') }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
