<script setup>
import H1Region from '../atoms/H1Region.vue';
import { useToast } from 'vue-toastification';

// Formulari curt d'una gestió SAC: registrar una interacció, escriure la resolució o valorar-la
const props = defineProps({
  incident: { type: Object, required: true },
  mode: { type: String, required: true }, // 'interaction' | 'resolution' | 'rating'
});
const emit = defineEmits(['changed']);

const toast = useToast();
const { t } = useI18n();
const { $IncidentApiService } = useNuxtApp();

const text = ref('');
const resolvedAt = ref('');
const initialResolvedAt = ref('');
const rating = ref(0);
const saving = ref(false);
const attempted = ref(false);

const toLocalInput = (value) => {
  if (!value) return '';
  const date = new Date(value);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};

onMounted(() => {
  if (props.mode === 'resolution') {
    text.value = props.incident.resolution || '';
    resolvedAt.value = toLocalInput(props.incident.resolved_at);
    initialResolvedAt.value = resolvedAt.value;
  } else if (props.mode === 'rating') {
    rating.value = props.incident.rating || 0;
    text.value = props.incident.rating_comment || '';
  }
});

const title = computed(() => ({
  interaction: t('incident_block.register_interaction'),
  resolution: props.incident.resolution ? t('incident_block.edit_resolution') : t('incident_block.write_resolution'),
  rating: t('incident_block.rate'),
}[props.mode]));

const isValid = computed(() => props.mode === 'rating' ? rating.value >= 1 : text.value.trim() !== '');

const save = async () => {
  attempted.value = true;
  if (!isValid.value || saving.value) return;
  saving.value = true;
  try {
    const id = props.incident.id;
    if (props.mode === 'interaction') {
      await $IncidentApiService.registerInteraction(id, text.value.trim());
      toast.success(t('incident_block.interaction_saved'));
    } else if (props.mode === 'resolution') {
      // La data només s'envia si l'usuari l'ha canviat: el camp perd els segons i el servidor conserva l'original
      const changedDate = resolvedAt.value && resolvedAt.value !== initialResolvedAt.value;
      await $IncidentApiService.resolve(id, text.value.trim(), changedDate ? new Date(resolvedAt.value).toISOString() : null);
      toast.success(t('incident_block.resolution_saved'));
    } else {
      await $IncidentApiService.rate(id, rating.value, text.value.trim());
      toast.success(t('incident_block.rating_saved'));
    }
    emit('changed');
  } catch (err) {
    console.error('Error desant la gestió:', err);
  } finally {
    saving.value = false;
  }
};
</script>

<template>
  <div class="region__content">
    <div class="mb-6">
      <H1Region>{{ title }}: {{ incident.token }}</H1Region>
    </div>

    <p v-if="mode === 'interaction'" class="text-sm text-slate-500 mb-4">{{ t('incident_block.interaction_help') }}</p>

    <div v-if="mode === 'rating'" class="mb-4 flex items-center gap-1">
      <button v-for="n in 5" :key="n" type="button" class="text-3xl leading-none"
        :class="n <= rating ? 'text-amber-400' : 'text-slate-300'" :aria-label="t('incident_block.stars', { n })"
        @click="rating = n">★</button>
      <span v-if="attempted && rating < 1" class="ml-3 text-sm text-red-600">{{ t('incident_block.rating') }}</span>
    </div>

    <div class="mb-4">
      <label class="block text-sm font-medium text-slate-500 mb-2">
        {{ mode === 'rating' ? t('incident_block.rating_comment') : (mode === 'resolution' ? t('incident_block.resolution') : t('incident_block.register_interaction')) }}
      </label>
      <textarea v-model="text" rows="6"
        class="w-full border rounded-md p-2 focus:outline-none focus:border-primary"
        :class="attempted && !isValid && mode !== 'rating' ? 'border-red-400' : 'border-slate-300'"></textarea>
    </div>

    <div v-if="mode === 'resolution'" class="mb-4 w-1/2">
      <label class="block text-sm font-medium text-slate-500 mb-2">{{ t('incident_block.resolved_at') }}</label>
      <input type="datetime-local" v-model="resolvedAt" class="input" />
    </div>

    <hr class="my-2" />
    <div class="flex flex-row-reverse gap-3 mt-4">
      <button @click="save" :disabled="saving" class="button-primary">
        <Icon name="fa6-solid:floppy-disk" />&nbsp; {{ t('common.save') }}
      </button>
    </div>
  </div>
</template>
