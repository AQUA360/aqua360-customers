<script setup>
// Data de baixa del contracte en finalitzar la baixa (YYYY-MM-DD). Per defecte, la que arriba de fora.
const { t } = useI18n();

defineProps({
  modelValue: { type: String, default: '' },
  hint: { type: String, default: '' },
});
defineEmits(['update:modelValue']);
</script>

<template>
  <div class="text-left">
    <label for="termination_date_input" class="block text-sm font-semibold text-slate-700 mb-1">
      {{ t('contract_block.termination_date') }}
    </label>
    <input id="termination_date_input" type="date" class="input w-full text-sm" :value="modelValue"
      @input="$emit('update:modelValue', $event.target.value)" />
    <p v-if="hint" class="text-xs text-slate-500 mt-1">{{ hint }}</p>
  </div>
</template>
