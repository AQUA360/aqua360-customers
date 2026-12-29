<script setup>
import { ref, computed, watch, onMounted, onUnmounted } from 'vue';
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { useToast } from 'vue-toastification';
import ContractBonificationsVariables from '~/components/molecules/ContractBonificationsVariables.vue';
import ReadingDetail from '~/components/molecules/ReadingDetail.vue';
import BailDetail from '~/components/molecules/BailDetail.vue';
import VulnerabilityRequestList from '~/components/molecules/VulnerabilityRequestList.vue';
import ContractPaymentsList from '~/components/molecules/ContractPaymentsList.vue';
import CommitmentDepositList from '~/components/molecules/CommitmentDepositList.vue';
import ClaimRequestList from '~/components/molecules/ClaimRequestList.vue';
import IncidentList from '~/components/molecules/IncidentList.vue';
import CommunicationMiniDetail from '~/components/molecules/CommunicationMiniDetail.vue';
import OrderMiniDetail from '~/components/molecules/OrderMiniDetail.vue';
import CalendarTaskList from '~/components/molecules/CalendarTaskList.vue';
import VariablesBonificationsChange from '~/components/atoms/VariablesBonificationsChange.vue';
import InvoiceMiniDetail from '~/components/molecules/InvoiceMiniDetail.vue';
import InvoiceReportModal from '~/components/molecules/InvoiceReportModal.vue';
import { formatDate } from '~/utils/date';
import { formatMoneyWithCurrency } from '~/utils/money';
import HolderChange from '~/components/atoms/HolderChange.vue';
import TenantChange from '~/components/atoms/TenantChange.vue';
import DataChange from '~/components/atoms/DataChange.vue';
import TimeRelative from '~/components/atoms/TimeRelative.vue';
import FieldDetail from '~/components/atoms/FieldDetail.vue';
import { useTabsLayout } from '~/composables/useTabsLayout';
import Pagination from '~/components/molecules/Pagination.vue';
import ContractInvoiceSettlements from '~/components/molecules/ContractInvoiceSettlements.vue';
import { useConfigStore } from '~/stores/useConfigStore';
import OptionsDropdown from '~/components/molecules/OptionsDropdown.vue';
import DropdownOption from '~/components/atoms/DropdownOption.vue';
import { NO_PERIOD_YEAR, VIEW_LIST, VIEW_PERIODS } from '~/composables/useContractInvoicesByPeriod';
import { buildInvoiceExportColumns, hasPaymentSummary } from '~/utils/invoice-export-columns';

const props = defineProps({
  contract: Object,
  isPinned: Boolean,
  isSubRegion: Boolean,
  activeTab: String,
  observationNumber: Number,
  callRegisterNumber: Number,
  // Toggled by the parent after reloading the contract, so lists kept alive by v-show refetch
  reload: Boolean,
  incidentNumber: Number,
  communicationNumber: Number,
  orderNumber: Number,
  bonVarChangesNumber: Number,
  changesNumber: Number,
  contractChangeNumber: Number,
  surrogations: Array,
  tenant_changes: Array,
  data_changes: Array,
  members_change: Array,
  allModifications: {
    type: Array,
    default: () => [],
  },

  contract_logs: {
    type: Array,
    default: () => [],
  },

  expired_variables: Array,
  expired_bonifications: Array,
  // State of useContractInvoicesByPeriod: invoices of the selected billed-period year.
  invoicesByPeriod: {
    type: Object,
    default: null,
  },
  invoices_count: Number,
  payments_count: Number,
  general_invoices: Array,
  invoicesLoading: {
    type: Boolean,
    default: false,
  },

  person_ids: Array,
  permissions: Object,
  canChange: Boolean,
});

// Comptador inicial del contracte; s'actualitza quan la pestanya carrega la llista.
const loadedPaymentsCount = ref(null);
const paymentsCount = computed(() => loadedPaymentsCount.value ?? props.payments_count ?? 0);
// Si el contracte es recarrega, el recompte que arriba mana sobre el de la darrera càrrega de la llista
watch(() => props.payments_count, () => { loadedPaymentsCount.value = null; });

const emit = defineEmits([
  'show-detail',
  'close-subregion',
  'change',
  'update-active-tab',
  'update:observation-count',
  'update:call-register-count',
  'update:incident-count',
  'update:communication-count',
  'update:order-count',
  'update:bonification-variable-change-count',
]);

const { t, locale } = useI18n();

const { $ConfigProjectApiService, $InvoiceApiService } = useNuxtApp();

// Històric de facturacions del contracte (PDF o XLSX), triat en un modal des del menú dels tres punts
const showHistoryReportModal = ref(false);
// El modal es mostra sol: es tanca la subregió oberta (detall d'una factura, etc.) perquè no quedi al darrere
const openHistoryReportModal = () => {
  emit('close-subregion');
  showHistoryReportModal.value = true;
};
const generateHistoryReport = (format) => $InvoiceApiService.contractHistoryReport(props.contract.id, format);

const router = useRouter();

const toast = useToast();

const invoiceActiveTab = ref('invoice_invoices');

// Subpestanya de liquidacions: només amb invoice_settlement_enabled activat
const configStore = useConfigStore();
const settlementsCount = ref(null);
watch(() => props.contract?.id, () => {
  settlementsCount.value = null;
});

const groupedInvoiceMode = ref(false);

const toggleGroupedInvoiceMode = () => {
  groupedInvoiceMode.value = !groupedInvoiceMode.value;
};

const invoiceTypeToken = ref(null);

// Group invoices of the group, one entry per billing run, newest run first.
const generalInvoiceRuns = computed(() => {
  const runs = new Map();
  for (const invoice of props.general_invoices || []) {
    if (invoice.type_final !== invoiceTypeToken.value) continue;
    const key = invoice.billing
      ? `b${invoice.billing}`
      : `p${invoice.billing_period_year}-${invoice.billing_period_month}`;
    if (!runs.has(key)) {
      runs.set(key, {
        key,
        // Any invoice of the run identifies it for the summary PDF.
        invoice_id: invoice.id,
        label: invoice.title_final || invoice.issue_date || invoice.token,
        issue_date: invoice.issue_date,
        total: 0,
        invoices: [],
      });
    }
    const run = runs.get(key);
    run.invoices.push(invoice);
    run.total += Number(invoice.total_final ?? 0);
    if (invoice.issue_date && (!run.issue_date || invoice.issue_date > run.issue_date)) {
      run.issue_date = invoice.issue_date;
    }
  }
  return [...runs.values()].sort((a, b) =>
    (b.issue_date || '').localeCompare(a.issue_date || '')
  );
});

// Runs toggled by the user; until then only the newest run is expanded.
const toggledRuns = ref({});

const isRunExpanded = (run, index) =>
  toggledRuns.value[run.key] ?? index === 0;

const toggleRun = (run, index) => {
  toggledRuns.value[run.key] = !isRunExpanded(run, index);
};

// --- Invoices by billed-period year and month ------------------------------

// Newest years shown as tabs; the rest are added as extra tabs from the dropdown.
const MAX_YEAR_TABS = 5;

const periodYears = computed(() => props.invoicesByPeriod?.years || []);

const extraYearTabs = ref([]);

watch(() => props.contract?.id, () => {
  extraYearTabs.value = [];
});

const visibleYearTabs = computed(() => {
  const newest = periodYears.value
    .filter((row) => row.year !== NO_PERIOD_YEAR)
    .slice(0, MAX_YEAR_TABS);
  return periodYears.value.filter((row) =>
    newest.includes(row)
    || extraYearTabs.value.includes(row.year)
    || row.year === props.invoicesByPeriod?.activeYear
  );
});

