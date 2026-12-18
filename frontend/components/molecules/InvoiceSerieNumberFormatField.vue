<script setup>
import { ref, computed, watch } from 'vue';

const props = defineProps({
  id: Number,
  value: String,
  disabled: { type: Boolean, default: false },
});
const emit = defineEmits(['changed']);

const { t, te } = useI18n();
const { $apiManager, $apiService } = useNuxtApp();
const apiHost = useRuntimeConfig().public.apiHost;

const dialog = ref(null);
const inputRef = ref(null);
const current = ref(props.value || ''); // últim valor desat: ConfigList no recarrega la llista
const format = ref(props.value || '');
const variables = ref([]);
const preview = ref(null);
const errorCode = ref(null);
const saving = ref(false);
const saveError = ref(false);

watch(() => props.value, (v) => { current.value = v || ''; format.value = v || ''; });

const errorText = computed(() => {
  if (!errorCode.value) return '';
  const [code, extra] = String(errorCode.value).split(':');
  const key = `billing_block.number_format_error_${code}`;
  return te(key) ? t(key, { name: extra || '' }) : t('billing_block.number_format_error_generic');
});

const variableLabel = (token) => {
  const key = `billing_block.number_format_var_${token}`;
  return te(key) ? t(key) : token;
};

let previewCounter = 0;
const loadPreview = async () => {
  const current = ++previewCounter;
  try {
    const url = `${apiHost}/billing/invoice-serie/number-format-preview/?format=${encodeURIComponent(format.value)}`;
    const result = await $apiManager.fetch(url, 'GET', null, null, true);
    if (current !== previewCounter) return; // resposta antiga
    variables.value = result.variables || [];
    preview.value = result.preview;
    errorCode.value = result.error;
  } catch (e) {
    if (current !== previewCounter) return;
    preview.value = null;
    errorCode.value = 'generic';
  }
};

watch(format, () => { if (dialog.value?.open) loadPreview(); });

const open = async () => {
  if (props.disabled) return;
  format.value = current.value;
  saveError.value = false;
  dialog.value.showModal();
  await loadPreview();
};
const close = () => dialog.value.close();

// El token del número porta l'amplada per defecte; la resta, el seu nom.
const insert = (token) => {
  const text = token === 'NUM' ? '{NUM:6}' : `{${token}}`;
  const input = inputRef.value;
  const start = input.selectionStart ?? format.value.length;
  const end = input.selectionEnd ?? format.value.length;
  format.value = format.value.substring(0, start) + text + format.value.substring(end);
  nextTick(() => {
    input.focus();
    input.selectionStart = input.selectionEnd = start + text.length;
  });
};

const hasNumberAtEnd = computed(() => !format.value || /\{NUM(:\d+)?\}$/.test(format.value));

const save = async () => {
  if (errorCode.value) return;
  saving.value = true;
  saveError.value = false;
  try {
    await $apiService.updateValue('billing/invoice-serie', 'number_format', props.id, format.value);
    current.value = format.value.trim() === '' ? '' : format.value;
    emit('changed');
    close();
  } catch (e) {
    saveError.value = true;
  } finally {
    saving.value = false;
  }
};
</script>

<template>
  <div class="w-full">
    <button type="button" class="w-full text-left truncate font-mono text-xs px-1 py-1 rounded hover:bg-sky-50"
      :class="[current ? 'text-slate-900' : 'text-slate-400', disabled ? 'cursor-default' : 'cursor-pointer']"
      :title="current || t('billing_block.number_format_default')" @click="open">
      {{ current || t('billing_block.number_format_default') }}
    </button>

    <dialog ref="dialog" class="rounded-md shadow-xl p-5 w-[640px] max-w-[95vw]">
      <h4 class="text-base font-semibold text-slate-700 mb-1">{{ t('billing_block.number_format') }}</h4>
      <p class="text-xs text-slate-500 mb-3">{{ t('billing_block.number_format_help') }}</p>

      <input ref="inputRef" type="text" v-model="format" maxlength="100" class="input font-mono"
        :class="{ invalid: errorCode }" :placeholder="t('billing_block.number_format_default')"
        @keydown.enter.prevent="save" />

      <div class="mt-2 text-sm min-h-[1.5rem]">
        <span v-if="errorCode" class="text-red-600">{{ errorText }}</span>
        <template v-else-if="preview">
          <span class="text-slate-500">{{ t('billing_block.number_format_preview') }}:</span>
          <span class="font-mono font-semibold text-slate-800 ml-1">{{ preview }}</span>
        </template>
        <span v-else class="text-slate-400">{{ t('billing_block.number_format_empty_hint') }}</span>
      </div>
      <div v-if="!hasNumberAtEnd && !errorCode"
        class="mt-1 inline-flex items-start gap-1.5 rounded-md border px-2 py-1 text-[11px] leading-4 border-amber-200 bg-amber-50 text-amber-800">
        <Icon name="fa6-solid:circle-info" class="mt-0.5 h-3 w-3 flex-shrink-0" />
        <span>{{ t('billing_block.number_format_range_warning') }}</span>
      </div>

      <p class="text-xs text-slate-500 mt-3 mb-2">{{ t('informative_block.info_click_variable_to_insert') }}</p>
      <div class="flex flex-wrap gap-2">
        <button v-for="variable in variables" :key="variable.token" type="button" @click="insert(variable.token)"
          class="inline-flex items-center rounded-md border border-slate-300 bg-slate-100 text-slate-700 hover:bg-slate-200 px-2.5 py-1 text-xs"
          :title="`{${variable.token}} → ${variable.example}`">
          {{ variableLabel(variable.token) }}
        </button>
      </div>
      <p class="text-xs text-slate-500 mt-3">{{ t('billing_block.number_format_counter_info') }}</p>

      <div v-if="saveError" class="mt-2 text-sm text-red-600">{{ t('billing_block.number_format_error_generic') }}</div>
      <div class="flex justify-end gap-2 mt-4">
        <button type="button" class="button-secondary" @click="close">{{ t('common.cancel') }}</button>
        <button type="button" class="button-primary" :disabled="saving || !!errorCode" @click="save">
          <Icon name="fa6-solid:floppy-disk" />&nbsp;{{ t('common.save') }}
        </button>
      </div>
    </dialog>
  </div>
</template>
