import { computed, unref } from 'vue';
import { useI18n } from 'vue-i18n';

// Camp «nucli» de l'adreça per a una explotació: només es mostra si l'explotació
// el té activat, i el nom és el que té configurat o, si és buit, el literal per defecte.
// `exploitation` pot ser un valor, una ref o una funció (getter).
export const useNucli = (exploitation) => {
  const { t } = useI18n();
  const resolve = () => {
    const value = typeof exploitation === 'function' ? exploitation() : unref(exploitation);
    return value || null;
  };
  const enabled = computed(() => !!resolve()?.nucli_enabled);
  const label = computed(() => (resolve()?.nucli_label || '').trim() || t('address_block.nucli'));
  return { enabled, label };
};