const hiddenYears = computed(() =>
  periodYears.value.filter((row) => !visibleYearTabs.value.includes(row))
);

const showInvoiceViewToggle = computed(() =>
  !!props.invoicesByPeriod && invoiceActiveTab.value === 'invoice_invoices' && !props.invoicesLoading
);

const isPeriodView = computed(() => props.invoicesByPeriod?.viewMode !== VIEW_LIST);

const invoiceViewOptions = computed(() => [
  { value: VIEW_PERIODS, icon: 'fa6-solid:calendar-days', label: t('contract_block.invoices_view_periods') },
  { value: VIEW_LIST, icon: 'fa6-solid:list', label: t('contract_block.invoices_view_list') },
]);

const yearLabel = (year) => (year === NO_PERIOD_YEAR ? t('contract_block.invoices_no_period') : year);

const selectYear = (year) => {
  if (year !== props.invoicesByPeriod?.activeYear) props.invoicesByPeriod?.loadYear(year);
};

const addYearTab = (event) => {
  const row = hiddenYears.value.find((r) => String(r.year) === event.target.value);
  event.target.value = '';
  if (!row) return;
  extraYearTabs.value.push(row.year);
  selectYear(row.year);
};

// Billed cycle of each invoice (from the biller: a quarterly biller gives three-month
// cycles). One-off invoices come as a single month and join the cycle that contains it.
const monthIndex = (year, month) => year * 12 + (month - 1);

const invoiceCycles = computed(() => {
  const cycles = new Map();
  const singles = [];
  const add = (cycle, invoice) => {
    const key = cycle
      ? `${cycle.start_year}-${cycle.start_month}-${cycle.end_year}-${cycle.end_month}`
      : 'none';
    if (!cycles.has(key)) {
      cycles.set(key, {
        key,
        cycle,
        start: cycle ? monthIndex(cycle.start_year, cycle.start_month) : -1,
        end: cycle ? monthIndex(cycle.end_year, cycle.end_month) : -1,
        invoices: [],
        total: 0,
        states: { paid: 0, pending: 0, expired: 0, draft: 0 },
      });
    }
    const group = cycles.get(key);
    group.invoices.push(invoice);
    group.total += Number(invoice.total_final ?? 0);
    if (invoice.payment_state in group.states) group.states[invoice.payment_state] += 1;
  };

  for (const invoice of props.invoicesByPeriod?.invoices || []) {
    const cycle = invoice.billing_cycle;
    const single = cycle && cycle.start_year === cycle.end_year && cycle.start_month === cycle.end_month;
    if (single) singles.push(invoice);
    else add(cycle, invoice);
  }
  for (const invoice of singles) {
    const cycle = invoice.billing_cycle;
    const index = monthIndex(cycle.start_year, cycle.start_month);
    const container = [...cycles.values()].find((g) => g.cycle && g.start <= index && index <= g.end);
    add(container ? container.cycle : cycle, invoice);
  }
  // Newest cycle first, invoices without any date last.
  return [...cycles.values()].sort((a, b) => b.end - a.end || b.start - a.start);
});

// Collection summary of a cycle: cancelled invoices and credit notes do not count.
// Pre-invoices are neither pending nor expired, but the cycle is not fully paid yet.
const cyclePaymentBadges = (group) => {
  if (invoiceListMode.value === 'budget') return [];
  const { paid, pending, expired, draft } = group.states;
  if (!pending && !expired) {
    return paid && !draft ? [{ key: 'paid', icon: 'fa6-solid:circle-check', class: 'bg-green-100 text-green-800',
      label: t('contract_block.invoices_all_paid') }] : [];
  }
  const badges = [];
  if (expired) badges.push({ key: 'expired', icon: 'fa6-solid:triangle-exclamation', class: 'bg-red-100 text-red-800',
    label: t('contract_block.invoices_expired_count', expired) });
  if (pending) badges.push({ key: 'pending', icon: 'fa6-solid:clock', class: 'bg-amber-100 text-amber-800',
    label: t('contract_block.invoices_pending_count', pending) });
  return badges;
};

const monthName = (month) => {
  const name = new Date(2000, month - 1, 1).toLocaleString(locale.value, { month: 'long' });
  return name.charAt(0).toUpperCase() + name.slice(1);
};

const cycleLabel = (cycle) => {
  if (!cycle) return t('contract_block.invoices_no_month');
  const { start_year, start_month, end_year, end_month } = cycle;
  if (start_year === end_year && start_month === end_month) return monthName(end_month);
  if (start_year === end_year) return `${monthName(start_month)} - ${monthName(end_month)}`;
  return `${monthName(start_month)} ${start_year} - ${monthName(end_month)} ${end_year}`;
};

// Cycles toggled by the user; until then only the newest cycle is expanded.
const toggledCycles = ref({});

const cycleKey = (group) => `${props.invoicesByPeriod?.activeYear}-${group.key}`;

const isCycleExpanded = (group, index) => toggledCycles.value[cycleKey(group)] ?? index === 0;

const toggleCycle = (group, index) => {
  toggledCycles.value[cycleKey(group)] = !isCycleExpanded(group, index);
};

// Toggle between invoices (is_invoice=true) and budgets (is_invoice=false).
const invoiceListTypeOptions = computed(() => [
  { value: 'invoice', label: t('invoices') },
  { value: 'budget', label: t('common.budgets') },
]);

const invoiceListMode = computed(() => props.invoicesByPeriod?.listMode || 'invoice');

const invoiceListLabel = computed(() =>
  invoiceListMode.value === 'budget' ? t('common.budgets') : t('invoices')
);

const invoiceListExportPrefix = computed(() =>
  invoiceListMode.value === 'budget' ? 'pressupostos' : 'factures'
);

const onInvoiceListModeSelect = (mode) => {
  props.invoicesByPeriod?.setListMode(mode);
};

// XLSX de la barra de botons: les factures que es veuen (pàgina del llistat o any seleccionat)
const invoiceExportRows = computed(() => {
  if (!props.invoicesByPeriod) return [];
  return (isPeriodView.value ? props.invoicesByPeriod.invoices : props.invoicesByPeriod.listInvoices) || [];
});

const invoiceExportColumns = computed(() =>
  buildInvoiceExportColumns(t, { showPaymentSummary: hasPaymentSummary(invoiceExportRows.value) })
);

const invoiceExportFileName = computed(() => {
  const parts = [invoiceListExportPrefix.value, props.contract?.token || props.contract?.id || ''];
  if (isPeriodView.value && props.invoicesByPeriod?.activeYear) parts.push(props.invoicesByPeriod.activeYear);
  return parts.join('_');
});

watch(invoiceListMode, () => {
  extraYearTabs.value = [];
});

const downloadingSummaryId = ref(null);

const downloadGeneralSummary = async (invoiceId) => {
  downloadingSummaryId.value = invoiceId;
  try {
    await $InvoiceApiService.downloadGeneralSummaryPdf(invoiceId);
  } catch (error) {
    console.error(error);
    toast.error(error.message);
  } finally {
    downloadingSummaryId.value = null;
  }
};

const setInvoiceActiveTab = (tab) => {
  invoiceActiveTab.value = tab;
}

const setActiveTab = (tab) => {
  emit('update-active-tab', tab);
}

// --- Tab bar ---------------------------------------------------------------

const countOf = (list) => list?.length || 0;

