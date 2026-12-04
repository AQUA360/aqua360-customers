<script setup>
import { useI18n } from 'vue-i18n';

const props = defineProps({
  // i18n keys (service_block.*) of the general rules
  rules: { type: Array, required: true },
  // [{ name, type }]: column name and value type (i18n suffix of meter_bulk_instr_type_*)
  columns: { type: Array, required: true },
  // prefix of the per-column description keys: <prefix><column name>
  descriptionPrefix: { type: String, required: true },
});

const { t } = useI18n();
</script>

<template>
  <details class="rounded border border-slate-200 text-sm text-slate-600 group">
    <summary class="cursor-pointer select-none px-3 py-2 font-medium text-slate-700 hover:bg-slate-50">
      {{ t('service_block.meter_bulk_instr_title') }}
    </summary>
    <div class="px-3 pb-3 space-y-3 border-t border-slate-200 pt-3">
      <ul class="list-disc pl-5 space-y-1">
        <li v-for="rule in props.rules" :key="rule">{{ t(`service_block.${rule}`) }}</li>
      </ul>
      <div class="max-h-64 overflow-y-auto border border-slate-200 rounded">
        <table class="w-full text-xs">
          <thead class="bg-slate-50 text-slate-600 text-left sticky top-0">
            <tr>
              <th class="px-2 py-1.5 font-medium">{{ t('service_block.meter_bulk_instr_col_column') }}</th>
              <th class="px-2 py-1.5 font-medium">{{ t('service_block.meter_bulk_instr_col_type') }}</th>
              <th class="px-2 py-1.5 font-medium">{{ t('service_block.meter_bulk_instr_col_description') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="col in props.columns" :key="col.name" class="border-t border-slate-100 align-top">
              <td class="px-2 py-1.5 font-mono whitespace-nowrap">{{ col.name }}</td>
              <td class="px-2 py-1.5 whitespace-nowrap">{{ t(`service_block.meter_bulk_instr_type_${col.type}`) }}</td>
              <td class="px-2 py-1.5">{{ t(`service_block.${props.descriptionPrefix}${col.name}`) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </details>
</template>
