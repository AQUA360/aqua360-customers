import { computed, onMounted, onUnmounted, ref } from 'vue';

/**
 * Finestra en què el que es crea o es modifica ja no entra als documents diaris.
 *
 * La tasca `statistics.tasks.generate_daily_documents` s'executa cada dia a les
 * 22:55 (hora de Madrid, la del servidor): veure `backend/customers/celery.py`.
 * Si es canvia l'hora allà, cal canviar-la aquí. Des d'aquest moment i fins a
 * mitjanit el que es registri no apareixerà als documents d'aquell dia ni als
 * del següent, i per això es mostra un avís a tots els usuaris.
 *
 * L'hora es calcula sempre a Europe/Madrid, no a la del navegador.
 */
export const DAILY_DOCUMENTS_CUTOFF = { hour: 23, minute: 25 };
const SERVER_TIME_ZONE = 'Europe/Madrid';
const CHECK_INTERVAL = 30_000;

const serverMinutesOfDay = (date: Date) => {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: SERVER_TIME_ZONE,
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(date);
  const value = (type: string) => Number(parts.find((part) => part.type === type)?.value);
  return value('hour') * 60 + value('minute');
};

export const useDailyDocumentsCutoff = () => {
  const now = ref(new Date());
  let timer: ReturnType<typeof setInterval> | null = null;

  // De l'hora de tall fins a mitjanit (el dia següent ja no hi és)
  const isAfterCutoff = computed(
    () => serverMinutesOfDay(now.value) >= DAILY_DOCUMENTS_CUTOFF.hour * 60 + DAILY_DOCUMENTS_CUTOFF.minute,
  );

  const cutoffLabel = `${String(DAILY_DOCUMENTS_CUTOFF.hour).padStart(2, '0')}:${String(DAILY_DOCUMENTS_CUTOFF.minute).padStart(2, '0')}`;

  onMounted(() => {
    now.value = new Date();
    timer = setInterval(() => { now.value = new Date(); }, CHECK_INTERVAL);
  });
  onUnmounted(() => { if (timer) clearInterval(timer); });

  return { isAfterCutoff, cutoffLabel };
};