// Every tab the contract can show. `count` is appended to the label; tabs whose
// `available` is false are not offered at all (neither in the bar nor in the picker).
const tabDefinitions = computed(() => {
  const contract = props.contract || {};
  const documentsCount = (contract.contract_file && contract.contract_file.is_active !== false ? 1 : 0)
    + (contract.documentation_files?.filter(d => d.is_active !== false)?.length || 0);

  return [
    { key: 'observations', icon: 'fa6-solid:note-sticky', label: t('common.observations'), count: props.observationNumber },
    { key: 'billing_reading', icon: 'fa6-solid:list', label: t('readings') },
    { key: 'invoices', icon: 'fa6-solid:file-invoice', label: t('invoices'), count: props.invoices_count || 0 },
    { key: 'payments', icon: 'fa6-solid:money-bill-wave', label: t('contract_block.payments_tab'), count: paymentsCount.value },
    { key: 'incident', icon: 'fa6-solid:clipboard-list', label: t('common.incidents'), count: props.incidentNumber },
    { key: 'communication', icon: 'fa6-solid:envelope', label: t('common.comms'), count: props.communicationNumber },
    { key: 'tasks', icon: 'fa6-solid:calendar', label: t('dashboard.tasks'), count: countOf(contract.calendar_tasks) },
    {
      key: 'bonifications', icon: 'fa6-solid:percent', label: t('contract_block.bonifications_and_variables'),
      count: `${countOf(contract.bonifications)} · ${countOf(contract.variables)}`,
    },
    { key: 'price_rate', icon: 'fa6-solid:tag', label: t('price_rate'), count: countOf(contract.price_rates) },
    { key: 'documents', icon: 'fa6-solid:file', label: t('common.docs'), count: documentsCount },
    { key: 'call_register', icon: 'fa6-solid:phone', label: t('contract_block.call_register'), count: props.callRegisterNumber },
    { key: 'bails', icon: 'fa6-solid:users', label: t('common.bails'), count: countOf(contract.bails) },
    // Sol·licituds de vulnerabilitat + compromisos de pagament + gestions d'impagats (ve del backend)
    {
      key: 'debt_mng', icon: 'fa-solid:exclamation-circle', label: t('contract_block.debt_management'),
      count: contract.debt_management_count || 0,
    },
    {
      key: 'supply_point', icon: 'fa6-solid:street-view', label: t('contract_block.additional_supply_points'),
      count: countOf(contract.supply_points) - 1 || 0,
      available: props.isPinned && countOf(contract.supply_points) > 0,
    },
    { key: 'orders', icon: 'fa6-solid:screwdriver-wrench', label: t('work_orders'), count: props.orderNumber || 0 },
    { key: 'dataChange', icon: 'fa6-solid:address-card', label: t('common.modifications'), count: props.contractChangeNumber },
    {
      key: 'surrogation', icon: 'fa6-solid:person-walking-arrow-right', label: t('contract_block.surrogations'),
      count: countOf(props.surrogations),
    },
    {
      key: 'tenantChanges', icon: 'fa6-solid:people-arrows', label: t('contract_block.tenant_changes'),
      count: countOf(props.tenant_changes),
    },
    {
      key: 'change_var', icon: 'fa6-solid:users', label: t('contract_block.bon_var_changes'),
      count: props.bonVarChangesNumber, available: !!contract.contract_request_type?.has_persons,
    },
    { key: 'clauses', icon: 'fa6-solid:file-signature', label: t('contract_block.clauses'), count: countOf(contract.clauses) },
  ].filter(tab => tab.available !== false);
});

const {
  tabs,
  visibleTabs,
  collapsed,
  isVisible,
  isCustomised,
  toggleTab,
  moveTabTo,
  moveTabBy,
  toggleCollapsed,
  resetTabs,
} = useTabsLayout('contract', tabDefinitions);

const tabTitle = (tab) => tab.count === undefined ? tab.label : `${tab.label} (${tab.count})`;

// If the user hid the active tab, fall back to the first one still shown.
// A null activeTab is the parent reloading the contract, so it is left alone.
watch([visibleTabs, () => props.activeTab], () => {
  if (!props.activeTab || !visibleTabs.value.length) return;
  if (!visibleTabs.value.some(tab => tab.key === props.activeTab)) {
    setActiveTab(visibleTabs.value[0].key);
  }
});

const draggedTabKey = ref(null);
const dropTargetTabKey = ref(null);

const onTabDragStart = (tab, event) => {
  draggedTabKey.value = tab.key;
  event.dataTransfer.effectAllowed = 'move';
  // Firefox refuses to start a drag without payload.
  event.dataTransfer.setData('text/plain', tab.key);
  // Drag image of the tab itself, never the link inside it.
  event.dataTransfer.setDragImage(event.currentTarget, 0, 0);
};

const onTabDragOver = (tab) => {
  if (!draggedTabKey.value || draggedTabKey.value === tab.key) return;
  dropTargetTabKey.value = tab.key;
};

const onTabDrop = (tab) => {
  if (draggedTabKey.value) moveTabTo(draggedTabKey.value, tab.key);
  onTabDragEnd();
};

const onTabDragEnd = () => {
  draggedTabKey.value = null;
  dropTargetTabKey.value = null;
};

const isTabsPickerOpen = ref(false);
const tabsPicker = ref(null);

const onDocumentClick = (event) => {
  if (tabsPicker.value && !tabsPicker.value.contains(event.target)) isTabsPickerOpen.value = false;
};

watch(isTabsPickerOpen, (open) => {
  if (open) document.addEventListener('click', onDocumentClick);
  else document.removeEventListener('click', onDocumentClick);
});

onUnmounted(() => document.removeEventListener('click', onDocumentClick));

/**
 * Contextual tab actions - related contract actions
 * available directly from their corresponding tab
 */

// Lectures de control a la pestanya de lectures (es veuen en gris)
const showControlReadings = ref(false);

const modifyReadings = () => {
  return router.push(`/contract/contracts/${props.contract.id}/reading-change`);
}

const changeBonifications = () => {
  return router.push(`/contract/contracts/${props.contract.id}/bonifications`);
}

/** El llapis d'una variable porta a la mateixa pantalla que el botó «Modificar
 * variables», però amb el formulari d'aquella variable ja obert. Aquí la fitxa del
 * contracte és només de consulta i no té el panell lateral d'edició. */
const editVariable = (variable) => {
  return router.push(`/contract/contracts/${props.contract.id}/bonifications?variable=${variable.id}`);
}

const changePriceRates = () => {
  return router.push(`/contract/contracts/${props.contract.id}/price-rates`);
}

const dataChangeAction = () => {
  return router.push(`/contract/contracts/${props.contract.id}/data-change`);
}

const surrogate = () => {
  return router.push(`/contract/contracts/${props.contract.id}/surrogate`);
}

const tenantChange = () => {
  return router.push(`/contract/contracts/${props.contract.id}/change-tenant`);
}

const newOrder = () => {
  return navigateTo({
    path: '/order/orders/add',
    query: { contract_id: props.contract.id }
  })
}

const newCommunicationProcess = () => {
  return navigateTo({
    path: '/communication/process-communications/add',
    query: { contract_id: props.contract.id }
  })
}

const newClaimRequest = () => {
  return navigateTo({
    path: '/billing/claim-managements/add',
    query: {
      contract_id: props.contract.id,
      contract_token: props.contract.token
    }
  })
}

const manageGeneralInvoices = () => {
  let gen_id = props.contract.general_invoice?.id ||
    props.contract.general_invoice ||
    '';

  return navigateTo(
    `/contract/contracts/${props.contract.id}/general-invoices/?id=${gen_id}`
  );
}

