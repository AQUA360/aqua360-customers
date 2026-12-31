// plugins/services/order/order-type-api.js
export default defineNuxtPlugin(nuxtApp => {
    const entity = '/documentmanager/';
    const provideName = 'DocumentManagerApiService';
  
  
    const { $apiManager } = useNuxtApp()
    const config = useRuntimeConfig();
    const apiHost = config.public.apiHost;

    
    const getDetail = async (id) => {
        const apiUrl = `${apiHost}${entity}document/${id}/`;
    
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

    const viewDocument = async (id, suppressToast = false) => {
      const apiUrl = `${apiHost}${entity}view-document/${id}/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'GET', null, null, suppressToast)
        if (response) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    const deleteItems = async (data) => {
      const apiUrl = `${apiHost}${entity}delete-document/`;

      try {
        const response = await $apiManager.fetch(apiUrl, 'POST', data);
        return true;
  
      } catch (error) {
        throw error;
      }
    }

    const downloadDocuments = async (data) => {
      const apiUrl = `${apiHost}${entity}download-documents/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'POST', data);
        if (response) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    const downloadSinglePdfDocument = async (data) => {
      const apiUrl = `${apiHost}${entity}download-single-pdf-document/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'POST', data);
        if (response) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }
  
    // Previsualització del document d'identitat emmascarat: es desa temporalment al servidor i la
    // pujada definitiva envia només el token (dni_preview_token).
    const previewDni = async (file) => {
      const formData = new FormData();
      formData.append('file', file);
      // Sense toast d'error: si falla, el client ho gestiona (p. ex. sense permís de previsualització, la pujada continua).
      return await $apiManager.fetch(`${apiHost}${entity}dni-preview/`, 'POST', formData, null, true);
    }

    const getDniPreview = async (token) => {
      return await $apiManager.fetch(`${apiHost}${entity}dni-preview/${token}/`, 'GET');
    }

    const discardDniPreview = async (token) => {
      return await $apiManager.fetch(`${apiHost}${entity}dni-preview/${token}/`, 'DELETE', null, null, true);
    }

    const apiService = {
      previewDni,
      getDniPreview,
      discardDniPreview,
      getDetail,
      viewDocument,
      deleteItems,
      downloadDocuments,
      downloadSinglePdfDocument,
    };
  
    nuxtApp.provide(provideName, apiService);
  });
  