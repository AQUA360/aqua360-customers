<script setup>
import { ref, computed } from 'vue';
import { clauseToHtml } from '~/utils/clauseHtml';

const props = defineProps({
  modelValue: { type: String, default: '' },
  rows: { type: Number, default: 12 },
});
const emit = defineEmits(['update:modelValue']);

const textarea = ref(null);
const previewHtml = computed(() => clauseToHtml(props.modelValue));

// Changing the value moves the caret and scroll of the textarea: keep both.
const update = (value, selStart, selEnd) => {
  const el = textarea.value;
  const scrollTop = el ? el.scrollTop : 0;
  emit('update:modelValue', value);
  nextTick(() => {
    const field = textarea.value;
    if (!field) return;
    field.focus({ preventScroll: true });
    field.setSelectionRange(selStart, selEnd);
    field.scrollTop = scrollTop;
  });
};

const selection = () => {
  const el = textarea.value;
  return { text: props.modelValue, start: el.selectionStart, end: el.selectionEnd };
};

const wrap = (open, close) => {
  const { text, start, end } = selection();
  const selected = text.slice(start, end);
  update(text.slice(0, start) + open + selected + close + text.slice(end),
    start + open.length, start + open.length + selected.length);
};

const addLink = () => {
  const url = window.prompt('URL', 'https://');
  if (!url) return;
  const { text, start, end } = selection();
  const label = text.slice(start, end) || url;
  const html = `<a href="${url.replace(/"/g, '&quot;')}">${label}</a>`;
  update(text.slice(0, start) + html + text.slice(end), start, start + html.length);
};

// Bullet list: prefixes each selected line (or the current one) with "• ".
const addList = () => {
  const { text, start, end } = selection();
  const lineStart = start === 0 ? 0 : text.lastIndexOf('\n', start - 1) + 1;
  let lineEnd = text.indexOf('\n', end);
  if (lineEnd === -1) lineEnd = text.length;
  const block = text.slice(lineStart, lineEnd);
  const lines = block.split('\n');
  const allBulleted = lines.every((l) => l.startsWith('• '));
  const result = lines.map((l) => (allBulleted ? l.slice(2) : l.startsWith('• ') ? l : `• ${l}`)).join('\n');
  update(text.slice(0, lineStart) + result + text.slice(lineEnd), lineStart, lineStart + result.length);
};

const buttons = computed(() => [
  { key: 'bold', icon: 'fa6-solid:bold', action: () => wrap('<b>', '</b>') },
  { key: 'italic', icon: 'fa6-solid:italic', action: () => wrap('<i>', '</i>') },
  { key: 'underline', icon: 'fa6-solid:underline', action: () => wrap('<u>', '</u>') },
  { key: 'link', icon: 'fa6-solid:link', action: addLink },
  { key: 'list', icon: 'fa6-solid:list-ul', action: addList },
]);
</script>

<template>
  <div>
    <div class="flex gap-1 mb-1">
      <button v-for="b in buttons" :key="b.key" type="button" :title="$t(`contract_block.editor_${b.key}`)"
        :aria-label="$t(`contract_block.editor_${b.key}`)"
        class="w-8 h-8 rounded border border-slate-300 bg-white text-slate-600 hover:bg-slate-100"
        @click="b.action">
        <Icon :name="b.icon" />
      </button>
    </div>
    <textarea ref="textarea" :value="modelValue" :rows="rows" required
      class="w-full p-2 rounded border border-slate-300 bg-white text-sm text-slate-700 focus:outline-none focus:ring-2 focus:ring-sky-400"
      @input="emit('update:modelValue', $event.target.value)"></textarea>
    <p class="mt-2 mb-1 text-xs font-medium text-slate-500">{{ $t('contract_block.editor_preview') }}</p>
    <div class="p-2 rounded border border-slate-200 bg-slate-50 text-sm text-slate-700 whitespace-pre-line min-h-[3rem] [&_a]:text-sky-600 [&_a]:underline"
      v-html="previewHtml"></div>
  </div>
</template>
