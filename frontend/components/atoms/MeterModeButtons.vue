<script setup>
import { useI18n } from 'vue-i18n';

// Els tres botons de comptador del pas 6 de la sol·licitud de contracte:
// comptador fictici, sense comptador i comptador nou.
const props = defineProps({
  mode: { type: String, default: null }, // 'fictional' | 'none' | null
  disabled: { type: Boolean, default: false },
  canCreateMeter: { type: Boolean, default: true },
});

const emit = defineEmits(['fictional', 'without-meter', 'new-meter']);

const { t } = useI18n();
</script>

<template>
  <div class="flex flex-wrap gap-2">
    <button
      type="button"
      class="button-default"
      :class="{ 'ring-2 ring-sky-500 bg-sky-50': props.mode === 'fictional' }"
      @click="emit('fictional')"
      :disabled="props.disabled">
      <Icon name="my-icon:well-drop-icon" class="w-3 h-3 mr-1 text-blue-500" />
      {{ t('service_block.fictional_meter_short') }}
    </button>
    <button
      type="button"
      class="button-default"
      :class="{ 'ring-2 ring-slate-500 bg-slate-50': props.mode === 'none' }"
      @click="emit('without-meter')"
      :disabled="props.disabled">
      <Icon name="fa6-solid:ban" class="mr-1 text-slate-500" />
      {{ t('contract_block.without_meter') }}
    </button>
    <button
      v-if="props.canCreateMeter"
      type="button"
      class="button-primary"
      @click="emit('new-meter')"
      :disabled="props.disabled">
      {{ t('service_block.new_meter') }}
    </button>
  </div>
</template>
