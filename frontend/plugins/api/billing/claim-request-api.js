// plugins/services/order/order-type-api.js
export default defineNuxtPlugin(nuxtApp => {
  const entity = '/claimrequest/claim-request/';
  const provideName = 'ClaimRequestApiService';


  const { $apiManager } = useNuxtApp()
  const config = useRuntimeConfig();
  const apiHost = config.public.apiHost;

  const getAll = async (searchQuery = '', filters = [], page = 1, sort = null, desc = false, 
    step_ids = [], contract_id = null, person_id = null, is_communication = false) => {
    let apiUrl = apiHost + entity + '?search=' + encodeURIComponent(searchQuery) + `&page=${page}`;

    if (sort) {
      apiUrl += `&ordering=${desc ? '-' : ''}${sort}`;
    }

    if (filters?.length > 0) {
      apiUrl += `&status=${filters.join(',')}`;
    }

    if (step_ids?.length > 0) {
      apiUrl += `&step=${step_ids.join(',')}`;
    }

    if (contract_id) {
      apiUrl += `&contract=${contract_id}`;
    }

    if (is_communication) {
      apiUrl += `&is_communication=true`;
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


  const getAllSteps = async (searchQuery = '', filters = [], page = 1, sort = null, desc = false) => {
    let apiUrl = apiHost + '/claimrequest/claim-request-step-template/' + '?search=' + encodeURIComponent(searchQuery) + `&page=${page}`;

    if (sort) {
      apiUrl += `&ordering=${desc ? '-' : ''}${sort}`;
    }

    if (filters?.length > 0) {
      apiUrl += `&status=${filters.join(',')}`;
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




  // Server-side export (async). Mirrors getAll's filters/search/sort but POSTs
  // to `{entity}export/` so the backend builds the full, filter-aware XLSX as a
  // background task, returning `{ task_id }`. Same args as getAll (no page).
  const exportData = async (searchQuery = '', filters = [], sort = null, desc = false,
    step_ids = [], contract_id = null, person_id = null, is_communication = false, columns = []) => {
    return $apiManager.exportTable(entity, {
      searchQuery, filters, sort, desc, columns,
      extraParams: { step: step_ids, contract: contract_id, is_communication: is_communication ? 'true' : null }
    });
  }

  const getDetail = async (id) => {
    const apiUrl = `${apiHost}${entity}${id}/`;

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

  const save = async (data) => {
    let apiUrl = `${apiHost}${entity}`;
    try {
      const method = data.id ? 'PUT' : 'POST';
      if (method == 'PUT') {
        apiUrl += data.id + '/';
      }
      const response = await $apiManager.fetch(apiUrl, method, data, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error no trobat');
      }
    } catch (error) {
      throw error;
    }

  }
  
  // Una gestió no s'esborra: es cancel·la (queda visible com a cancel·lada)
  const cancelClaimRequest = async (id) => {
    const apiUrl = `${apiHost}${entity}${id}/cancel/`;
    return await $apiManager.fetch(apiUrl, 'POST', {}, { 'Content-Type': 'application/json' });
  }

  const deleteItem = async (id) => {
    const apiUrl = `${apiHost}${entity}${id}/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'DELETE');
      return true;

    } catch (error) {
      throw error;
    }
  };

  const getClaimRequestTemplates = async () => {
    const apiUrl = `${apiHost}/claimrequest/claim-request-template/`;
    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      return response;
    } catch (error) {
      throw error;
    }
  }

  const getClaimRequestStepTemplateDetail = async ( id ) => {
    const apiUrl = `${apiHost}/claimrequest/claim-request-step-template/${id}/`;
    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      if (response) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    }
    catch (error) {
      throw error
    }
  }

  const getClaimRequestStepTemplates = async ( claim_request_template_id = null ) => {
    let apiUrl = `${apiHost}/claimrequest/claim-request-step-template/`;
    if (claim_request_template_id) {
      apiUrl += `?template=${claim_request_template_id}`;
    }
    
    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      return response;
    }
    catch (error) {
      throw error
    }
  }

  const getClaimStepsData = async (request_id) => {
    let apiUrl = apiHost + `/claimrequest/claim-request/${request_id}/steps/`;

    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      return response;
      
    } catch (error) {
      throw error;
    }
  }

  const getClaimStepDetail = async (id) => {
    const apiUrl = `${apiHost}/claimrequest/claim-request-step/${id}/`;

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

  const saveClaimStep = async (data) => {
    let apiUrl = `${apiHost}/claimrequest/claim-request-step/`;
    try {
      const method = data.id ? 'PUT' : 'POST';
      if (method == 'PUT') {
        apiUrl += data.id + '/';
      }
      const response = await $apiManager.fetch(apiUrl, method, data, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error no trobat');
      }
    } catch (error) {
      throw error;
    }

  }

  const saveClaimStepTemplate = async (data) => {
    let apiUrl = `${apiHost}/claimrequest/claim-request-step-template/`;
    try {
      const method = data.id ? 'PUT' : 'POST';
      if (method == 'PUT') {
        apiUrl += data.id + '/';
      }
      const response = await $apiManager.fetch(apiUrl, method, data, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error no trobat');
      }
    } catch (error) {
      throw error;
    }

  }

  const getClaimExcelFile = async (id) => {
    const apiUrl = `${apiHost}/claimrequest/claim-request-excel-generate/${id}/`;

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

  // El servidor genera el PDF en segon pla: es demana la tasca i se'n consulta l'estat
  // fins que és llest. Torna el PDF com a Blob, igual que abans, perquè les pantalles
  // que el baixen no han de canviar.
  const downloadClaimDocument = async (data) => {
    const apiUrl = `${apiHost}/claimrequest/download-claim-document/${data.id}/`;
    const pollEveryMs = 2000;
    const maxWaitMs = 15 * 60 * 1000;

    const task = await $apiManager.fetch(apiUrl, 'PUT', data, { 'Content-Type': 'application/json' });
    if (!task?.task_id) {
      throw new Error('Error: el servidor no ha tornat cap tasca');
    }

    const startedAt = Date.now();
    while (Date.now() - startedAt < maxWaitMs) {
      await new Promise(resolve => setTimeout(resolve, pollEveryMs));
      const result = await $apiManager.fetch(`${apiUrl}?task_id=${encodeURIComponent(task.task_id)}`, 'GET');
      if (result?.status === 'SUCCESS' && result.pdf) {
        const bytes = Uint8Array.from(atob(result.pdf), (c) => c.charCodeAt(0));
        return new Blob([bytes], { type: 'application/pdf' });
      }
      if (result?.status === 'FAILURE' || result?.error) {
        throw new Error(result?.error || 'Error generant el PDF');
      }
    }
    throw new Error('Temps d\'espera esgotat generant el PDF');
  }

  const updateClaimRequestNextStep = async (id) => {
    const apiUrl = apiHost + `/claimrequest/claim-request-next-step/${id}/`;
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

  const getClaimData = async (data, task_id = null) => {
    let apiUrl = apiHost + `/claimrequest/claim-request-data/`;
    if (task_id) {
      apiUrl += `?task_id=${task_id}`;
    }
    try {
      let response;
      if (task_id) {
        response = await $apiManager.fetch(apiUrl, 'GET')
      } else {
        response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' })
      }
      if (response) {
        return response;
      } else {
        throw new Error('Error no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const getContractsClaimRequest = async (payload) => {
    const apiUrl = `${apiHost}${entity}get-contracts-claim-request/`;
    try {
      let data = payload;
      if (data.file) {
        const formData = new FormData();
        formData.append('file', data.file);
        formData.append('claim_request_id', data.claim_request_id);
        data = formData;
      }
      const response = await $apiManager.fetch(apiUrl, 'POST', data)
        if (response) {
          return response;
        } else {
          throw new Error('Error no trobat');
        }
      } catch (error) {
        throw error;
      }
  }

  const saveDocumentationFile = async (data) => {
    let apiUrl = `${apiHost}/claimrequest/claim-request-step/step-documentation/`;
    try {
      const formData = new FormData();
      formData.append('document', data.document);
      formData.append('claim_request_step_id', data.claim_request_step_id);
      const response = await $apiManager.fetch(apiUrl, 'POST', formData)
        if (response) {
          return response;
        } else {
          throw new Error('Error no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

  const getContracts = async (id, is_juridic = null, step_id = null, contract_id = null) => {
    let apiUrl = `${apiHost}/claimrequest/claim-request/${id}/contracts/`;
    if (is_juridic !== null) {
      apiUrl += `?is_juridic=${is_juridic}`;
    }
    if (step_id) {
      apiUrl += `${apiUrl.includes('?') ? '&' : '?'}step=${step_id}`;
    }
    if (contract_id) {
      apiUrl += `${apiUrl.includes('?') ? '&' : '?'}contract=${contract_id}`;
    }
    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      // mirem que tingui el camp results
      if (response.results) {
        return response;
      } else {
        throw new Error('Error estructura `results` no trobat');
      }
    } catch (error) {
      throw error;
    }
  } 

  /**
   * Marca contractes com a vulnerables
   * @param {Object} data - Dades de la petició
   * @param {number} data.request_id - ID de la reclamació
   * @param {Array<number>} data.contract_ids - Array d'IDs dels contractes a marcar com a vulnerables
   * @returns {Promise<Object>} - Resposta de l'API amb els contractes marcats
   * @throws {Error} - Error si la petició falla
   */
  const markContractsAsVulnerable = async (data) => {
    const apiUrl = `${apiHost}/claimrequest/claim-request-manage/mark-contracts-vulnerable/`;
    try {
      const response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  /**
   * Exporta a Excel els contractes d'un llistat de reclamació i el detall de les seves
   * factures (va a la cua de descàrregues)
   * @param {Array<number>} contract_ids - IDs dels contractes, en l'ordre del llistat
   * @param {Object} scope - Abast del llistat: `{ claim_request_id }` o, en crear la gestió,
   *   `{ filter_task_id, exclude_payment_ids }`
   * @returns {Promise<Object>} - `{ task_id, export_job_id }`
   */
  const exportContracts = async (contract_ids, scope) => {
    const apiUrl = `${apiHost}/claimrequest/claim-request-manage/contracts-export/`;
    // Nom per a la cua de descàrregues (el fixa useServerExport).
    const export_name = $apiManager.pendingExportName || null;
    return await $apiManager.fetch(apiUrl, 'POST', { contract_ids, export_name, ...scope }, { 'Content-Type': 'application/json' })
  }

  /**
   * Actualitza un step d'una reclamació
   * @param {Object} data - Dades de la petició
   * @param {number} data.id - ID del claim-request-step
   * @param {string} data.action_date_at - Data de l'acció realitzada
   * @returns {Promise<Object>} - Resposta de l'API amb el step actualitzat
   * @throws {Error} - Error si la petició falla
   */
  const updateClaimRequestStep = async (data) => {
    const apiUrl = `${apiHost}/claimrequest/claim-request-step/${data.id}/`;
    try {
      const response = await $apiManager.fetch(apiUrl, 'PUT', data, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const getClaimRequestOrders = async (claim_request_id, order_type_token) => {
    const apiUrl = `${apiHost}/order/order/?claim_request=${claim_request_id}&type_token=${order_type_token}`;
    try {
      const response = await $apiManager.fetch(apiUrl, 'GET')
      return response;
    }
    catch (error) {
      throw error
    }
  }

  /**
   * Exclou contractes i els seus pagaments d'una reclamació
   * @param {Object} data - Dades de la petició
   * @param {number} data.request_id - ID de la reclamació
   * @param {number} [data.contract_id] - ID d'un contracte a excloure
   * @param {number[]} [data.contract_ids] - IDs de diversos contractes a excloure
   * @param {number[]} [data.holder_ids] - IDs de titulars: se n'exclouen tots els contractes
   * @param {boolean} [data.include] - Tornar a incloure en lloc d'excloure
   * @returns {Promise<Object>} - Resposta de l'API
   * @throws {Error} - Error si la petició falla
   */
  const excludeContract = async (data) => {
    const apiUrl = `${apiHost}/claimrequest/claim-request-manage/exclude-contract/`;
    try {
      const response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  /**
   * Envia una petició per cancel·lar contractes de manera massiva
   * @param {Object} data - Dades de la petició
   * @param {number} data.request_id - ID de la reclamació
   * @param {Array<number>} data.contracts - Array d'IDs dels contractes a cancel·lar
   * @param {string} data.cancellation_date - Data de cancel·lació en format ISO
   * @param {string} data.cancellation_reason - Motiu de la cancel·lació
   * @param {string} [data.observations] - Observacions opcionals
   * @returns {Promise<Object>} - Resposta de l'API
   * @throws {Error} - Error si la petició falla
   */
  const submitMassiveTerminationContract = async (data) => {
    const apiUrl = `${apiHost}/claimrequest/claim-request-manage/massive-termination-contract/`;
    try {
      const response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const generateExpenses = async (data) => {
    const apiUrl = `${apiHost}/claimrequest/claim-request/generate-expenses/`;
    try {
      const response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' })
      if (response) {
        return response;
      } else {
        throw new Error('Error no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const getStepExpenses = async (id, page = null) => {
    let apiUrl = `${apiHost}/claimrequest/claim-request-step/${id}/expenses/`;
    if (page) {
      apiUrl += `?page=${page}`;
    }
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

  const getPermissions = async () => {
    const apiUrl = `${apiHost}${entity}permissions/`;
    try {
      const response = await $apiManager.fetch(apiUrl,'GET')
      if (response) {
        return response;
      } else {
        throw new Error('Error no trobat');
      }
    } catch (error) {
      throw error;
    }
  }

  const apiService = {
    getAll,
    getAllSteps,
    exportData,
    getDetail,
    save,
    deleteItem,
    cancelClaimRequest,

    getClaimRequestTemplates,
    getClaimRequestStepTemplates,
    getClaimRequestStepTemplateDetail,
    saveClaimStepTemplate,
    getClaimData,

    getClaimStepsData,
    getClaimStepDetail,
    saveClaimStep,
    getStepExpenses,
    
    getClaimExcelFile,
    updateClaimRequestNextStep,
    downloadClaimDocument,

    getContracts,
    getContractsClaimRequest,
    markContractsAsVulnerable,
    exportContracts,

    updateClaimRequestStep,
    saveDocumentationFile,
    getClaimRequestOrders,
    excludeContract,

    generateExpenses,
    submitMassiveTerminationContract,
    getPermissions
  };

  nuxtApp.provide(provideName, apiService);
});
