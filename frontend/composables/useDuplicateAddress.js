import { ref, watch } from 'vue';

// Paràmetres de número d'una adreça en edició (sortida d'AddPartialAddress): l'id si ja és desat i, si no,
// els valors (tipus, número, sufixos i final) perquè l'avís surti abans de desar la ubicació.
export function numberParamsFromAddress(a) {
  if (a?.streetNumberId) return { street_number: a.streetNumberId };
  if (!a?.streetNumberType) return { street_number: null };
  return {
    street_number: null,
    number_type: a.streetNumberType,
    number: a.streetNumberNumber,
    number_end: a.streetNumberEnd,
    number_suffix: a.streetNumberSuffix,
    number_end_suffix: a.streetNumberEndSuffix,
  };
}

// Avís no bloquejant d'adreça repetida: crida el servei amb un debounce curt cada cop que canvien els paràmetres.
// `params` és un ref/computed amb {street, street_number, ...}; sense carrer o número (id o valors) no es consulta.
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
    if (!value?.street || !(value.street_number || (value.number_type && value.number))) {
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
