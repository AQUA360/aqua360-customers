<script setup>
import { computed } from 'vue';
import { AppColors } from '~/utils/config';

// Cercle amb el color d'un estat, quan el badge sencer no hi cap. El nom surt en passar-hi per sobre.
const props = defineProps({
  color: { type: String, default: 'gray' },
  title: { type: String, default: '' },
});

const colorClass = computed(() => AppColors.find(c => c.code === props.color)?.class ?? 'badge-gray');
</script>

<template>
  <span class="inline-flex shrink-0 rounded-full !bg-transparent" :class="colorClass" role="img" :title="title" :aria-label="title">
    <span class="w-2.5 h-2.5 rounded-full bg-current"></span>
  </span>
</template>
