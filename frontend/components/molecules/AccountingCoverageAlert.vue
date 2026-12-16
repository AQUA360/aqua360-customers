<script setup>
// Avís de productes / tarifes vigents que cap preu comptable declara.
// Només apareix si la comptabilitat està configurada (hi ha algun preu comptable actiu)
// i hi ha algun element sense cobrir. `kind` decideix què es llista; el botó obre
// una finestra amb el detall de tots els elements afectats.
import { ref, computed, onMounted } from 'vue';

const props = defineProps({
    kind: { type: String, default: 'products' }, // 'products' | 'price_rates'
});
const emit = defineEmits(['loaded']);

const { $AccountingConfigApiService } = useNuxtApp();
const gaps = ref(null);
const showModal = ref(false);
const search = ref('');

const items = computed(() => gaps.value?.[props.kind] || []);
const isRates = computed(() => props.kind === 'price_rates');
const filtered = computed(() => {
    const q = search.value.trim().toLowerCase();
    if (!q) return items.value;
    return items.value.filter((item) =>
        [item.token, item.name, item.product_token, item.product_name]
            .some((value) => (value || '').toLowerCase().includes(q)));
});
const detailPath = computed(() => (isRates.value ? '/pricing/price-rates' : '/pricing/products'));

async function load() {
    try {
        gaps.value = await $AccountingConfigApiService.getCoverageGaps();
    } catch (err) {
        // L'avís és informatiu: si falla, no molesta la pantalla.
        gaps.value = null;
    }
    emit('loaded', new Set(items.value.map((item) => item.id)));
}

onMounted(load);
// Les pàgines el cridaran després d'eliminar/canviar elements per refrescar l'avís.
defineExpose({ refresh: load });
</script>

<template>
    <div v-if="gaps?.configured && items.length" role="alert" class="mb-3">
        <div class="flex items-start gap-3 w-full rounded-lg border border-amber-300 bg-amber-50 px-3 py-1.5 shadow-sm">
            <div class="flex h-4 w-4 mt-0.5 shrink-0 items-center justify-center text-amber-700">
                <Icon name="fa6-solid:triangle-exclamation" class="text-sm" />
            </div>
            <div class="min-w-0 flex-1 flex flex-wrap items-center gap-x-3 gap-y-1">
                <span class="text-sm text-amber-800 leading-snug">
                    {{ $t(`accounting_coverage.alert_${kind}`, { count: items.length }) }}
                </span>
                <button type="button" class="text-sm text-sky-600 underline" @click="showModal = true">
                    {{ $t('accounting_coverage.view_list') }}
                </button>
                <NuxtLink to="/settings/accounting/" class="text-sm text-sky-600 underline">
                    {{ $t('accounting_coverage.go_to_accounting') }}
                </NuxtLink>
            </div>
        </div>
    </div>

    <Teleport to="body">
        <div v-if="showModal">
            <div class="fixed inset-0 bg-black bg-opacity-50 z-[60]" @click="showModal = false" />
            <div class="fixed inset-0 z-[70] flex items-center justify-center overflow-y-auto p-4" role="dialog"
                aria-modal="true" @click="showModal = false">
                <div class="bg-white rounded-lg shadow-xl p-6 max-w-3xl w-full relative max-h-[90vh] flex flex-col" @click.stop>
                    <button type="button" class="absolute top-4 right-4 text-gray-500 hover:text-gray-700"
                        :aria-label="$t('common.close')" @click="showModal = false">
                        <Icon name="fa6-solid:xmark" class="text-xl" />
                    </button>
                    <h2 class="text-lg font-semibold text-slate-800 mb-1 pr-8">
                        {{ $t(`accounting_coverage.modal_title_${kind}`, { count: items.length }) }}
                    </h2>
                    <p class="text-sm text-slate-600 mb-3">{{ $t('accounting_coverage.modal_help') }}</p>
                    <input v-model="search" type="text" class="w-full p-1 mb-3 border rounded-md"
                        :placeholder="$t('dashboard.search')" autocomplete="off" />
                    <div class="overflow-y-auto min-h-0">
                        <table class="w-full text-sm text-left">
                            <thead class="sticky top-0 bg-white border-b text-slate-600">
                                <tr>
                                    <th class="p-1">{{ $t('common.identification') }}</th>
                                    <th class="p-1">{{ $t('common.name') }}</th>
                                    <th v-if="isRates" class="p-1">{{ $t('product') }}</th>
                                </tr>
                            </thead>
                            <tbody>
                                <tr v-for="item in filtered" :key="item.id" class="border-b">
                                    <td class="p-1">
                                        <NuxtLink :to="`${detailPath}?id=${item.id}`" class="text-sky-500"
                                            @click="showModal = false">{{ item.token }}</NuxtLink>
                                    </td>
                                    <td class="p-1">{{ item.name }}</td>
                                    <td v-if="isRates" class="p-1">{{ item.product_name || item.product_token || '-' }}</td>
                                </tr>
                            </tbody>
                        </table>
                    </div>
                    <div class="flex justify-end mt-3">
                        <button type="button" class="button-default" @click="showModal = false">{{ $t('common.close') }}</button>
                    </div>
                </div>
            </div>
        </div>
    </Teleport>
</template>
