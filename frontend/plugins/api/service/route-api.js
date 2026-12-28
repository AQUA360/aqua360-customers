// plugins/services/service/route-api.js
export default defineNuxtPlugin(nuxtApp => {
  const entity = '/service/route/';
  const provideName = 'RouteApiService';

  const { $apiManager } = useNuxtApp()
  const config = useRuntimeConfig();
  const apiHost = config.public.apiHost;

  const getData = async (searchQuery = '', filters = [], page = 1, sort = null, desc = false) => {
    let apiUrl = apiHost + entity + '?search=' + encodeURIComponent(searchQuery) + `&page=${page}`;


    // Afegir els filtres a la URL
    let filtersValues = [];
    if (filters.length > 0) {
      filters.map(filter => {
        filtersValues.push(filter);
      })
    }

    if (filtersValues.length > 0) {
      apiUrl += `&status=${filtersValues.join(',')}`;
    }

    if (sort) {
      apiUrl += `&ordering=${desc ? '-' : ''}${sort}`;
    }

    let exploitation_id = localStorage.getItem('exploitation');
    if (exploitation_id) {
      apiUrl += `&exploitation=${exploitation_id}`;
    }

    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      if (response.results) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  // Totes les rutes (sense paginar) per als selectors de filtre
  const getAllForFilter = async () => {
    let exploitation_id = localStorage.getItem('exploitation');
    let apiUrl = `${apiHost}${entity}?page_size=200&ordering=token`;
    if (exploitation_id) {
      apiUrl += `&exploitation=${exploitation_id}`;
    }
    const all = [];
    while (apiUrl) {
      const response = await $apiManager.fetch(apiUrl, 'GET');
      all.push(...(response.results || []));
      apiUrl = response.next;
    }
    return all;
  }

  const createRoute = async (data) => {
    let apiUrl = `${apiHost}${entity}`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const updateRoute = async (data) => {
    let apiUrl = `${apiHost}${entity}${data.id}/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'PUT', data, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const deleteRoute = async (id) => {
    let apiUrl = `${apiHost}${entity}${id}/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'DELETE')
      return response;

    } catch (error) {
      throw error;
    }
  }

  const getDetail = async (id) => {
    let apiUrl = `${apiHost}${entity}${id}/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      if (response) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const getRoutePositions = async (routeId) => {
    const apiUrl = `${apiHost}/service/route-position/?route=${routeId}`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      if (response.results) {
        return response.results;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const getAllRoutePositions = async (searchQuery = '', page = 1, sort = null, desc = false, routeId = null) => {
    let apiUrl = `${apiHost}/service/route-position/?search=${encodeURIComponent(searchQuery)}&page=${page}`;

    if (sort) {
      apiUrl += `&ordering=${desc ? '-' : ''}${sort}`;
    }

    if (routeId) {
      apiUrl += `&route=${routeId}`;
    }

    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      if (response.results) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const checkPositionOccupied = async (routeId, position) => {
    const apiUrl = `${apiHost}/service/route-position/check_position/?route=${routeId}&position=${position}`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      // { occupied, occupant: { id, token, address } | null }
      return { occupied: !!response?.occupied, occupant: response?.occupant || null };
    } catch (error) {
      console.error('Error checking position occupancy:', error);
      return { occupied: false, occupant: null };
    }
  }

  // Totes les posicions de la ruta amb coordenades, en ordre (per al mapa).
  // Amb { around, count, exclude }: només les `count` d'abans i les d'després
  // del número de posició `around` (mapa petit de l'edició d'una posició).
  const getRoutePositionsMap = async (routeId, { around = null, count = null, exclude = null } = {}) => {
    const params = new URLSearchParams({ route: routeId });
    if (around !== null && around !== undefined) params.set('around', around);
    if (count) params.set('count', count);
    if (exclude) params.set('exclude', exclude);
    const apiUrl = `${apiHost}/service/route-position/map/?${params}`;
    return await $apiManager.fetch(apiUrl, 'GET');
  }

  const getOccupiedPositions = async (routeId) => {
    const apiUrl = `${apiHost}/service/route-position/?route=${routeId}&page_size=5000&fields=position`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      return response;
    } catch (error) {
      console.error('Error fetching occupied positions:', error);
      return { last_position: 0, available_positions: [], results: [] };
    }
  }

  const getRoutePosition = async (id) => {
    let apiUrl = `${apiHost}/service/route-position/${id}/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      if (response) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const createRoutePosition = async (data) => {
    let apiUrl = `${apiHost}/service/route-position/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const updateRoutePosition = async (data) => {
    let apiUrl = `${apiHost}/service/route-position/${data.id}/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'PUT', data, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  // Assigna punts a una posició de ruta: un a un, per finca o per bateria
  // (tots els punts de la bateria a la mateixa posició).
  // data: { supply_point_ids, property_ids, cluster_ids, position_id | route_id + position, name }
  const assignSupplyPoints = async (data) => {
    const apiUrl = `${apiHost}/service/route-position/assign-supply-points/`;
    return await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' });
  }

  const moveRoutePosition = async (id, newPosition, routeId) => {
    let apiUrl = `${apiHost}/service/route-position/${id}/move/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'POST', { new_position: newPosition, route_id: routeId }, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error movent la posició de ruta');
      }
    } catch (error) {
      throw error;
    }
  }

  const deleteRoutePosition = async (id) => {
    let apiUrl = `${apiHost}/service/route-position/${id}/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'DELETE')
      return response;

    } catch (error) {
      throw error;
    }
  }

  const getZone = async (id) => {
    let apiUrl = `${apiHost}/service/route-zone/${id}/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      if (response) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const getRouteZones = async (exploitation_id = null) => {
    let apiUrl = `${apiHost}/service/route-zone/`;
    /* if (exploitation_id) {
      apiUrl += `?exploitation=${exploitation_id}`
    } */

    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      if (response.results) {
        return response.results;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const createZone = async (data) => {
    let apiUrl = `${apiHost}/service/route-zone/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'POST', JSON.stringify(data));
      if (response) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const updateZone = async (data) => {
    let apiUrl = `${apiHost}/service/route-zone/${data.id}/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'PUT', JSON.stringify(data));
      if (response) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const exportRoutePositions = async (routeId) => {
    const apiUrl = `${apiHost}${entity}${routeId}/export-positions/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'POST', { async: true }, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const exportRouteSupplyPoints = async (routeId) => {
    const apiUrl = `${apiHost}${entity}${routeId}/export-supply-points/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'POST', {}, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const getRouteSupplyPoints = async (
    routeId,
    page = 1,
    pageSize = 20,
    statusIds = [],
    contractStatusIds = [],
    ordering = null
  ) => {
    let apiUrl = `${apiHost}${entity}${routeId}/supply-points/?page=${page}&page_size=${pageSize}`;

    if (statusIds?.length > 0) {
      apiUrl += `&status=${statusIds.join(',')}`;
    }
    if (contractStatusIds?.length > 0) {
      apiUrl += `&contract_status=${contractStatusIds.join(',')}`;
    }
    if (ordering) {
      apiUrl += `&ordering=${encodeURIComponent(ordering)}`;
    }

    try {
      const response = await $apiManager.fetch(apiUrl, 'GET');
      if (response?.results) {
        return response;
      }
      throw new Error('Error estructura `results` no trobat');
    } catch (error) {
      throw error;
    }
  }

  const getPermissions = async () => {
    const apiUrl = `${apiHost}${entity}permissions/`;
    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      if (response) {
        return response;
      } else {
        throw new Error('Error no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  // Afegir un carrer sencer a la ruta: previsualització i confirmació amb el mateix cos
  // { street_id, number_from, number_to, parity, order, group_by, insert_at, assigned }
  const addStreetPreview = async (routeId, data) => {
    const apiUrl = `${apiHost}${entity}${routeId}/add-street/preview/`;
    return await $apiManager.fetch(apiUrl, 'POST', JSON.stringify(data), { 'Content-Type': 'application/json' });
  }

  const addStreet = async (routeId, data) => {
    const apiUrl = `${apiHost}${entity}${routeId}/add-street/`;
    return await $apiManager.fetch(apiUrl, 'POST', JSON.stringify(data), { 'Content-Type': 'application/json' });
  }

  // Importació de rutes des d'Excel/CSV
  const downloadImportTemplate = async () => {
    const apiUrl = `${apiHost}${entity}import/template/`;
    const authToken = localStorage.getItem('auth_token') || '';
    const response = await fetch(apiUrl, {
      method: 'GET',
      headers: { 'Authorization': `Token ${authToken}` }
    });

    if (!response.ok) {
      const errorData = await response.json().catch(() => ({}));
      throw new Error(errorData.error || errorData.detail || 'Error descarregant la plantilla');
    }

    const blob = await response.blob();
    const blobUrl = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = blobUrl;
    link.download = 'route_import_template.xlsx';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(() => URL.revokeObjectURL(blobUrl), 250);
  }

  const buildImportFormData = (file, mode) => {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('mode', mode);
    return formData;
  }

  const importPreview = async (file, mode = 'append') => {
    const apiUrl = `${apiHost}${entity}import/preview/`;
    return await $apiManager.fetch(apiUrl, 'POST', buildImportFormData(file, mode));
  }

  const importConfirm = async (file, mode = 'append') => {
    const apiUrl = `${apiHost}${entity}import/confirm/`;
    return await $apiManager.fetch(apiUrl, 'POST', buildImportFormData(file, mode));
  }

  const apiService = {
    getData,
    getAllForFilter,
    getDetail,
    createRoute,
    updateRoute,
    deleteRoute,
    getZone,
    getRoutePositions,
    getAllRoutePositions,
    exportRoutePositions,
    exportRouteSupplyPoints,
    getRouteSupplyPoints,
    getOccupiedPositions,
    getRoutePositionsMap,
    checkPositionOccupied,
    getRoutePosition,
    createRoutePosition,
    updateRoutePosition,
    moveRoutePosition,
    assignSupplyPoints,
    deleteRoutePosition,
    getRouteZones,
    createZone,
    updateZone,
    getPermissions,
    addStreetPreview,
    addStreet,
    downloadImportTemplate,
    importPreview,
    importConfirm
  }

  nuxtApp.provide(provideName, apiService);
});
