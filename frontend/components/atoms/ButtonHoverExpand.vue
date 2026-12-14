<script setup>
// Botó de només icona que, en passar-hi per sobre (o amb el focus de teclat),
// desplega el text al costat de la icona i l'amaga en sortir-ne.
// El clic arriba al pare com a @click (el listener passa al <button>).
const props = defineProps({
  icon: { type: String, required: true },
  label: { type: String, required: true },
  // Si no es dona, el tooltip és el mateix text
  title: { type: String, default: null },
  // Classes de color en repòs i en passar-hi per sobre
  color: { type: String, default: 'text-slate-400' },
  hoverColor: { type: String, default: 'hover:text-sky-600' },
});
</script>

<template>
  <button type="button" :title="title ?? label"
    :class="['group/act inline-flex items-center p-1 hover:bg-slate-100 rounded transition-colors', color, hoverColor]">
    <Icon :name="icon" />
    <span
      class="grid grid-cols-[0fr] opacity-0 transition-[grid-template-columns,opacity,margin] duration-500 ease-in-out group-hover/act:ml-1 group-hover/act:grid-cols-[1fr] group-hover/act:opacity-100 group-focus-visible/act:ml-1 group-focus-visible/act:grid-cols-[1fr] group-focus-visible/act:opacity-100">
      <span class="min-w-0 overflow-hidden whitespace-nowrap text-xs font-medium">{{ label }}</span>
    </span>
  </button>
</template>
