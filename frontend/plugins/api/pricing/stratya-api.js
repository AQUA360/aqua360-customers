// Plugin de client «stratya_extern» (backend). Si el servidor no el porta, `getStatus` retorna enabled:false.
export default defineNuxtPlugin(nuxtApp => {
  const entity = '/stratya_extern/';
  const provideName = 'StratyaApiService';

  const { $apiManager } = useNuxtApp();
  const config = useRuntimeConfig();
  const apiHost = config.public.apiHost;

  // Sense plugin (404), sense permisos (403) o amb error: el bloc simplement no es mostra.
  const getStatus = async () => {
    try {
      const response = await $apiManager.fetch(`${apiHost}${entity}status/`, 'GET', null, null, true);
      return {
        enabled: !!response?.enabled,
        client: response?.client ?? null,
        title: response?.title ?? '',
        description: response?.description ?? '',
      };
    } catch (error) {
      return { enabled: false, client: null, title: '', description: '' };
    }
  };

  // GET en viu a l'ERP: només quan l'usuari ho demana.
  const getStructure = async () => {
    const response = await $apiManager.fetch(`${apiHost}${entity}structure/`, 'GET');
    if (!Array.isArray(response?.results)) {
      throw new Error('Error estructura `results` no trobat');
    }
    return response;
  };

  nuxtApp.provide(provideName, { getStatus, getStructure });
});
