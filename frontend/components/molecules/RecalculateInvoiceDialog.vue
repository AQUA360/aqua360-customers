<script setup>
// Confirmació del recàlcul d'una prefactura, triant amb quins habitants i tarifes es fa.
// ask() resol amb 'original' o 'current', o amb null si l'usuari cancel·la o ja és obert.
import { ref } from 'vue';

const { t } = useI18n();

const visible = ref(false);
const strategy = ref('original');
let resolver = null;

const finish = (value) => {
  visible.value = false;
  const resolve = resolver;
  resolver = null;
  if (resolve) resolve(value);
};

const ask = () => {
  if (resolver) return Promise.resolve(null);
  strategy.value = 'original';
  visible.value = true;
  return new Promise((resolve) => { resolver = resolve; });
};

defineExpose({ ask });
</script>

<template>
  <!-- Al body: les fitxes i les files on s'obre tenen transformacions i scroll propis -->
  <Teleport to="body">
    <div v-if="visible" class="fixed inset-0 z-[9999] flex items-center justify-center bg-black/30">
      <div class="bg-white rounded-md shadow-md w-full max-w-lg max-h-[80vh] flex flex-col text-base">
        <div class="flex justify-between items-center p-4 border-b">
          <h2 class="text-xl font-semibold">{{ t('billing_block.recalculate_dialog_title') }}</h2>
          <button type="button" @click="finish(null)" class="hover:text-slate-700 p-2">
            <Icon name="fa6-solid:xmark" />
          </button>
        </div>
        <div class="p-4 overflow-y-auto">
          <p class="mb-4 text-slate-600">{{ t('billing_block.recalculate_dialog_text') }}</p>
          <label class="flex items-start gap-2 mb-2 cursor-pointer">
            <input type="radio" v-model="strategy" value="original" class="mt-1" />
            {{ t('billing_block.recalculate_dialog_original') }}
          </label>
          <label class="flex items-start gap-2 cursor-pointer">
            <input type="radio" v-model="strategy" value="current" class="mt-1" />
            {{ t('billing_block.recalculate_dialog_current') }}
          </label>
          <p class="mt-4 p-3 rounded bg-amber-50 text-amber-700">
            {{ t('billing_block.recalculate_dialog_warning') }}
          </p>
        </div>
        <div class="flex justify-end gap-3 p-4 border-t">
          <button type="button" class="px-4 py-2 bg-slate-500 text-white rounded hover:bg-slate-600" @click="finish(null)">
            {{ t('common.cancel') }}
          </button>
          <button type="button" class="button-primary" @click="finish(strategy)">
            <Icon name="fa6-solid:arrows-rotate" class="mr-2" />
            {{ t('common.recalculate') }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>
