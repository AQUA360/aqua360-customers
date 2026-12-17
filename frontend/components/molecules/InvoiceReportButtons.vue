<script setup>
// components/molecules/InvoiceReportButtons.vue
// Botons per descarregar un informe de factures en PDF o en XLSX (veure useInvoiceReportDownload).
import { useI18n } from 'vue-i18n';
import { useInvoiceReportDownload } from '~/composables/useInvoiceReportDownload';

const props = defineProps({
  label: { type: String, required: true },
  generate: { type: Function, required: true },
  disabled: { type: Boolean, default: false },
});

const { t } = useI18n();
const { busyFormat, download } = useInvoiceReportDownload((format) => props.generate(format));
</script>

<template>
  <span class="inline-flex items-center overflow-hidden rounded border border-slate-300 bg-white text-xs">
    <span class="flex items-center gap-1 px-2 py-1 text-slate-600">
      <Icon :name="busyFormat ? 'fa6-solid:spinner' : 'fa6-solid:file-lines'" :class="{ 'animate-spin': busyFormat }" />
      {{ busyFormat ? t('common.generating_report') : label }}
    </span>
    <button v-for="format in ['pdf', 'xlsx']" :key="format" type="button"
      class="border-l border-slate-300 px-2 py-1 font-semibold uppercase text-sky-700 hover:bg-sky-50 disabled:cursor-not-allowed disabled:opacity-50"
      :title="t(format === 'pdf' ? 'common.report_pdf' : 'common.report_xlsx')"
      :disabled="disabled || !!busyFormat" @click="download(format)">
      {{ format }}
    </button>
  </span>
</template>
