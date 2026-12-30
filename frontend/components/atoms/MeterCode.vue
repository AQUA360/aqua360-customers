<script setup lang="ts">
// Codi de comptador amb icona. Si és d'un contracte «sense comptador» (el codi comença pel
// prefix de la configuració del projecte), la icona va taxada, amb hover, i el codi ressaltat.
// `link`: el codi es mostra subratllat (del mateix color que el text), per als botons d'enllaç.
// `onlyNoMeterIcon`: als comptadors normals no es mostra la icona (només la de «sense comptador»).
// `crossedWhenEmpty`: sense cap comptador (codi buit) també surt la icona taxada.
const props = defineProps<{ code?: string | null; link?: boolean; onlyNoMeterIcon?: boolean; crossedWhenEmpty?: boolean }>();

const { t } = useI18n();
const configStore = useConfigStore();

onMounted(() => {
  configStore.fetchNoMeterPrefix();
});

const withoutMeter = computed(() => {
  if (props.crossedWhenEmpty && !props.code) return true;
  const prefix = configStore.noMeterPrefix;
  return !!prefix && !!props.code && props.code.startsWith(prefix);
});
</script>

<template>
  <span v-if="withoutMeter" class="inline-flex items-center gap-1 text-amber-700" :title="t('service_block.no_meter')">
    <span class="relative inline-flex shrink-0">
      <Icon name="my-icon:meter-icon-black" class="w-4 h-4" />
      <span class="absolute -left-1 -right-1 top-1/2 h-px -rotate-45 bg-current"></span>
    </span>
    <span v-if="code" class="rounded bg-amber-100 px-1 font-medium" :class="{ 'underline decoration-current': link }">{{ code }}</span>
  </span>
  <span v-else class="inline-flex items-center gap-1">
    <Icon v-if="!onlyNoMeterIcon" name="my-icon:meter-icon-black" class="w-4 h-4 shrink-0 text-sky-500" />
    <span :class="{ 'underline decoration-current': link }">{{ code }}</span>
  </span>
</template>
