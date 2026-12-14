import { computed, unref } from 'vue';
import { useI18n } from 'vue-i18n';

// Camp «nucli» de l'adreça per a una explotació: només es mostra si l'explotació
// el té activat. L'etiqueta és sempre el literal i18n; l'explotació només aporta el valor per defecte.
// `exploitation` pot ser un valor, una ref o una funció (getter).
export const useNucli = (exploitation) => {
  const { t } = useI18n();
  const resolve = () => {
    const value = typeof exploitation === 'function' ? exploitation() : unref(exploitation);
    return value || null;
  };
  const enabled = computed(() => !!resolve()?.nucli_enabled);
  const label = computed(() => t('address_block.nucli'));
  const defaultValue = computed(() => (resolve()?.nucli_default || '').trim());
  return { enabled, label, defaultValue };
};
