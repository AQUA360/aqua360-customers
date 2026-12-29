<script setup>
import { useI18n } from 'vue-i18n';
import InfiniteScrollVueSelect from '~/components/atoms/InfiniteScrollVueSelect.vue';

// Desplegable per filtrar el control d'accés per usuari, amb cerca i càrrega per pàgines.
// El valor és `{ value: <id>, label }` o null (tots els usuaris).

defineProps({
  modelValue: { type: Object, default: null },
});
const emit = defineEmits(['update:modelValue']);

const { t } = useI18n();
const { $UserApiService } = useNuxtApp();

const loadUsers = async (page = 1, search = '') => {
  const data = await $UserApiService.getAll(encodeURIComponent(search), page);
  return {
    items: data.results.map((user) => {
      const name = [user.first_name, user.last_name].filter(Boolean).join(' ');
      return { value: user.id, label: name ? `${user.username} (${name})` : user.username };
    }),
    hasNextPage: Boolean(data.next),
  };
};
</script>

<template>
  <div class="user-select flex items-center gap-2 text-sm">
    <span>{{ t('user') }}</span>
    <InfiniteScrollVueSelect class="w-64" :loadFunction="loadUsers" :item="modelValue"
      @update:modelValue="emit('update:modelValue', $event)" />
  </div>
</template>

<style scoped>
/* El selector compartit porta la classe `required`, que amaga el botó de treure la tria */
.user-select :deep(.v-select .vs__actions .vs__clear) {
  display: inline-block;
}
</style>
