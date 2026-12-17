// composables/useInvoiceReportDownload.js
// Descàrrega d'un informe de factures en PDF o XLSX.
// `generate(format)` demana l'informe al backend i torna `{ file_url }` (ja fet) o `{ task_id }` (en segon pla).
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';
import { openAuthenticatedFileUrl } from '~/utils/open-authenticated-file';

const POLL_INTERVAL_MS = 1500;
const POLL_MAX_TRIES = 120;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export function useInvoiceReportDownload(generate) {
  const { t } = useI18n();
  const toast = useToast();
  const { $apiManager } = useNuxtApp();

  const busyFormat = ref(null);

  /** Espera que acabi la tasca en segon pla i en torna l'URL del fitxer. */
  const waitForFile = async (taskId) => {
    for (let attempt = 0; attempt < POLL_MAX_TRIES; attempt++) {
      const res = await $apiManager.checkTask(taskId);
      if (res?.state === 'SUCCESS') return res.result?.file_url || null;
      if (res?.state === 'FAILURE') return null;
      await sleep(POLL_INTERVAL_MS);
    }
    return null;
  };

  /** Torna `true` si s'ha descarregat. */
  const download = async (format) => {
    if (busyFormat.value) return false;
    busyFormat.value = format;
    // El navegador només deixa obrir una pestanya dins d'un clic: es reserva abans d'esperar l'informe
    const reservedTab = format === 'pdf' ? window.open('', '_blank') : null;
    try {
      const response = await generate(format);
      const fileUrl = response?.file_url || (response?.task_id ? await waitForFile(response.task_id) : null);
      if (!fileUrl) throw new Error('No report file');
      // El PDF s'obre en una pestanya; l'XLSX es descarrega
      if (format === 'pdf' && !reservedTab) {
        // Pestanya bloquejada: es descarrega el PDF en lloc de perdre'l
        await openAuthenticatedFileUrl(fileUrl, false, fileUrl.split('/').pop());
      } else {
        await openAuthenticatedFileUrl(fileUrl, format === 'pdf', undefined, reservedTab);
      }
      return true;
    } catch (err) {
      reservedTab?.close();
      console.error(err);
      toast.error(t('common.error'));
      return false;
    } finally {
      busyFormat.value = null;
    }
  };

  return { busyFormat, download };
}
