<script setup>
// Previsualització d'un fitxer que pot ser un document d'identitat: el servidor l'emmascara i es
// ensenya el resultat abans de pujar-lo. Emet `confirm` amb el fitxer emmascarat (mateix nom) o
// amb l'original si el servidor no el revisa, i `cancel` si l'usuari el descarta.
import { ref, onMounted, onBeforeUnmount } from 'vue';
import { useToast } from 'vue-toastification';

const props = defineProps({
  file: { type: File, required: true },
});
const emit = defineEmits(['confirm', 'cancel']);

const { t } = useI18n();
const toast = useToast();
const { $DocumentManagerApiService } = useNuxtApp();

const loading = ref(true);
const preview = ref(null); // { url, is_pdf, masked, unverified, blob, type }
let token = null;
let finished = false;

const discard = async () => {
  const current = token;
  token = null;
  if (current) await $DocumentManagerApiService.discardDniPreview(current).catch(() => {});
};

const revoke = () => {
  if (preview.value?.url) URL.revokeObjectURL(preview.value.url);
};

onMounted(async () => {
  try {
    const response = await $DocumentManagerApiService.previewDni(props.file);
    token = response.token;
    if (finished) return discard();
    if (!response.enabled) {
      // No es revisa (funció desactivada o fitxer massa gran): no hi ha res a previsualitzar.
      finished = true;
      emit('confirm', props.file);
      return;
    }
    const blob = await $DocumentManagerApiService.getDniPreview(token);
    if (finished) return discard();
    const is_pdf = (response.content_type || blob.type || '').includes('pdf')
      || (response.name || '').toLowerCase().endsWith('.pdf');
    const type = is_pdf ? 'application/pdf' : (blob.type || response.content_type);
    const typed = new Blob([blob], { type });
    preview.value = {
      url: URL.createObjectURL(typed),
      blob: typed,
      type,
      is_pdf,
      masked: !!response.masked,
      unverified: !!response.unverified,
    };
  } catch (error) {
    await discard();
    finished = true;
    if (error?.response?.status === 403) {
      // Sense permís de previsualització (la demanen els permisos de contractes): no es pot veure el
      // resultat, però el servidor revisa igualment el fitxer en pujar-lo pel nom i la pujada continua.
      emit('confirm', props.file);
    } else {
      console.error('Error previewing identity document:', error);
      toast.error(t('common.error_save'));
      emit('cancel');
    }
  } finally {
    loading.value = false;
  }
});

const confirm = async () => {
  if (!preview.value || finished) return;
  finished = true;
  const { blob, type } = preview.value;
  // La pujada envia el fitxer ja emmascarat: la còpia temporal del servidor ja no cal.
  const masked = new File([blob], props.file.name, { type });
  revoke();
  await discard();
  emit('confirm', masked);
};

const cancel = async () => {
  if (finished) return;
  finished = true;
  revoke();
  emit('cancel');
  await discard();
};

onBeforeUnmount(() => {
  finished = true;
  revoke();
  discard();
});
</script>

<template>
  <div class="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
    <div class="bg-white rounded-lg shadow-xl w-full max-w-3xl max-h-[92vh] flex flex-col">
      <div class="px-5 py-3 border-b border-slate-200">
        <h3 class="font-semibold text-slate-700">{{ t('common.dni_preview_title') }}</h3>
        <p v-if="loading" class="text-xs text-slate-500 mt-1">{{ t('common.dni_preview_loading') }}</p>
        <template v-else-if="preview">
          <p class="text-xs text-slate-500 mt-1">{{ t('common.dni_preview_hint') }}</p>
          <p v-if="preview.unverified" class="text-xs text-red-700 bg-red-50 border border-red-200 rounded px-2 py-1 mt-2">
            {{ t('common.dni_preview_unverified') }}
          </p>
          <p v-else-if="!preview.masked" class="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded px-2 py-1 mt-2">
            {{ t('common.dni_preview_not_masked') }}
          </p>
        </template>
      </div>
      <div class="flex-1 overflow-auto bg-slate-100 p-3 min-h-[300px]">
        <iframe v-if="preview?.is_pdf" :src="preview.url" class="w-full h-[65vh] bg-white rounded"></iframe>
        <img v-else-if="preview" :src="preview.url" class="max-w-full max-h-[65vh] mx-auto rounded shadow" alt="" />
      </div>
      <div class="px-5 py-3 border-t border-slate-200 flex justify-end gap-2">
        <button @click="cancel" class="button-default">{{ t('common.dni_preview_cancel') }}</button>
        <button @click="confirm" :disabled="!preview" class="button-secondary">{{ t('common.dni_preview_confirm') }}</button>
      </div>
    </div>
  </div>
</template>
