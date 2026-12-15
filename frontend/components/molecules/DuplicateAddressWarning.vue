<script setup>
// Banner ambre no bloquejant: ja hi ha escomeses o sol·licituds a la mateixa adreça
defineProps({
  count: { type: Number, default: 0 },
  duplicates: { type: Array, default: () => [] },
});

const linkTo = (item) => item.kind === 'request'
  ? `/service/connection-requests/edit/${item.id}`
  : `/service/connections/edit/${item.id}`;
</script>

<template>
  <div v-if="count > 0" class="col-span-2 p-3 mb-4 text-amber-800 bg-amber-50 rounded-md border border-amber-200 flex items-start gap-2">
    <Icon name="fa6-solid:triangle-exclamation" class="text-amber-500 text-lg flex-shrink-0 mt-1" />
    <div>
      <span>{{ $t('service_block.duplicate_address_warning', { count }) }}</span>
      <ul class="mt-1 list-disc pl-5">
        <li v-for="item in duplicates" :key="`${item.kind}-${item.id}`">
          <NuxtLink :to="linkTo(item)" class="underline" target="_blank">
            {{ item.kind === 'request' ? $t('service_block.duplicate_address_request') : $t('service_block.duplicate_address_connection') }}
            {{ item.token }}
          </NuxtLink>
          <span v-if="item.exploitation_name"> - {{ item.exploitation_name }}</span>
          <span v-if="item.address_complete"> ({{ item.address_complete }})</span>
        </li>
      </ul>
    </div>
  </div>
</template>
