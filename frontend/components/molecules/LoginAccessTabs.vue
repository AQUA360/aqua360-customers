<script setup>
import { useI18n } from 'vue-i18n';
import Tabs from '~/components/atoms/Tabs.vue';

// Pestanyes de la pantalla de control d'accés: accessos (dispositius i adreces) i historial de logins
const props = defineProps({
  active: {
    type: String,
    required: true,
  },
});

const { t } = useI18n();

const tabs = [
  { key: 'access', to: '/settings/login-access/', icon: 'fa6-solid:laptop', label: 'login_access.tab_access' },
  { key: 'history', to: '/settings/login-access/history/', icon: 'fa6-solid:clock-rotate-left', label: 'login_access.tab_history' },
];
</script>

<template>
  <Tabs class="mb-3">
    <li v-for="tab in tabs" :key="tab.key" class="me-2">
      <NuxtLink :to="tab.to"
        :aria-current="props.active === tab.key ? 'page' : undefined"
        :class="{
          'text-sky-600 border-sky-600': props.active === tab.key,
          'hover:text-gray-600 hover:border-gray-300': props.active !== tab.key,
        }">
        <Icon :name="tab.icon" class="display-inline mr-2" />
        {{ t(tab.label) }}
      </NuxtLink>
    </li>
  </Tabs>
</template>
