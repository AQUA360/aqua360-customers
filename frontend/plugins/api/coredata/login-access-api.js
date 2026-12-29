// plugins/api/coredata/login-access-api.js
// Control d'accés per dispositiu i adreça IP: llistat, decisions (aprovar o bloquejar) i historial de logins.
// Només per als superusuaris; els rangs dels usuaris restringits (network) són de només lectura.
export default defineNuxtPlugin(nuxtApp => {
  const entity = '/coredata/login-access/';
  const eventEntity = '/coredata/login-event/';
  const provideName = 'LoginAccessApiService';

  const { $apiManager } = useNuxtApp();
  const config = useRuntimeConfig();
  const apiHost = config.public.apiHost;

  const getAll = async (searchQuery = '', page = 1, filters = {}) => {
    const params = new URLSearchParams({ search: searchQuery, page: String(page) });
    if (filters.status) params.append('status', filters.status);
    if (filters.kind) params.append('kind', filters.kind);
    if (filters.user) params.append('user', filters.user);
    return $apiManager.fetch(`${apiHost}${entity}?${params.toString()}`, 'GET');
  };

  // Historial de logins, intents, logouts i finals de sessió (només lectura)
  const getEvents = async (searchQuery = '', page = 1, filters = {}) => {
    const params = new URLSearchParams({ search: searchQuery, page: String(page) });
    for (const name of ['event', 'outcome', 'channel', 'user', 'login_access', 'date_from', 'date_to']) {
      if (filters[name]) params.append(name, filters[name]);
    }
    return $apiManager.fetch(`${apiHost}${eventEntity}?${params.toString()}`, 'GET');
  };

  // Estat del control: actiu i aprovació activa o mode d'aprenentatge
  const getMode = async () => $apiManager.fetch(`${apiHost}${entity}mode/`, 'GET');

  const approve = async (id) => $apiManager.fetch(`${apiHost}${entity}${id}/approve/`, 'POST');

  const block = async (id) => $apiManager.fetch(`${apiHost}${entity}${id}/block/`, 'POST');

  nuxtApp.provide(provideName, {
    getAll,
    getEvents,
    getMode,
    approve,
    block,
  });
});