const allHistoryEntries = computed(() => {
  const modifications = (props.allModifications || [])
    .map(e => ({
      ...e,
      _type: 'datachange'
    }));

  // getLogs ja inclou data_changes transformats:
  // només mostrem logs crus (ContractLog)
  // per no duplicar "Método de pago" / payment_type.

  // També amaguem el log tècnic `payment`
  // (FK GeneralPayment) si ja hi ha un datachange
  // de mètode de pagament o IBAN al mateix guardat.

  const modificationTimes = modifications
    .filter((m) =>
      m.new_payment_type != null ||
      m.previous_payment_type != null ||
      m.new_payment != null ||
      m.previous_payment != null
    )
    .map((m) =>
      new Date(m.created_at || m.approved_at).getTime()
    );

  const logs = (props.contract_logs || [])
    .filter((e) => e.source !== 'data_change')
    .filter((e) => {
      if (e.field_name !== 'payment') return true;

      const logTime = new Date(e.created_at).getTime();

      return !modificationTimes.some(
        (t) => Math.abs(t - logTime) <= 5000
      );
    })
    .map(e => ({
      ...e,
      _type: 'log'
    }));

  return [
    ...modifications,
    ...logs
  ].sort(
    (a, b) =>
      new Date(b.created_at) -
      new Date(a.created_at)
  );
});

const showDetail = (component, id) => {
  emit('show-detail', component, id);
}

const handleChange = () => {
  emit('change');
}

const updateObservationCount = (num) =>
  emit('update:observation-count', num);

const updateCallRegisterCount = (num) =>
  emit('update:call-register-count', num);

const updateIncidentCount = (num) =>
  emit('update:incident-count', num);

const updateCommunicationCount = (num) =>
  emit('update:communication-count', num);

const updateOrderCount = (num) =>
  emit('update:order-count', num);

const updateBonificationVariableChangeCount = (num) =>
  emit('update:bonification-variable-change-count', num);

onMounted(async () => {
  configStore.fetchInvoiceSettlementEnabled();
  try {
    invoiceTypeToken.value =
      await $ConfigProjectApiService.get('invoice_type_invoice_token');
  } catch (e) {
    console.error(e);
  }
});

const groupedPriceRates = computed(() => {
  if (
    !props.contract ||
    !props.contract.show_price_rates
  ) {
    return {};
  }

  return props.contract.show_price_rates.reduce(
    (acc, rate) => {
      let spToken = 'N/A';

      if (
        rate.supply_point &&
        rate.supply_point.token
      ) {
        spToken = rate.supply_point.token;
      } else if (
        rate.product &&
        rate.product.supply_point &&
        rate.product.supply_point.token
      ) {
        spToken =
          rate.product.supply_point.token;
      } else if (
        rate.supply_point_token
      ) {
        spToken =
          rate.supply_point_token;
      } else if (
        props.contract &&
        props.contract.supply_point &&
        props.contract.supply_point.token
      ) {
        spToken =
          props.contract.supply_point.token;
      } else if (
        props.contract &&
        props.contract.supply_point_default &&
        props.contract.supply_point_default.token
      ) {
        spToken =
          props.contract.supply_point_default.token;
      } else {
        spToken =
          t('common.unknown') ||
          'Sense punt de subministrament';
      }

      if (!acc[spToken]) {
        acc[spToken] = [];
      }

      acc[spToken].push(rate);

      return acc;
    },
    {}
  );
});
</script>

