<template>
  <button
    v-if="safeUrl"
    type="button"
    class="inline-flex items-center text-sky-500 hover:text-sky-700 flex-shrink-0"
    :title="t('order_block.open_external_url')"
    :aria-label="t('order_block.open_external_url')"
    @click.stop.prevent="open"
  >
    <Icon name="fa6-solid:arrow-up-right-from-square" />
  </button>
</template>

<script setup>
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

// Botó-icona que obre l'URL externa d'una ordre (GMAO/aplicatiu extern) en una pestanya nova.
// Només es mostra si hi ha una URL http(s). És un botó (no un enllaç) perquè es pot posar
// dins d'altres enllaços (targetes) sense niar <a>.
const props = defineProps({
  url: { type: String, default: null },
})

const { t } = useI18n()

const safeUrl = computed(() => (props.url && /^https?:\/\//i.test(props.url) ? props.url : null))

const open = () => {
  window.open(safeUrl.value, '_blank', 'noopener,noreferrer')
}
</script>
