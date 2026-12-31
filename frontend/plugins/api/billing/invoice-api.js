// plugins/services/pricing/price-rate-api.js
import { parseAmountInput } from '~/utils/money';

export default defineNuxtPlugin(nuxtApp => {
    const entity = '/billing/invoice/';
    const provideName = 'InvoiceApiService';
  
    const {$apiManager} = useNuxtApp()
    const config = useRuntimeConfig();
    const apiHost = config.public.apiHost;
  
    // Shared query-string builder for the invoice list filters, reused by getAll() (paginated
    // list) and massiveDownload() (backend-side bulk export over the same filtered set).
    const buildInvoiceFilterQuery = (
      searchQuery = '', filters = [], contract = null,
      is_invoice = null, origin = null, billing = null,
      issue_date = null, due_date = null, serie = [],
      total_final = null, payment_type_tokens = [], line_item = null,
      total_final_range = null, person_id = null, invoice_kinds = [], person_any_id = null,
      unpaid_blocked = null,
    ) => {
      let query = 'search=' + encodeURIComponent(searchQuery);

      if (filters.length > 0) {
        query += `&status=${filters.join(',')}`;
      }

      if (contract) {
        query += `&contract=${contract}`;
      }

      if (is_invoice != null) {
        query += `&is_invoice=${is_invoice}`;
      }

      if (origin) {
        query += `&origin=${origin}`;
      }

      if (billing) {
        query += `&billing=${billing}`;
      }

      // El paràmetre és el TOTAL de la factura (etiquetat "Cerca un total
      // específic"), però s'enviava com a `left_to_pay`: es filtrava per
      // l'import pendent, de manera que cercar el total d'una factura ja
      // cobrada (pendent = 0) no trobava mai res. El backend té tots dos
      // filtres; aquí toca `total_final`.
      const total_final_value = parseAmountInput(total_final);
      if (total_final_value !== null) {
        query += `&total_final=${total_final_value}`;
      }

      if (total_final_range && (total_final_range.start_date || total_final_range.end_date)) {
        const range_start = parseAmountInput(total_final_range.start_date);
        const range_end = parseAmountInput(total_final_range.end_date);
        if (range_start !== null) {
          query += `&start_total_final_range=${range_start}`;
        }
        if (range_end !== null) {
          query += `&end_total_final_range=${range_end}`;
        }
      }

      // Cada límit del rang s'aplica per separat: una sola data també filtra
      if (issue_date?.start_date) {
        query += `&start_issue_date=${issue_date.start_date}`;
      }
      if (issue_date?.end_date) {
        query += `&end_issue_date=${issue_date.end_date}`;
      }

      if (due_date?.start_date) {
        query += `&start_due_date=${due_date.start_date}`;
      }
      if (due_date?.end_date) {
        query += `&end_due_date=${due_date.end_date}`;
      }

      if (serie.length > 0) {
        query += `&serie=${serie.join(',')}`;
      }

      if (payment_type_tokens.length > 0) {
        query += `&payment_type_tokens=${payment_type_tokens.join(',')}`;
      }

      if (person_id) {
        query += `&person=${person_id}`;
      }

      // Factures de la persona: pròpies, de contractes que té de titular o amb el seu token
      if (person_any_id) {
        query += `&person_any=${person_any_id}`;
      }

      if (invoice_kinds.length > 0) {
        query += `&invoice_kinds=${invoice_kinds.join(',')}`;
      }

      if (line_item && line_item !== '') {
        query += `&line_item=${encodeURIComponent(line_item)}`;
      }

      if (unpaid_blocked != null) {
        query += `&is_unpaid_blocked=${unpaid_blocked}`;
      }

      const exploitation_id = localStorage.getItem('exploitation');
      if (exploitation_id) {
        query += `&exploitation=${exploitation_id}`;
      }

      return query;
    }

    const getAll = async (
      searchQuery = '',filters = [] , page = 1,
      sort = null, desc = false, contract = null,
      is_invoice=null, origin=null, billing = null,
      issue_date = null, due_date = null, serie = [],
      total_final = null, payment_type_tokens = [], line_item = null,
      total_final_range = null, person_id = null, invoice_kinds = [], person_any_id = null,
      unpaid_blocked = null,
      ) => {
      let apiUrl = apiHost + entity + '?' + buildInvoiceFilterQuery(
        searchQuery, filters, contract, is_invoice, origin, billing,
        issue_date, due_date, serie, total_final, payment_type_tokens,
        line_item, total_final_range, person_id, invoice_kinds, person_any_id, unpaid_blocked,
      );

      apiUrl += `&page=${page}`;

      if (sort) {
        apiUrl += `&ordering=${desc ? '-' : ''}${sort}`;
      }

      try {
        const response = await $apiManager.fetch(apiUrl,'GET');
        if (response.results) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    // Backend-managed bulk download: sends the same list filters (as query params, like getAll)
    // plus the invoices the user excluded from the current selection; the backend gathers every
    // matching invoice (ignoring pagination), builds the zip/pdf and returns a Celery task_id to
    // poll via the existing `task-progress/<task_id>/` endpoint.
    // Despeses d'impagat: els filtres van com a objecte `{ param: valor }` i
    // s'envien tal qual a la query string, igual a la llista que a la generació.
    const buildUnpaidFeeQuery = (params = {}) => {
      const query = new URLSearchParams();
      Object.entries(params).forEach(([key, value]) => {
        if (value === null || value === undefined || value === '') return;
        if (Array.isArray(value)) {
          if (value.length) query.set(key, value.join(','));
          return;
        }
        query.set(key, String(value));
      });
      const exploitation_id = localStorage.getItem('exploitation');
      if (exploitation_id) {
        query.set('exploitation', exploitation_id);
      }
      return query.toString();
    }

    const getUnpaidFeesConfig = async () => {
      return await $apiManager.fetch(`${apiHost}${entity}unpaid-fees/config/`, 'GET');
    }

    const getUnpaidFeeInvoices = async (params = {}, page = 1) => {
      const apiUrl = `${apiHost}${entity}?${buildUnpaidFeeQuery({ ...params, page })}`;
      const response = await $apiManager.fetch(apiUrl, 'GET');
      if (!response?.results) {
        throw new Error('Error estructura `results` no trobat');
      }
      return response;
    }

    const generateUnpaidFees = async (params = {}, priceRateIds = [], excludedIds = []) => {
      const apiUrl = `${apiHost}${entity}unpaid-fees/generate/?${buildUnpaidFeeQuery(params)}`;
      return await $apiManager.fetch(apiUrl, 'POST', {
        price_rate_ids: priceRateIds,
        excluded_ids: excludedIds,
      }, { 'Content-Type': 'application/json' });
    }

    const massiveDownload = async (
      excludedIds = [], inZip = true,
      searchQuery = '', filters = [], contract = null,
      is_invoice = null, origin = null, billing = null,
      issue_date = null, due_date = null, serie = [],
      total_final = null, payment_type_tokens = [], line_item = null,
      total_final_range = null, person_id = null, invoice_kinds = [],
    ) => {
      const apiUrl = `${apiHost}${entity}massive-download/?` + buildInvoiceFilterQuery(
        searchQuery, filters, contract, is_invoice, origin, billing,
        issue_date, due_date, serie, total_final, payment_type_tokens,
        line_item, total_final_range, person_id, invoice_kinds,
      );

      try {
        const response = await $apiManager.fetch(apiUrl, 'POST', {
          excluded_ids: excludedIds,
          in_zip: inZip,
        }, { 'Content-Type': 'application/json' });
        if (response?.task_id) {
          return response;
        } else {
          throw new Error('Error: `task_id` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }


    // Summary report (one line per invoice) of the invoices matching the same filters as the list.
    // Built in the background: returns `{ task_id }`; the result carries `file_url`.
    const summaryReport = async (
      format = 'pdf', excludedIds = [],
      searchQuery = '', filters = [], contract = null,
      is_invoice = null, origin = null, billing = null,
      issue_date = null, due_date = null, serie = [],
      total_final = null, payment_type_tokens = [], line_item = null,
      total_final_range = null, person_id = null, invoice_kinds = [],
    ) => {
      const apiUrl = `${apiHost}${entity}summary-report/?` + buildInvoiceFilterQuery(
        searchQuery, filters, contract, is_invoice, origin, billing,
        issue_date, due_date, serie, total_final, payment_type_tokens,
        line_item, total_final_range, person_id, invoice_kinds,
      );
      const response = await $apiManager.fetch(apiUrl, 'POST', {
        format,
        excluded_ids: excludedIds,
      }, { 'Content-Type': 'application/json' });
      if (!response?.task_id) throw new Error('Error: `task_id` no trobat');
      return response;
    }

    // Contract reports (pending payments / billing history), as PDF or XLSX. Returns `{ file_url }`.
    const contractReport = async (kind, contractId, format = 'pdf') => {
      const response = await $apiManager.fetch(`${apiHost}${entity}contract-${kind}-report/`, 'POST', {
        contract: contractId,
        format,
      }, { 'Content-Type': 'application/json' });
      if (!response?.file_url) throw new Error('Error: `file_url` no trobat');
      return response;
    }
    const contractUnpaidReport = (contractId, format = 'pdf') => contractReport('unpaid', contractId, format);
    const contractHistoryReport = (contractId, format = 'pdf') => contractReport('history', contractId, format);

    // Server-side export (async). Mirrors getAll's filters/search/sort but POSTs
    // to `{entity}export/` so the backend builds the full, filter-aware XLSX as a
    // background task, returning `{ task_id }`. Same args as getAll (no page).
    const exportData = async (
      searchQuery = '', filters = [],
      sort = null, desc = false, contract = null,
      is_invoice = null, origin = null, billing = null,
      issue_date = null, due_date = null, serie = [],
      total_final = null, payment_type_tokens = [], line_item = null,
      total_final_range = null, person_id = null, columns = [], unpaid_blocked = null,
    ) => {
      const exploitation_id = localStorage.getItem('exploitation');
      const extraParams = {
        contract,
        is_invoice: is_invoice != null ? is_invoice : null,
        origin,
        billing,
        left_to_pay: total_final && total_final !== '' ? total_final.replace(',', '.') : null,
        start_total_final_range: total_final_range?.start_date || null,
        end_total_final_range: total_final_range?.end_date || null,
        serie,
        payment_type_tokens,
        person: person_id,
        line_item: line_item && line_item !== '' ? line_item : null,
        is_unpaid_blocked: unpaid_blocked,
        exploitation: exploitation_id || null,
      };
      if (issue_date && issue_date.start_date && issue_date.end_date) {
        extraParams.start_issue_date = issue_date.start_date;
        extraParams.end_issue_date = issue_date.end_date;
      }
      if (due_date && due_date.start_date && due_date.end_date) {
        extraParams.start_due_date = due_date.start_date;
        extraParams.end_due_date = due_date.end_date;
      }
      return $apiManager.exportTable(entity, { searchQuery, filters, sort, desc, columns, extraParams });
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
    
    const getExpiredInvoices = async () => {
      const apiUrl = `${apiHost}${entity}?expired=true`;

      try {
        const response = await $apiManager.fetch(apiUrl,'GET');

        if (response) {
          return response;
        } else {
          throw new Error('Error no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    const getInvoiceByCustomerToken = async (searchQuery = '', filters = [] , page = 1, payment_bank_final = null) => {
      let apiUrl = apiHost + entity + '?search=' + encodeURIComponent(searchQuery) + `&page=${page}`;

      if (payment_bank_final) {
        apiUrl += `&payment_bank_final=${payment_bank_final}`;
      }
  
      let filtersValues = [];
      if (filters.length > 0) {
        filters.map(filter => {
          filtersValues.push(filter);
        })
      }
  
      if (filtersValues.length > 0) {
        apiUrl += `&status=${filtersValues.join(',')}`;
      }
      try {
        const response = await $apiManager.fetch(apiUrl,'GET');
        if (response.results) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }
  
    const getDetail = async (id) => {
      const apiUrl = `${apiHost}${entity}${id}/`;
  
      try {
        const response = await $apiManager.fetch(apiUrl,'GET');
        
        if (response) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    const getTemporaryPDF = async (id) => {
      const apiUrl = `${apiHost}${entity}temporary-pdf/${id}/`;
  
      try {
        const response = await $apiManager.fetch(apiUrl,'GET');
        
        if (response) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    const generateElectronicInvoice = async (id) => {
      const apiUrl = `${apiHost}${entity}${id}/e-invoice/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'GET');
        return response;
      } catch (error) {
        throw error;
      }
    }

    const getElectronicInvoiceData = async (data) => {
      const apiUrl = `${apiHost}${entity}get-e-invoice/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' });
        return response;
      } catch (error) {
        throw error;
      }
    }

    const downloadInvoice = async (id) => {
      const apiUrl = `${apiHost}/billing/download-invoice/${id}/`;

      try {
        const response = await $apiManager.fetch(apiUrl,'GET');

        if (response) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    const downloadPaymentDoc = async (id, date) => {
      const apiUrl = `${apiHost}/billing/download-payment-doc/${id}/?date=${date}`;

      try {
        const response = await $apiManager.fetch(apiUrl,'GET');

        if (response) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }
    
    const getContractInvoice = async (id) => {
      const apiUrl = `${apiHost}${entity}?contract_request=${id}`;

      try {
        const response = await $apiManager.fetch(apiUrl,'GET');

        if (response) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    const passToPending = async (data) => {
      const apiUrl = `${apiHost}${entity}${data.id}/pass-to-pending/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'PUT', data, { 'Content-Type': 'application/json' });
        return response;
      } catch (error) {
        throw error;
      }
    }

    const saveToPiggyBank = async (id) => {
      const apiUrl = `${apiHost}${entity}${id}/save-to-piggy-bank/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'PUT', {}, { 'Content-Type': 'application/json' });
        return response;
      } catch (error) {
        throw error;
      }
    }

    // "Marcar per remesar": marca o desmarca els pagaments pendents per domiciliació de la factura.
    const markForRemittance = async (id, marked = true) => {
      const apiUrl = `${apiHost}${entity}${id}/mark-for-remittance/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'PUT', { marked }, { 'Content-Type': 'application/json' });
        return response;
      } catch (error) {
        throw error;
      }
    }

    // Bloqueig per a la gestió d'impagats (una factura o en bloc). El 409 avisa que
    // alguna és en una gestió oberta: el tracta el diàleg, sense toast d'error.
    const setUnpaidBlock = async (invoiceIds, blocked, reason = '', excludeFromClaims = false) => {
      return await $apiManager.fetch(`${apiHost}${entity}unpaid-block/`, 'PUT', {
        invoice_ids: invoiceIds, blocked, reason, exclude_from_claims: excludeFromClaims,
      }, { 'Content-Type': 'application/json' }, true);
    }

    const recalculateSmart = async (id, recalculationStrategy = 'original') => {
      const apiUrl = `${apiHost}${entity}${id}/recalculate-smart/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'POST', { recalculation_strategy: recalculationStrategy });
        return response;
      } catch (error) {
        throw error;
      }
    }

    // Passa la prefactura d'un contracte amb la baixa pendent a la nova alta.
    const billToNewContract = async (id) => {
      const apiUrl = `${apiHost}${entity}${id}/bill-to-new-contract/`;
      return await $apiManager.fetch(apiUrl, 'POST');
    }

    const addToCommunicationProcess = async (id) => {
      const apiUrl = `${apiHost}${entity}${id}/add-to-communication-process/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'POST');
        return response;
      } catch (error) {
        throw error;
      }
    }

    const changePaymentMethod = async (data) => {
      const apiUrl = `${apiHost}${entity}${data.id}/change-payment-method/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'PUT', data, { 'Content-Type': 'application/json' })
        return response;
      } catch (error) {
        throw error;
      }
    }

    const changeAddress = async (data) => {
      const apiUrl = `${apiHost}${entity}${data.id}/change-address/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'PUT', data, { 'Content-Type': 'application/json' })
        return response;
      } catch (error) {
        throw error;
      }
    }

    const changeDates = async (data) => {
      const apiUrl = `${apiHost}${entity}${data.id}/change-dates/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'PUT', data, { 'Content-Type': 'application/json' })
        return response;
      } catch (error) {
        throw error;
      }
    }
    
    const getInvoicesFromContract = async (id, avoid_general = false, is_invoice = null, page = 1) => {
      let apiUrl = `${apiHost}${entity}?contract=${id}&page=${page}`;
      if (avoid_general) {
        apiUrl += `&is_general=false`;
      }
      if (is_invoice !== null) {
        apiUrl += `&is_invoice=${is_invoice}`;
      }

      try {
        const response = await $apiManager.fetch(apiUrl,'GET');

        if (response) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    // Loads every page: the grouped invoices tab groups them by billing run,
    // so a partial first page would silently drop the oldest runs.
    const getGeneralInvoicesFromContract = async (id) => {
      const results = [];
      let page = 1;
      let count = 0;

      do {
        const apiUrl = `${apiHost}${entity}?general_contract=${id}&page=${page}`;
        const response = await $apiManager.fetch(apiUrl,'GET');

        if (!response || !Array.isArray(response.results)) {
          throw new Error('Error estructura `results` no trobat');
        }

        results.push(...response.results);
        count = response.count ?? results.length;

        if (!response.next || !response.results.length) break;
        page++;
      } while (results.length < count);

      return { count: results.length, results };
    }

    // Contract invoices tab: the contract's invoices/budgets plus those of its registration request.
    // isInvoice=true → invoices; false → budgets.
    const contractPeriodQuery = (contractId, isInvoice = true) =>
      `contract_with_request=${contractId}&is_invoice=${isInvoice}`;

    // Years of the billed period with invoices ([{ year, count }], newest first, 'none' last).
    const getContractInvoicePeriodYears = async (contractId, isInvoice = true) => {
      const apiUrl = `${apiHost}${entity}period-years/?${contractPeriodQuery(contractId, isInvoice)}`;
      const response = await $apiManager.fetch(apiUrl, 'GET');
      if (!Array.isArray(response)) {
        throw new Error('Error estructura de la resposta');
      }
      return response;
    }

    // One page of every contract invoice (classic list view of the contract tab).
    const getContractInvoicesPage = async (contractId, page = 1, isInvoice = true) => {
      const apiUrl = `${apiHost}${entity}?${contractPeriodQuery(contractId, isInvoice)}&page=${page}`;
      const response = await $apiManager.fetch(apiUrl, 'GET');
      if (!response || !Array.isArray(response.results)) {
        throw new Error('Error estructura `results` no trobat');
      }
      return response;
    }

    // Una pàgina de les factures i pressupostos d'una sol·licitud d'escomesa.
    const getConnectionRequestInvoicesPage = async (connectionRequestId, page = 1) => {
      const apiUrl = `${apiHost}${entity}?connection_request=${connectionRequestId}&page=${page}`;
      const response = await $apiManager.fetch(apiUrl, 'GET');
      if (!response || !Array.isArray(response.results)) {
        throw new Error('Error estructura `results` no trobat');
      }
      return response;
    }

    // Una pàgina de les factures i pressupostos de les sol·licituds d'una escomesa.
    const getConnectionInvoicesPage = async (connectionId, page = 1) => {
      const apiUrl = `${apiHost}${entity}?connection_request_connection=${connectionId}&page=${page}`;
      const response = await $apiManager.fetch(apiUrl, 'GET');
      if (!response || !Array.isArray(response.results)) {
        throw new Error('Error estructura `results` no trobat');
      }
      return response;
    }

    // Every invoice of one billed-period year (all pages: the tab groups them by month).
    const getContractInvoicesByPeriodYear = async (contractId, year, isInvoice = true) => {
      const results = [];
      let page = 1;
      let count = 0;

      do {
        const apiUrl = `${apiHost}${entity}?${contractPeriodQuery(contractId, isInvoice)}`
          + `&period_year=${encodeURIComponent(year)}&page=${page}`;
        const response = await $apiManager.fetch(apiUrl, 'GET');

        if (!response || !Array.isArray(response.results)) {
          throw new Error('Error estructura `results` no trobat');
        }

        results.push(...response.results);
        count = response.count ?? results.length;

        if (!response.next || !response.results.length) break;
        page++;
      } while (results.length < count);

      return results;
    }

    const downloadGeneralSummaryPdf = async (id) => {
      const apiUrl = `${apiHost}${entity}${id}/general-summary-pdf/`;
      const authToken = localStorage.getItem('auth_token') || '';
      const response = await fetch(apiUrl, {
        method: 'GET',
        headers: { 'Authorization': `Token ${authToken}` }
      });

      if (!response.ok) {
        const errorData = await response.json().catch(() => ({}));
        throw new Error(errorData.error || 'Error generant el PDF');
      }

      const disposition = response.headers.get('Content-Disposition') || '';
      const match = disposition.match(/filename=([^;]+)/);
      const filename = match ? match[1].trim() : 'resum_factures_agrupades.pdf';

      const blob = await response.blob();
      const blobUrl = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = blobUrl;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      setTimeout(() => URL.revokeObjectURL(blobUrl), 250);
    }

    const getConnectionRequestInvoice = async (id) => {
      const apiUrl = `${apiHost}${entity}?connection_request=${id}`;

      try {
        const response = await $apiManager.fetch(apiUrl,'GET');

        if (response) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    const generateContractInvoice = async (data, contract_id) => {
      const apiUrl = `${apiHost}/billing/invoice/contract-generate/${contract_id}/`;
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

    const getConnectionInvoice = async (connection_id) => {
      const apiUrl = `${apiHost}/billing/invoice/connection/${connection_id}/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'GET', null, { 'Content-Type': 'application/json' })
        if (response) {
          return response;
        } else {
          throw new Error('Error no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    const generateConnectionInvoice = async (data, connection_id) => {
      const apiUrl = `${apiHost}/billing/invoice/connection-generate/${connection_id}/`;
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

    const getInvoiceLineItems = async (invoice_id, company_id=null) => {
      let apiUrl = `${apiHost}/billing/invoice-line-item/?invoice=${invoice_id}`;
      if (company_id) {
        apiUrl += `&company=${company_id}`;
      }
      try {
        const response = await $apiManager.fetch(apiUrl,'GET');

        if (response) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    const deleteInvoiceBudget = async (id) => {
      const apiUrl = `${apiHost}/billing/invoice-budget/${id}/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'DELETE');
        return response || true;
      } catch (error) {
        throw error;
      }
    }

    // Filtres del llistat de factures d'una facturació (compartits amb l'exportació).
    const batchInvoicesParams = (query = '', filter = null, sort = null, desc = false, hasPossibleLeakComm = false, minConsumption = null) => {
      let params = `search=${encodeURIComponent(query || '')}`;
      if (filter) {
        params += `&${filter}`;
      }
      if (sort) {
        params += `&ordering=${desc ? '-' : ''}${sort}`;
      }
      if (hasPossibleLeakComm) {
        params += `&has_possible_leak_comm=true`;
      }
      if (minConsumption !== null && minConsumption !== '') {
        params += `&min_consumption=${encodeURIComponent(minConsumption)}`;
      }
      return params;
    }

    const getBatchInvoices = async (id, query = '', page = 1, filter = null, sort = null, desc = false, hasPossibleLeakComm = false, minConsumption = null) => {
      let apiUrl =  `${apiHost}/billing/billing/${id}/invoices`;
      apiUrl += `?${batchInvoicesParams(query, filter, sort, desc, hasPossibleLeakComm, minConsumption)}&page=${page}`;
      try {
        const response = await $apiManager.fetch(apiUrl,'GET');
        
        if (response) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    // Exporta a Excel les factures del llistat amb els mateixos filtres (va a la cua de descàrregues).
    const exportBatchInvoices = async (id, query = '', filter = null, sort = null, desc = false, hasPossibleLeakComm = false, minConsumption = null) => {
      let apiUrl = `${apiHost}/billing/billing/${id}/invoices/export`;
      apiUrl += `?${batchInvoicesParams(query, filter, sort, desc, hasPossibleLeakComm, minConsumption)}`;
      // Name for the downloads queue (set by useServerExport).
      if ($apiManager.pendingExportName) apiUrl += `&export_name=${encodeURIComponent($apiManager.pendingExportName)}`;
      return await $apiManager.fetch(apiUrl, 'POST');
    }

    const getBilledInvoices = async (id, detailed = false, type = null) => {
      let apiUrl = `${apiHost}/billing/billing/${id}/billed-invoices/?detailed=${detailed}`;
      if (type) {
        apiUrl += `&type=${encodeURIComponent(type)}`;
      }
      try {
        const response = await $apiManager.fetch(apiUrl,'GET');
        if (response) {
          return response;
        } else {
          throw new Error('Error no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    const getBatchInvoicesSummary = async (id) => {
      const apiUrl =  `${apiHost}/billing/billing/${id}/invoices/summary`;
  
      try {
        const response = await $apiManager.fetch(apiUrl,'GET');
        
        if (response) {
          return response;
        } else {
          throw new Error('Error estructura `results` no trobat');
        }
      } catch (error) {
        throw error;
      }
    }

    const generateInvoiceBudget = async (data) => {
      const apiUrl = `${apiHost}/billing/generate-invoice-budget/`;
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

    const manageNewBudgetLine = async (data) => {
      const apiUrl = `${apiHost}/billing/manage-new-budget-line/`;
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

    // Estat d'abonament d'una factura (per token): { id, is_returned, is_paid, ... }
    const getReturnStatus = async (token) => {
      const apiUrl = `${apiHost}${entity}return-status/?token=${encodeURIComponent(token)}`;
      const response = await $apiManager.fetch(apiUrl, 'GET');
      if (!response) throw new Error('Error no trobat');
      return response;
    }

    const returnInvoice = async (data) => {
      const apiUrl = `${apiHost}${entity}${data.id}/return/`;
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

    // Gestions d'impagats obertes on és la factura (per avisar abans d'anul·lar-la o abonar-la)
    const getOpenClaims = async (id) => {
      const apiUrl = `${apiHost}${entity}${id}/open-claims/`;
      const response = await $apiManager.fetch(apiUrl, 'GET');
      return response?.results || [];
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
  
    const getLogs = async (id) => {
      const apiUrl = `${apiHost}${entity}${id}/logs/`;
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

    const getDocuments = async (data) => {
      const apiUrl = `${apiHost}${entity}invoice-documents/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' })
        return response;
      } catch (error) {
        throw error;
      }
    }
  
    const manageMassivelyPaid = async (data) => {
      const apiUrl = `${apiHost}${entity}manage-massively-paid/`;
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

    const excludeInvoice = async (data) => {
      const apiUrl = `${apiHost}${entity}exclude/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' })
        return response;
      } catch (error) {
        throw error;
      }
    }

    const markReviewedRange = async (data) => {
      const apiUrl = `${apiHost}${entity}mark-reviewed-range/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' })
        return response;
      } catch (error) {
        throw error;
      }
    }

    const previewReviewedRange = async (data) => {
      const apiUrl = `${apiHost}${entity}reviewed-range-preview/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' })
        return response;
      } catch (error) {
        throw error;
      }
    }

    const changeHolder = async (id, holderId) => {
      const apiUrl = `${apiHost}${entity}${id}/change-holder/`;
      return await $apiManager.fetch(apiUrl, 'POST', { holder_id: holderId }, { 'Content-Type': 'application/json' })
    }

    const sendEmail = async (id, data) => {
      const apiUrl = `${apiHost}${entity}${id}/send-email/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' })
        return response;
      } catch (error) {
        throw error;
      }
    }

    // Un sol correu amb diverses factures per al mateix destinatari.
    // data: { invoice_ids, email, subject, body, company_config_id }
    const sendGroupedEmail = async (data) => {
      const apiUrl = `${apiHost}${entity}send-grouped-email/`;
      try {
        const response = await $apiManager.fetch(apiUrl, 'POST', data, { 'Content-Type': 'application/json' })
        return response;
      } catch (error) {
        throw error;
      }
    }
  
    const apiService = {
      getAll,
      massiveDownload,
      summaryReport,
      contractUnpaidReport,
      contractHistoryReport,
      getUnpaidFeesConfig,
      getUnpaidFeeInvoices,
      generateUnpaidFees,
      exportData,
      save,
      getDetail,
      generateContractInvoice,
      generateConnectionInvoice,
      getContractInvoice,
      getInvoicesFromContract,
      getContractInvoicePeriodYears,
      getContractInvoicesByPeriodYear,
      getContractInvoicesPage,
      getConnectionRequestInvoice,
      getConnectionRequestInvoicesPage,
      getConnectionInvoicesPage,
      getInvoiceLineItems,
      getConnectionInvoice,
      getExpiredInvoices,
      getTemporaryPDF,
      getBatchInvoices,
      exportBatchInvoices,
      getBatchInvoicesSummary,
      deleteInvoiceBudget,
      downloadInvoice,
      downloadPaymentDoc,
      generateInvoiceBudget,
      manageNewBudgetLine,
      returnInvoice,
      getReturnStatus,
      getOpenClaims,
      setUnpaidBlock,
      passToPending,
      saveToPiggyBank,
      markForRemittance,
      changePaymentMethod,
      getInvoiceByCustomerToken,
      changeAddress,
      changeDates,
      getGeneralInvoicesFromContract,
      downloadGeneralSummaryPdf,
      excludeInvoice,
      markReviewedRange,
      previewReviewedRange,
      generateElectronicInvoice,
      getElectronicInvoiceData,
      getPermissions,
      getLogs,
      getDocuments,
      recalculateSmart,
      billToNewContract,
      addToCommunicationProcess,
      manageMassivelyPaid,
      sendEmail,
      changeHolder,
      sendGroupedEmail,
      getBilledInvoices
    }
  
    nuxtApp.provide(provideName, apiService);
  });
  