<template>
  <div class="flex items-stretch">
    <AtomsTabs class="flex-1 min-w-0">
      <li v-for="tab in visibleTabs" :key="tab.key" :class="collapsed ? 'me-1' : 'me-2'"
        :draggable="true" @dragstart="onTabDragStart(tab, $event)" @dragover.prevent="onTabDragOver(tab)"
        @drop.prevent="onTabDrop(tab)" @dragend="onTabDragEnd">
        <!-- No natiu: si l'enllaç s'arrossega, el navegador mostra la URL en lloc de la pestanya -->
        <a :href="`#tab_${tab.key}`" draggable="false" class="[-webkit-user-drag:none]"
          @click.prevent="setActiveTab(tab.key)"
          :title="collapsed ? tabTitle(tab) : null"
          :class="{
            'text-sky-600 border-sky-600': activeTab === tab.key,
            'hover:text-gray-600 hover:border-gray-300': activeTab !== tab.key,
            'opacity-50': draggedTabKey === tab.key,
            'bg-sky-50': dropTargetTabKey === tab.key,
          }">
          <Icon :name="tab.icon" class="display-inline" :class="{ 'mr-2': !collapsed }" />
          <template v-if="!collapsed">{{ tabTitle(tab) }}</template>
        </a>
      </li>
    </AtomsTabs>

    <div ref="tabsPicker" class="relative shrink-0 flex items-center gap-1 border-b border-gray-200 pl-1" @click.stop>
      <button type="button" class="px-2 py-1 hover:bg-slate-200 rounded text-slate-500"
        :title="t('common.configure_tabs')" @click="isTabsPickerOpen = !isTabsPickerOpen">
        <Icon name="fa6-solid:gear" />
      </button>

      <div v-if="isTabsPickerOpen"
        class="absolute top-full right-0 mt-1 z-20 bg-white rounded customers-shadow p-2 w-[300px] max-h-[60vh] overflow-y-auto">
        <button type="button"
          class="w-full flex items-center gap-2 px-1 py-1 mb-2 hover:bg-slate-100 rounded text-sm text-slate-700"
          @click="toggleCollapsed">
          <Icon :name="collapsed ? 'mdi:arrow-expand-horizontal' : 'mdi:arrow-collapse-horizontal'"
            class="text-slate-500 shrink-0" />
          <span>{{ collapsed ? t('common.expand_tabs') : t('common.collapse_tabs') }}</span>
        </button>
        <p class="text-xs uppercase tracking-wider text-gray-400 px-1 pb-1">
          {{ t('common.visible_tabs') }}
        </p>
        <div v-for="(tab, index) in tabs" :key="tab.key"
          class="flex items-center gap-1 px-1 py-1 hover:bg-slate-100 rounded text-sm"
          :class="{ 'opacity-50': draggedTabKey === tab.key, 'bg-sky-50': dropTargetTabKey === tab.key }"
          draggable="true" @dragstart="onTabDragStart(tab, $event)" @dragover.prevent="onTabDragOver(tab)"
          @drop.prevent="onTabDrop(tab)" @dragend="onTabDragEnd">
          <Icon name="fa6-solid:grip-vertical" class="text-slate-300 cursor-grab shrink-0"
            :title="t('common.drag_to_reorder')" />
          <label class="flex items-center gap-2 flex-1 min-w-0 cursor-pointer">
            <input type="checkbox" :checked="isVisible(tab.key)"
              :disabled="isVisible(tab.key) && visibleTabs.length <= 1" @change="toggleTab(tab.key)" />
            <Icon :name="tab.icon" class="text-slate-500 shrink-0" />
            <span class="truncate">{{ tab.label }}</span>
          </label>
          <button type="button" class="px-1 text-slate-400 hover:text-sky-600 disabled:opacity-30"
            :disabled="index === 0" :title="t('common.move_up')" @click="moveTabBy(tab.key, -1)">
            <Icon name="fa6-solid:chevron-up" />
          </button>
          <button type="button" class="px-1 text-slate-400 hover:text-sky-600 disabled:opacity-30"
            :disabled="index === tabs.length - 1" :title="t('common.move_down')" @click="moveTabBy(tab.key, 1)">
            <Icon name="fa6-solid:chevron-down" />
          </button>
        </div>
        <button v-if="isCustomised" type="button"
          class="mt-2 w-full text-sm text-sky-600 hover:underline text-left px-1" @click="resetTabs">
          {{ t('common.restore_default_tabs') }}
        </button>
      </div>
    </div>
  </div>

  <div id="contract_tabpanels" class="overflow-y-auto scrollbar-hide pb-20">
    <section v-show="activeTab === 'observations'" role="tabpanel" id="tab_observations" class="bg-white antialiased">
      <MoleculesObservationList v-if="contract" @update:observation-count="updateObservationCount"
        parent_entity="contract" url_entity="contract" :id="contract.id" module="contract" :allow_mark="true" :allow_edit="canChange"
        @update:important-observations="handleChange" />
    </section>

    <section v-show="activeTab === 'call_register'" role="tabpanel" id="tab_call_register" class="bg-white antialiased">
      <div class="h-content max-h-[40vh] overflow-y-auto mb-10">
        <MoleculesCallRegisterList v-if="contract" @update:count="updateCallRegisterCount" :contract_id="contract.id"
          :contract="contract" :reload="reload" />
      </div>
    </section>

    <section v-show="activeTab === 'incident'" role="tabpanel" id="tab_incident" class="bg-white antialiased">
      <div v-if="canChange" class="flex justify-end mt-2 mb-4">
        <button @click="showDetail('IncidentEdit', contract.id)" class="button-primary !px-2.5 !py-1 text-xs">
          <Icon name="fa6-solid:clipboard-list" />
          <span class="ml-1">{{ t('customer_service_block.new_incident') }}</span>
        </button>
      </div>

      <div class="mb-10">
        <IncidentList v-if="contract" :contract_id="contract.id" @show-detail="showDetail" :isSubRegion="isSubRegion" />
      </div>
    </section>

    <section v-show="activeTab === 'communication'" role="tabpanel" id="tab_communication" class="bg-white antialiased">
      <div v-if="canChange" class="flex justify-end mt-2 mb-4">
        <button @click="newCommunicationProcess" class="button-primary !px-2.5 !py-1 text-xs">
          <Icon name="fa6-solid:envelopes-bulk" />
          <span class="ml-1">{{ t('customer_service_block.new_comms_process') }}</span>
        </button>
      </div>

      <div class="h-content max-h-[40vh] overflow-y-auto mb-10">
        <CommunicationMiniDetail :person_ids="person_ids" @update:count="updateCommunicationCount"
          @show-detail="showDetail" :contract_id="contract.id" />
      </div>
    </section>

    <section v-if="activeTab === 'price_rate'" role="tabpanel" id="tab_price_rate"
      class="bg-white antialiased py-2 mb-10">
      <div class="flex items-center justify-between mt-2 mb-4 gap-2 flex-wrap">
        <p class="text-sm text-slate-600">
          {{ $t('contract_block.bop_tariff') }}:
          <span class="font-semibold text-slate-900">
            {{ contract?.tarifa_bop || $t('contract_block.bop_tariff_no_date') }}
          </span>
        </p>

        <button v-if="canChange" @click="changePriceRates" class="button-primary !px-2.5 !py-1 text-xs">
          <Icon name="fa6-solid:tag" />
          <span class="ml-1">{{ t('common.modify') }} {{ t('common.price_rates') }}</span>
        </button>
      </div>

      <div v-for="(rates, spToken) in groupedPriceRates" :key="spToken" class="mb-4">
        <details class="bg-slate-50 border rounded-md" open>
          <summary class="font-semibold text-slate-700 p-2 cursor-pointer hover:bg-slate-100">
            <Icon name="fa6-solid:location-dot" class="mr-2 text-slate-500" />
            {{ spToken !== 'N/A' && spToken !== t('common.unknown') ? t('supply_point') + ': ' + spToken : spToken }}
          </summary>

          <div class="p-2 bg-white">
            <div v-for="rate in rates" :key="rate.id" class="mb-2">
              <span v-if="rate.is_bop_reference"
                class="inline-flex items-center gap-1 mb-1 px-2 py-0.5 rounded-md text-xs font-medium bg-emerald-50 text-emerald-700 border border-emerald-300">
                <Icon name="fa6-solid:circle-check" />
                {{ $t('contract_block.bop_tariff_reference') }}
              </span>

              <MoleculesPriceRateListItem :isContractSubregion="true" :price_rate="rate.price_rate"
                :variables="contract.variables" :contract="contract.id" @show-detail="showDetail"
                :isSubRegion="isSubRegion" />
            </div>
          </div>
        </details>
      </div>
    </section>

    <section v-if="activeTab === 'billing_reading'" role="tabpanel" id="tab_billing_reading"
      class="bg-white antialiased">
      <div class="flex justify-end items-center gap-4 mt-2 mb-4">
        <label class="inline-flex shrink-0 items-center gap-1.5 text-sm text-slate-600 cursor-pointer select-none">
          <input type="checkbox" v-model="showControlReadings"
            class="h-3.5 w-3.5 rounded border-slate-300 text-sky-600 focus:ring-sky-500" />
          <span>{{ t('billing_block.show_control_readings') }}</span>
        </label>
        <button v-if="canChange" :disabled="!contract?.supply_point_default || !contract?.supply_point_default?.meter_code"
          @click="modifyReadings"
          class="button-primary !px-2.5 !py-1 text-xs disabled:opacity-50 disabled:cursor-not-allowed">
          <Icon name="fa6-solid:droplet" />
          <span class="ml-1">{{ t('common.modify') }} {{ t('readings') }}</span>
        </button>
      </div>

      <div class="h-[40vh] overflow-y-auto mb-10">
        <ReadingDetail :contract_ids="[contract.id]" :isSubRegion="isSubRegion" :show-control="showControlReadings" external-control-toggle @show-detail="showDetail" />
      </div>
    </section>

    <section v-if="activeTab === 'tasks'" role="tabpanel" id="tab_tasks" class="bg-white antialiased">
      <div v-if="canChange" class="flex justify-end mt-2 mb-4">
        <button @click="showDetail('CalendarTaskEdit', null)" class="button-primary !px-2.5 !py-1 text-xs">
          <Icon name="fa6-solid:calendar" />
          <span class="ml-1">{{ t('common.add') }} {{ t('dashboard.task') }}</span>
        </button>
      </div>

      <CalendarTaskList :id="null" :data="contract.calendar_tasks" :isSubRegion="isSubRegion" @show-detail="showDetail"
        @refresh="handleChange" />
    </section>

    <!-- ========================================================= -->
    <!-- FACTURES -->
    <!-- ========================================================= -->

    <section v-if="activeTab === 'invoices'" role="tabpanel" id="tab_invoices" class="bg-white antialiased">
      <div v-if="canChange || showInvoiceViewToggle" class="flex flex-wrap items-center mt-2 mb-4 gap-2">
        <!-- Desplegables compactes: factures o pressupostos, i per períodes o totes (es recorden per navegador) -->
        <template v-if="showInvoiceViewToggle">
          <select :value="invoiceListMode" @change="onInvoiceListModeSelect($event.target.value)"
            :aria-label="t('invoices') + ' / ' + t('common.budgets')" :disabled="invoicesByPeriod.loading"
            class="text-xs border border-slate-300 rounded py-1 pl-2 pr-7 text-slate-600 disabled:opacity-60">
            <option v-for="option in invoiceListTypeOptions" :key="option.value" :value="option.value">
              {{ option.label }}
            </option>
          </select>
          <select :value="invoicesByPeriod.viewMode" @change="invoicesByPeriod.setViewMode($event.target.value)"
            :aria-label="t('contract_block.invoices_view')" :disabled="invoicesByPeriod.loading"
            class="text-xs border border-slate-300 rounded py-1 pl-2 pr-7 text-slate-600 disabled:opacity-60">
            <option v-for="option in invoiceViewOptions" :key="option.value" :value="option.value">
              {{ option.label }}
            </option>
          </select>
        </template>

        <div class="flex-1"></div>

        <AtomsDownloadXlsxButton v-if="showInvoiceViewToggle && invoiceExportRows.length"
          :rows="invoiceExportRows" :columns="invoiceExportColumns" :file-name="invoiceExportFileName"
          :sheet-name="invoiceListLabel" class="!px-2.5 !py-1 text-xs"
          :disabled="invoicesByPeriod.loading || invoicesByPeriod.error" />

        <template v-if="canChange">
        <!-- Amb l'enviament agrupat actiu, el botó per cancel·lar-lo queda a la vista -->
        <button v-if="groupedInvoiceMode" type="button" @click="toggleGroupedInvoiceMode"
          class="button-primary !px-2.5 !py-1 text-xs flex items-center justify-center">
          <Icon name="fa6-solid:xmark" class="text-white" />
          <span class="ml-1">{{ t('contract_block.cancel_grouped_sends') }}</span>
        </button>

        <button @click="showDetail('AddInvoiceBudget', null)" class="button-primary !px-2.5 !py-1 text-xs">
          <Icon name="fa6-solid:coins" />
          <span class="ml-1">{{ t('common.add') }} {{ t('billing_block.custom_invoice') }}</span>
        </button>

        <!-- La resta d'accions, al menú dels tres punts (com a la capçalera de la regió) -->
        <div class="relative w-8 h-7 shrink-0">
          <OptionsDropdown id="ContractInvoiceTabOptions">
            <DropdownOption v-if="!groupedInvoiceMode" @click="toggleGroupedInvoiceMode">
              <Icon name="reicon:envelopes-filled" class="display-inline mr-2" />
              {{ t('contract_block.grouped_sends') }}
            </DropdownOption>
            <DropdownOption @click="manageGeneralInvoices">
              <Icon name="fa6-solid:layer-group" class="display-inline mr-2" />
              {{ t('contract_block.general_invoices') }}
            </DropdownOption>
            <DropdownOption @click="openHistoryReportModal">
              <Icon name="fa6-solid:file-lines" class="display-inline mr-2" />
              {{ t('common.billing_history_report') }}
            </DropdownOption>
            <DropdownOption @click="showDetail('MassiveInvoiceDownload', null)">
              <Icon name="fa6-solid:download" class="display-inline mr-2" />
              {{ t('common.massive_invoice_download') }}
            </DropdownOption>
          </OptionsDropdown>
        </div>
        </template>
      </div>

      <InvoiceReportModal :show="showHistoryReportModal" :title="t('common.billing_history_report')"
        :generate="generateHistoryReport" @close="showHistoryReportModal = false" />

      <AtomsTabs v-if="contract.general_invoice || configStore.invoiceSettlementEnabled">
        <li class="me-2">
          <a href="#tab_invoice_invoices" @click.prevent="setInvoiceActiveTab('invoice_invoices')"
            :class="{ 'text-sky-600 border-sky-600': invoiceActiveTab === 'invoice_invoices', 'hover:text-gray-600 hover:border-gray-300': invoiceActiveTab !== 'invoice_invoices' }">
            {{ $t("invoices") }} ({{ invoices_count }})
          </a>
        </li>

        <li v-if="configStore.invoiceSettlementEnabled" class="me-2">
          <a href="#tab_invoice_settlements" @click.prevent="setInvoiceActiveTab('invoice_settlements')"
            :class="{ 'text-sky-600 border-sky-600': invoiceActiveTab === 'invoice_settlements', 'hover:text-gray-600 hover:border-gray-300': invoiceActiveTab !== 'invoice_settlements' }">
            {{ $t("invoice_settlements_tab") }}<template v-if="settlementsCount !== null"> ({{ settlementsCount }})</template>
          </a>
        </li>

        <li v-if="contract.general_invoice" class="me-2">
          <a href="#tab_invoice_generals" @click.prevent="setInvoiceActiveTab('invoice_generals')"
            :class="{ 'text-sky-600 border-sky-600': invoiceActiveTab === 'invoice_generals', 'hover:text-gray-600 hover:border-gray-300': invoiceActiveTab !== 'invoice_generals' }">
            {{ $t("billing_block.general_invoices") }} ({{ generalInvoiceRuns.length }})
          </a>
        </li>
      </AtomsTabs>

        <section v-if="invoiceActiveTab === 'invoice_invoices' && invoicesByPeriod" class="mb-10 mt-2">
          <div v-if="isPeriodView && periodYears.length" class="flex flex-wrap items-end gap-2 border-b border-gray-200">
            <AtomsTabs class="flex-1 min-w-0 !mb-0">
              <li v-for="row in visibleYearTabs" :key="row.year" class="me-2">
                <a :href="`#tab_invoice_year_${row.year}`" @click.prevent="selectYear(row.year)"
                  :class="{ 'text-sky-600 border-sky-600': invoicesByPeriod.activeYear === row.year, 'hover:text-gray-600 hover:border-gray-300': invoicesByPeriod.activeYear !== row.year }">
                  {{ yearLabel(row.year) }} ({{ row.count }})
                </a>
              </li>
            </AtomsTabs>

            <select v-if="hiddenYears.length" @change="addYearTab" :aria-label="t('contract_block.invoices_more_years')"
              class="mb-1 text-xs border border-slate-300 rounded py-1 pl-2 pr-7 text-slate-600">
              <option value="">{{ t('contract_block.invoices_more_years') }}</option>
              <option v-for="row in hiddenYears" :key="row.year" :value="String(row.year)">
                {{ yearLabel(row.year) }} ({{ row.count }})
              </option>
            </select>
          </div>

          <div v-if="invoicesByPeriod.loading" class="flex justify-center items-center mt-5 mb-10">
            <Icon name="fa6-solid:spinner" class="animate-spin text-2xl text-slate-500" />
            <span class="ml-2">{{ $t('common.loading') }}...</span>
          </div>

          <div v-else-if="invoicesByPeriod.error"
            class="mt-3 p-2 text-sm text-red-700 bg-red-50 border border-red-200 rounded flex items-center gap-2">
            <Icon name="fa6-solid:triangle-exclamation" />
            <span>{{ t('contract_block.invoices_load_error') }}</span>
            <button type="button" class="underline" @click="invoicesByPeriod.load()">{{ t('contract_block.invoices_retry') }}</button>
          </div>

          <template v-else-if="!isPeriodView">
            <div v-if="!invoicesByPeriod.listInvoices.length" class="footering text-slate-500 p-2">
              {{ $t('common.no_records') }}
            </div>
            <template v-else>
              <InvoiceMiniDetail rounded-table :item="invoicesByPeriod.listInvoices" :contract="contract" @show-detail="showDetail"
                :isSubRegion="isSubRegion" :autoCols="true"
                :grouped-invoice-mode="groupedInvoiceMode" :list-type="invoiceListMode" />
              <div class="border-t border-gray-100 p-2" v-if="invoicesByPeriod.listPagination.totalPages > 1">
                <Pagination :pagination="invoicesByPeriod.listPagination"
                  @update:page="(page) => invoicesByPeriod.loadListPage(page)" />
              </div>
            </template>
          </template>

          <div v-else-if="!invoiceCycles.length" class="footering text-slate-500 p-2">
            {{ $t('common.no_records') }}
          </div>

          <!-- Grouped sends select across months: the whole year in a single list. -->
          <InvoiceMiniDetail rounded-table v-else-if="groupedInvoiceMode" :item="invoicesByPeriod.invoices" :contract="contract"
            @show-detail="showDetail" :isSubRegion="isSubRegion" :autoCols="true" :grouped-invoice-mode="true"
            :list-type="invoiceListMode" class="mt-2" />

          <template v-else>
            <div v-for="(group, index) in invoiceCycles" :key="`${invoicesByPeriod.activeYear}-${group.key}`"
              class="mt-2 border border-slate-200 rounded">
              <button type="button" @click="toggleCycle(group, index)"
                class="w-full flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 bg-slate-50 text-left text-sm">
                <Icon name="fa6-solid:angle-down" class="text-slate-500 transition-transform duration-200"
                  :class="{ '-rotate-90': !isCycleExpanded(group, index) }" />
                <span class="font-semibold text-slate-900">{{ cycleLabel(group.cycle) }}</span>
                <span class="text-slate-500">{{ group.invoices.length }} {{ invoiceListLabel.toLowerCase() }}</span>
                <span class="font-semibold text-slate-700">{{ formatMoneyWithCurrency(group.total) }}</span>
                <span v-for="badge in cyclePaymentBadges(group)" :key="badge.key"
                  class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-medium" :class="badge.class">
                  <Icon :name="badge.icon" />
                  {{ badge.label }}
                </span>
              </button>

              <div v-if="isCycleExpanded(group, index)" class="px-2 pb-2">
                <InvoiceMiniDetail rounded-table :item="group.invoices" :contract="contract" @show-detail="showDetail"
                  :isSubRegion="isSubRegion" :autoCols="true" :list-type="invoiceListMode" />
              </div>
            </div>
          </template>
        </section>

      <!-- v-show: es carrega en obrir la pestanya de factures perquè el recompte surti d'entrada -->
      <section v-if="configStore.invoiceSettlementEnabled && contract.id"
        v-show="invoiceActiveTab === 'invoice_settlements'" class="mb-10 mt-2">
        <ContractInvoiceSettlements :contract-id="contract.id" @show-detail="showDetail"
          @update:count="settlementsCount = $event" />
      </section>

      <section v-if="invoiceActiveTab === 'invoice_generals'" class="mb-10 mt-2">
        <div v-if="invoicesLoading" class="flex justify-center items-center mt-5 mb-10">
          <Icon name="fa6-solid:spinner" class="animate-spin text-2xl text-slate-500" />
          <span class="ml-2">{{ $t('common.loading') }}...</span>
        </div>

        <template v-else>
          <div v-for="(run, index) in generalInvoiceRuns" :key="run.key" class="mb-3 border border-slate-200 rounded">
            <div class="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 bg-slate-50">
              <button type="button" @click="toggleRun(run, index)"
                class="flex flex-1 min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-left text-sm">
                <Icon name="fa6-solid:angle-down" class="text-slate-500 transition-transform duration-200"
                  :class="{ '-rotate-90': !isRunExpanded(run, index) }" />
                <span class="font-semibold text-slate-900">{{ run.label }}</span>
                <span v-if="run.issue_date" class="text-slate-500">{{ formatDate(run.issue_date) }}</span>
                <span class="text-slate-500">{{ run.invoices.length }} {{ $t('invoices').toLowerCase() }}</span>
                <span class="font-semibold text-slate-700">{{ formatMoneyWithCurrency(run.total) }}</span>
              </button>

              <button type="button" @click="downloadGeneralSummary(run.invoice_id)"
                :disabled="downloadingSummaryId === run.invoice_id" class="button-default-xs flex items-center gap-1">
                <Icon :name="downloadingSummaryId === run.invoice_id ? 'fa6-solid:spinner' : 'fa6-solid:file-pdf'"
                  :class="{ 'animate-spin': downloadingSummaryId === run.invoice_id }" />
                <span>{{ $t('billing_block.general_invoices_summary_pdf') }}</span>
              </button>
            </div>

            <div v-if="isRunExpanded(run, index)" class="px-2 pb-2">
              <InvoiceMiniDetail rounded-table :item="run.invoices" :contract="contract" @show-detail="showDetail"
                :isSubRegion="isSubRegion" :exportable="true"
                :export-file-name="`factures_generals_${contract?.token || contract?.id || ''}_${run.issue_date || run.key}`" />
            </div>
          </div>

          <div v-if="!generalInvoiceRuns.length" class="footering text-slate-500 p-2">
            {{ $t('common.no_records') }}
          </div>
        </template>
      </section>
    </section>

    <section v-show="activeTab === 'orders'" role="tabpanel" id="tab_orders" class="bg-white antialiased">
      <div v-if="canChange" class="flex justify-end mt-2 mb-4">
        <button @click="newOrder" class="button-primary !px-2.5 !py-1 text-xs">
          <Icon name="fa6-solid:clipboard-list" />
          <span class="ml-1">{{ t('order_block.new_order') }}</span>
        </button>
      </div>

      <div class="h-content max-h-[40vh] overflow-y-auto mb-10">
        <OrderMiniDetail :contract_id="contract.id" :supply_point_ids="contract?.supply_points?.map(sp => sp.id) || []"
          @update:count="updateOrderCount" @show-detail="showDetail" :isSubRegion="isSubRegion" />
      </div>
    </section>

    <section v-if="activeTab === 'bonifications'" role="tabpanel" id="tab_bonifications"
      class="bg-white antialiased py-3 mb-10">
      <div v-if="canChange" class="flex justify-end mt-2 mb-4">
        <button @click="changeBonifications" class="button-primary !px-2.5 !py-1 text-xs">
          <Icon name="fa6-solid:percent" />
          <span class="ml-1">{{ t('common.modify') }} {{ t('contract_block.bonifications_and_variables').toLowerCase() }}</span>
        </button>
      </div>

      <ContractBonificationsVariables :contract="contract" :expired_variables="expired_variables"
        :expired_bonifications="expired_bonifications" :canChange="canChange" @edit-variable="editVariable" />
    </section>

    <section v-if="activeTab === 'bails'" role="tabpanel" id="tab_bails" class="bg-white antialiased">
      <div v-if="contract?.bails?.length > 0" class="mt-3 h-[40vh] overflow-y-auto mb-10 rounded">
        <div v-for="b in contract.bails" :key="b.id" class="mb-3 bg-slate-100 rounded px-2">
          <BailDetail :id="b.id" :data="null" :isSubRegion="isSubRegion" :hideContract="true"
            @show-detail="showDetail" />
        </div>
      </div>
    </section>

    <section v-if="activeTab === 'dataChange'" role="tabpanel" id="tab_dataChange" class="bg-white antialiased">
      <div v-if="canChange" class="flex justify-end mt-2 mb-4">
        <button @click="dataChangeAction" class="button-primary !px-2.5 !py-1 text-xs">
          <Icon name="fa6-solid:address-card" />
          <span class="ml-1">{{ t('common.modify') }}</span>
        </button>
      </div>

      <div>
        <div v-if="!allHistoryEntries?.length">
          <div class="footering text-slate-500 p-2">{{ t('common.no_changes') }}</div>
        </div>

        <template v-for="entry in allHistoryEntries" :key="`${entry._type}-${entry.id}`">
          <DataChange v-if="entry._type === 'datachange'" :object="entry" />

          <article v-else
            class="relative p-2 text-base bg-white group hover:bg-slate-50 px-4 mt-0 pt-0 pb-5 border-l hover:border-slate-400">
            <span class="absolute left-[-5px] top-0 text-[10px]">
              <Icon name="fa6-solid:circle" class="text-slate-400" />
            </span>

            <footer class="flex justify-between items-center pt-1">
              <div class="flex items-center mb-1 gap-3">
                <p class="text-sm text-gray-700">{{ entry.user?.username || t('common.automatic_process') }}</p>

                <p class="inline-flex items-center text-sm text-gray-900 font-semibold">
                  <TimeRelative :datetime="entry.created_at" />
                </p>
              </div>

              <span class="text-xs text-slate-400 uppercase tracking-wide">{{ entry.operation_token }}</span>
            </footer>

            <p class="text-sm flex items-center gap-2 mt-1">
              <span class="font-medium text-slate-600">{{ entry.field_name }}</span>

              <span class="text-slate-400">{{ entry.old_value || t('common.no_value') }}</span>

              <Icon name="fa6-solid:arrow-right" class="text-slate-400 text-xs" />
              <span class="text-slate-900 font-medium">{{ entry.new_value || t('common.no_value') }}</span>
            </p>
          </article>
        </template>
      </div>
    </section>

    <section v-if="activeTab === 'surrogation'" role="tabpanel" id="tab_surrogation" class="bg-white antialiased">
      <div v-if="canChange" class="flex justify-end mt-2 mb-4">
        <button @click="surrogate" class="button-primary !px-2.5 !py-1 text-xs">
          <Icon name="fa6-solid:person-walking-arrow-right" />
          <span class="ml-1">{{ t('contract_block.new_surrogation') }}</span>
        </button>
      </div>

      <div>
        <div v-if="surrogations?.length == 0">
          <div class="footering text-slate-500 p-2">{{ t('common.no_records') }}</div>
        </div>

        <HolderChange v-for="s in surrogations" :key="s.id" :object="s" />
      </div>
    </section>

    <section v-if="activeTab === 'tenantChanges'" role="tabpanel" id="tab_tenantChanges" class="bg-white antialiased">
      <div v-if="canChange" class="flex justify-end mt-2 mb-4">
        <button @click="tenantChange" class="button-primary !px-2.5 !py-1 text-xs">
          <Icon name="fa6-solid:people-arrows" />
          <span class="ml-1">{{ t('contract_block.tenant_changes') }}</span>
        </button>
      </div>

      <div>
        <div v-if="tenant_changes?.length == 0">
          <div class="footering text-slate-500 p-2">{{ t('common.no_records') }}</div>
        </div>

        <TenantChange v-for="tc in tenant_changes" :key="tc.id" :object="tc" />
      </div>
    </section>

    <section v-if="activeTab === 'clauses'" role="tabpanel" id="tab_clauses" class="bg-white antialiased py-3">
      <div v-if="canChange" class="flex justify-end mx-4 mb-2">
        <button @click="emit('show-detail', 'ContractClausesEdit', contract.id)"
          class="button-primary !px-2.5 !py-1 text-xs">
          <Icon name="fa6-solid:paragraph" class="mr-1" />
          {{ t('common.modify') }} {{ t('contract_block.clauses') }}
        </button>
      </div>

      <div v-if="contract.clauses && contract.clauses.length > 0" class="m-4">
        <div v-for="c in contract.clauses" :key="c.id" class="border rounded p-2 bg-slate-100 mb-2">
          <MoleculesClauseDetail :item="c" />
        </div>
      </div>

      <div v-else>
        <div class="footering text-slate-500 p-2">{{ t('common.no_records') }}</div>
      </div>
    </section>

    <section v-if="activeTab === 'documents'" role="tabpanel" id="tab_documents" class="bg-white antialiased py-3">
      <MoleculesContractDocumentsData :contract="contract" @update-item="handleChange" />
    </section>

    <section v-if="activeTab === 'payments'" role="tabpanel" id="tab_payments" class="bg-white antialiased py-3 mb-10">
      <ContractPaymentsList :contract_id="contract.id" @show-detail="showDetail"
        @update:count="(n) => loadedPaymentsCount = n" />
    </section>

    <section v-if="activeTab === 'debt_mng'" role="tabpanel" id="tab_debt_mng" class="bg-white antialiased py-3 mb-10">
      <div class="mb-5">
        <span class="text-slate-500 font-bold my-2">{{ t('common.vulnerable_reqs') }}</span>

        <div class="my-2">
          <VulnerabilityRequestList :contract_id="contract.id" @show-detail="showDetail" />
        </div>
      </div>

      <div class="mb-5">
        <span class="text-slate-500 font-bold my-2">{{ t('claim_block.pay_commitments') }}</span>

        <div class="my-2">
          <CommitmentDepositList :contract_id="contract.id" @show-detail="showDetail" />
        </div>
      </div>

      <div class="mb-5">
        <div class="flex items-center justify-between my-2">
          <span class="text-slate-500 font-bold">{{ t('claim_block.claims_payments') }}</span>

          <button v-if="canChange" @click="newClaimRequest" class="button-primary !px-2.5 !py-1 text-xs">
            <Icon name="fa-solid:exclamation-circle" />
            <span class="ml-1">{{ t('claim_block.new_claim_request') }}</span>
          </button>
        </div>

        <div class="my-2">
          <ClaimRequestList :contract_id="contract.id" :isSubRegion="isSubRegion && !isPinned" @show-detail="showDetail" />
        </div>
      </div>
    </section>

    <section v-if="isPinned && activeTab === 'supply_point'" role="tabpanel" id="tab_supply_point"
      class="bg-white antialiased">
      <div class="mt-3 grid grid-cols-3 gap-2">
        <div
          v-for="supply_point in contract?.supply_points?.filter(sp => sp.id != contract?.supply_point_default?.id)"
          :key="supply_point.id">
          <div class="p-1 rounded border border-slate-300 bg-sky-50">
            <FieldDetail :label="`${$t('common.identification')} ${$t('common.short_supply')}`">
              <button v-if="supply_point" @click="showDetail('SupplyPointRegion', supply_point?.id)"
                class="text-start text-sky-500 hover:no-underline underline hover:text-sky-600">
                {{ supply_point?.token }}
              </button>
            </FieldDetail>

            <FieldDetail :label="$t('address_block.address')" :value="supply_point.address_complete" />

            <FieldDetail :label="$t('service_block.short_supply_type')" :value="supply_point?.source?.name" />

            <FieldDetail :label="$t('service_block.short_type')" :value="supply_point?.supply_type?.name" />

            <FieldDetail :label="$t('service_block.is_potable')"
              :value="supply_point?.is_potable ? $t('common.yes') : $t('common.no')" />

            <FieldDetail :label="$t('meter')">
              <button v-if="supply_point?.meter" @click="showDetail('MeterRegion', supply_point?.meter.id)"
                class="text-start text-sky-500 underline hover:text-sky-600 hover:no-underline">
                {{ supply_point?.meter.code }}
              </button>

              <span v-else>-</span>
            </FieldDetail>
          </div>
        </div>
      </div>

      <div v-if="contract?.supply_points?.length <= 1">
        <div class="footering text-slate-500 p-2">{{ t('contract_block.no_additional_supply_points') }}</div>
      </div>
    </section>

    <section v-if="contract?.contract_request_type?.has_persons && activeTab === 'change_var'" role="tabpanel"
      id="tab_change_var" class="bg-white antialiased py-3">
      <VariablesBonificationsChange :id="contract.id" :object="contract"
        @update:count="updateBonificationVariableChangeCount" />
    </section>
  </div>
</template>