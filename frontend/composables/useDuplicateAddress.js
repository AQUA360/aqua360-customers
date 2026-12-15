import { ref, watch } from 'vue';

// Avís no bloquejant d'adreça repetida: crida el servei amb un debounce curt cada cop que canvien els paràmetres.
// `params` és un ref/computed amb {street, street_number, ...}; sense carrer o número no es consulta.
export function useDuplicateAddress(service, params, delay = 400) {
  const count = ref(0);
  const duplicates = ref([]);
  let timer = null;
  let seq = 0;

  const clear = () => {
    count.value = 0;
    duplicates.value = [];
  };

  watch(params, (value) => {
    clearTimeout(timer);
    const current = ++seq;
    if (!value?.street || !value?.street_number) {
      clear();
      return;
    }
    clear(); // no mostrar els duplicats de l'adreça anterior mentre es consulta la nova
    timer = setTimeout(async () => {
      try {
        const result = await service.checkDuplicateAddress(value);
        if (current !== seq) return; // resposta antiga
        count.value = result?.count || 0;
        duplicates.value = result?.duplicates || [];
      } catch (error) {
        if (current === seq) clear();
      }
    }, delay);
  }, { deep: true, immediate: true });

  return { count, duplicates };
}
