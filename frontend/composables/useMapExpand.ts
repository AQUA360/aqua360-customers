import { ref, watch, nextTick, onBeforeUnmount, type Ref } from 'vue';

// Amplia un mapa Leaflet a pantalla completa (superposició fixa) i el torna al
// seu lloc. `onResize` s'executa un cop, quan el layout ja és estable (el mapa es reconstrueix).
// Esc el tanca i, mentre és obert, la pàgina no fa scroll.
export function useMapExpand(onResize: () => void): { expanded: Ref<boolean>; toggle: () => void } {
  const expanded = ref(false);

  const onKey = (e: KeyboardEvent) => {
    if (e.key === 'Escape') expanded.value = false;
  };

  watch(expanded, async (value) => {
    if (typeof window === 'undefined') return;
    if (value) window.addEventListener('keydown', onKey);
    else window.removeEventListener('keydown', onKey);
    document.body.style.overflow = value ? 'hidden' : '';
    await nextTick();
    // Esperem que el navegador acabi el layout de la superposició abans de reconstruir el mapa
    await new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
    onResize();
  });

  onBeforeUnmount(() => {
    if (typeof window === 'undefined') return;
    window.removeEventListener('keydown', onKey);
    if (expanded.value) document.body.style.overflow = '';
  });

  return { expanded, toggle: () => { expanded.value = !expanded.value; } };
}
