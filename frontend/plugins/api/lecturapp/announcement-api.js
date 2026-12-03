// plugins/api/lecturapp/announcement-api.js
// Avisos de la LecturApp: els administradors els envien a l'app de lectures
export default defineNuxtPlugin(nuxtApp => {
  const entity = '/lecturapp/announcements/';
  const provideName = 'AppAnnouncementApiService';

  const { $apiManager } = useNuxtApp();
  const config = useRuntimeConfig();
  const apiHost = config.public.apiHost;

  const getAll = async (page = 1) => $apiManager.fetch(`${apiHost}${entity}?page=${page}`, 'GET');
  const create = async (data) => $apiManager.fetch(`${apiHost}${entity}`, 'POST', data);
  const update = async (id, data) => $apiManager.fetch(`${apiHost}${entity}${id}/`, 'PATCH', data);
  const remove = async (id) => $apiManager.fetch(`${apiHost}${entity}${id}/`, 'DELETE');
  const getPermissions = async () => $apiManager.fetch(`${apiHost}${entity}permissions/`, 'GET');

  nuxtApp.provide(provideName, { getAll, create, update, remove, getPermissions });
});
