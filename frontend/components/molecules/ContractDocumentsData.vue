<script setup>
import { IDENTITY_FILE_EXTENSIONS, mentionsIdentityDocument, isIdentityFileToPreview, hasReviewableExtension, previewMimeType } from '~/utils/identityDocument';
import { ref, watch, onMounted, onBeforeUnmount, computed } from 'vue';
import { useToast } from 'vue-toastification';
import FieldDetail from '../atoms/FieldDetail.vue';
import { useConfigStore } from '~/stores/useConfigStore';
import { storeToRefs } from 'pinia';
import { formatDate } from '~/utils/date';

const props = defineProps({
    contract: {
        type: Object,
        required: true
    },
    is_request: {
        type: Boolean,
        default: false
    }
})
const { t } = useI18n();
const toast = useToast();
const { $DocumentManagerApiService, $ContractRequestApiService, $ContractApiService, $ContractRequestDocumentationApiService, $ConfiglistApiService, $ContractRequestTypeApiService } = useNuxtApp();

const configStore = useConfigStore();
const { documentSignEnabled } = storeToRefs(configStore);
configStore.fetchDocumentSignEnabled();

const emit = defineEmits(['update-item', 'refresh']);

const loading_file = ref(false);
const loading_contract = ref(false);
const contract = ref(props.contract);

const activeDocumentationFiles = computed(() => {
    return (contract.value?.documentation_files || [])
        .filter(d => d.is_active !== false)
        .slice()
        .sort((a, b) => {
            const dateA = new Date(a.created_at || a.file?.created_at || a.file?.date || 0).getTime();
            const dateB = new Date(b.created_at || b.file?.created_at || b.file?.date || 0).getTime();
            return dateB - dateA;
        });
});

const activeContractFile = computed(() => {
    return contract.value?.contract_file && contract.value.contract_file.is_active !== false
        ? contract.value.contract_file
        : null;
});

/**
 * Id del contracte real associat, per firma OTP (DocumentSign.contract).
 * En una sol·licitud (is_request) només existeix quan ja té un contracte vinculat
 * (p. ex. baixa/canvi de titular). Si no n'hi ha, s'usa `signContractRequestId` en el
 * seu lloc (backend accepta `contract_request_id` mentre la sol·licitud encara no té
 * contracte). Un cop finalitzada la sol·licitud i creat el contracte definitiu, la
 * migració del DocumentSign de contract_request a contract NO és automàtica.
 */
const signContractId = computed(() => {
    if (!props.is_request) return contract.value?.id || null;
    return contract.value?.contract?.id || contract.value?.contract || null;
});

/** Id de la sol·licitud, usat com a fallback mentre encara no hi ha contracte. */
const signContractRequestId = computed(() => {
    if (!props.is_request || signContractId.value) return null;
    return contract.value?.id || null;
});

/** Nom/email/telèfon per preomplir el formulari de firma OTP, a partir de les dades ja disponibles al contracte/sol·licitud. */
const signOtpDefaultName = computed(() => {
    const holder = contract.value?.holder;
    if (!holder) return '';
    return holder.full_name || [holder.name, holder.surname].filter(Boolean).join(' ') || '';
});

const signOtpDefaultEmail = computed(() => {
    const digitalContact = contract.value?.person_contact_email;
    if (digitalContact?.email) return digitalContact.email;
    const contactWithEmail = (contract.value?.contacts || []).find(c => c.email);
    return contactWithEmail?.email || contract.value?.holder?.email || '';
});

const signOtpDefaultPhone = computed(() => {
    const contactWithPhone = (contract.value?.contacts || []).find(c => c.phone);
    return contactWithPhone?.phone || contract.value?.holder?.phone || '';
});

watch(() => props.contract, (newVal) => {
    if (newVal) {
        contract.value = newVal;
        getDocTypes();
    }
}, { deep: true });

const doc_types = ref([]);
// Els tipus venen de la configuració del tipus de sol·licitud (no del catàleg general)
let loadedRequestTypeId = null;
// Documents obligatoris configurats al tipus de sol·licitud (només en una sol·licitud)
const mandatory_types = ref([]);

const normToken = (token) => (token || '').trim().toLowerCase();

const loadMandatoryTypes = async () => {
    const requestTypeId = props.is_request ? contract.value?.type?.id : null;
    if (!requestTypeId) {
        mandatory_types.value = [];
        return;
    }
    // El tipus que porta la sol·licitud és un resum sense documents: es carrega el detall
    let docTypes = contract.value.type.documentation_types;
    if (!docTypes) {
        if (loadedRequestTypeId !== requestTypeId) {
            loadedRequestTypeDocs = (await $ContractRequestTypeApiService.getDetail(requestTypeId))?.documentation_types || [];
            loadedRequestTypeId = requestTypeId;
        }
        docTypes = loadedRequestTypeDocs;
    }
    mandatory_types.value = docTypes.filter(d => d.is_mandatory && d.is_active !== false);
};
let loadedRequestTypeDocs = [];

const isMandatoryToken = (token) => mandatory_types.value.some(m => normToken(m.token) === normToken(token));
const selected_doc_type = ref(null);

// Els documents d'identitat (tipus amb «dni», «nif» o «nie» al token o al nom) només es poden pujar en PDF o imatge.
const DNI_EXTENSIONS = IDENTITY_FILE_EXTENSIONS;
const DNI_ACCEPT = DNI_EXTENSIONS.map(e => '.' + e).join(',');
const isDniType = (docType) => !!docType && (mentionsIdentityDocument(docType.token) || mentionsIdentityDocument(docType.name));
const selected_is_dni = computed(() => isDniType(doc_types.value.find(d => d.id === selected_doc_type.value)));
const isValidDniFile = (file) => DNI_EXTENSIONS.includes((file?.name?.split('.').pop() || '').toLowerCase());
const doc_file = ref(null);
const doc_text = ref('');
const loading_doc_types = ref(true);

const getDocTypes = async () => {
    try {
        const data = await $ConfiglistApiService.getAll('contract/contract-documentation-type');
        doc_types.value = data.results;
        await loadMandatoryTypes();
    } catch (error) {
        console.error('Error getting doc types:', error);
    } finally {
        loading_doc_types.value = false;
    }
}

/** Obligatoris del tipus de sol·licitud i si ja s'han lliurat (mateix token, sense majúscules). */
const requestDocStatus = computed(() => {
    const delivered = new Set(activeDocumentationFiles.value.flatMap(d => [
        d.contract_type?.token && normToken(d.contract_type.token),
        d.type?.token && normToken(d.type.token),
    ]).filter(Boolean));
    return mandatory_types.value.map(d => ({ ...d, delivered: delivered.has(normToken(d.token)) }));
});

const getMimeType = (filename) => {
    const ext = filename.split('.').pop().toLowerCase();
    const mimeTypes = {
        'pdf': 'application/pdf',
        'png': 'image/png',
        'jpg': 'image/jpeg',
        'jpeg': 'image/jpeg',
        'gif': 'image/gif',
        'csv': 'text/csv',
        'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        'xls': 'application/vnd.ms-excel',
        'doc': 'application/msword',
        'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        'txt': 'text/plain',
        'zip': 'application/zip',
        'rar': 'application/x-rar-compressed',
    };
    return mimeTypes[ext] || 'application/octet-stream';
}

const printDoc = async (document_id, document_name) => {
    try {
        const file = await $DocumentManagerApiService.viewDocument(document_id);
        const mimeType = getMimeType(document_name || '');
        const blob = new Blob([file], { type: mimeType });

        const downloadLink = document.createElement('a');
        const downloadUrl = URL.createObjectURL(blob);
        downloadLink.href = downloadUrl;
        downloadLink.download = document_name || `${props.contract.token}`;
        downloadLink.click();

        // Clean up the object URL after download
        setTimeout(() => {
            URL.revokeObjectURL(downloadUrl);
        }, 100);

        /* const newWindow = window.open(downloadUrl, '_blank');

        if (newWindow) {
            setTimeout(() => {
                window.URL.revokeObjectURL(downloadUrl);
            }, 250);
        } */

    } catch (error) {
        console.log(error)
    }
}

const deleteDocument = async (document) => {
    if (!confirm(`${t('confirmation_text_block.confirm_delete_doc')}`)) return;
    try {
        await $ContractRequestDocumentationApiService.doDelete(document);
        contract.value.documentation_files = contract.value.documentation_files.filter(d => d.id !== document.id);
        emit('update-item', contract.value);
        toast.success(t('common.deleted_successfully'));
    } catch (error) {
        toast.error(t('common.delete_failed'));
        console.error('Error deleting document:', error);
    }
}
const deleteContractDocument = async (document) => {
    try {
    if (confirm(t("confirmation_text_block.confirm_exit"))) {
      let del_data = {
        doc_ids: [document.id]
      }
      await $DocumentManagerApiService.deleteItems(del_data);
      contract.value.contract_file = null;
      emit('update-item', contract.value);
      toast.success(t('common.deleted_successfully'));
    }
  }
  catch (error) {
    toast.error(t('common.delete_failed'));
    console.error('Error deleting contract document:', error);
  }
}

// El contracte signat també es previsualitza emmascarat (pot dur-hi una fotocòpia del DNI escanejada).
// Només si és PDF o imatge: els altres formats no es revisen.
const inputContract = async (event) => {
    const file = event.target.files[0];
    event.target.value = '';
    if (!file) return;
    if (hasReviewableExtension(file)) {
        await openDniPreview({ file, docType: null, text: null, isContract: true });
        return;
    }
    await inputDocument(file, true);
}

const inputOther = async () => {
    if (!doc_file.value && !doc_text.value) {
        toast.error(t('common.file_or_text_required'));
        return;
    }
    if (doc_file.value && selected_is_dni.value && !isValidDniFile(doc_file.value)) {
        toast.error(t('common.dni_file_format'));
        return;
    }
    if (doc_file.value && (selected_is_dni.value || isIdentityFileToPreview(doc_file.value))) {
        // Fitxer, tipus i text es fixen ara: el que es previsualitza és el que es desarà.
        await openDniPreview({ file: doc_file.value, docType: selected_doc_type.value, text: doc_text.value || null });
        return;
    }
    await inputDocument(doc_file.value || null, false);
}

// --- Previsualització del document d'identitat emmascarat -------------------------------------
// El servidor emmascara el fitxer i el desa temporalment; l'usuari el valida i la pujada només
// envia el token. Si el descarta, el servidor l'esborra.
const dni_preview = ref(null); // { token, url, is_pdf, masked, unverified }
const loading_preview = ref(false);
let unmounted = false;

const revokeDniPreviewUrl = () => {
    if (dni_preview.value?.url) URL.revokeObjectURL(dni_preview.value.url);
};

const resetDniSelection = () => {
    doc_file.value = null;
    const input = document.getElementById('docFile');
    if (input) input.value = '';
};

const openDniPreview = async (selection) => {
    loading_preview.value = true;
    let token = null;
    try {
        const response = await $DocumentManagerApiService.previewDni(selection.file);
        token = response.token;
        if (unmounted) {
            // S'ha tancat la pantalla mentre es preparava: es descarta al servidor.
            await $DocumentManagerApiService.discardDniPreview(token).catch(() => {});
            return;
        }
        if (!response.enabled) {
            // No es revisa (desactivat o fitxer massa gran): el servidor no n'ha desat cap còpia i es puja directament.
            token = null;
            await inputDocument(selection.file, !!selection.isContract, null, selection);
            return;
        }
        if (selection.isContract && !response.masked && !response.unverified) {
            // Contracte signat sense res a tapar: no cal que l'usuari ho validi, es puja directament.
            const claimed = token;
            token = null;
            await inputDocument(null, true, claimed, selection);
            return;
        }
        const blob = await $DocumentManagerApiService.getDniPreview(token);
        if (unmounted) {
            await $DocumentManagerApiService.discardDniPreview(token).catch(() => {});
            return;
        }
        const preview_type = previewMimeType(response.content_type, blob.type);
        const is_pdf = preview_type === 'application/pdf';
        dni_preview.value = {
            token,
            url: URL.createObjectURL(new Blob([blob], { type: preview_type })),
            is_pdf,
            masked: response.masked,
            selection,
            unverified: !!response.unverified,
        };
    } catch (error) {
        console.error('Error previewing DNI:', error);
        if (token) await $DocumentManagerApiService.discardDniPreview(token).catch(() => {});
        toast.error(t('common.error_save'));
    } finally {
        loading_preview.value = false;
    }
};

const confirmDniPreview = async () => {
    const preview = dni_preview.value;
    if (!preview) return;
    dni_preview.value = null;
    URL.revokeObjectURL(preview.url);
    await inputDocument(null, !!preview.selection.isContract, preview.token, preview.selection);
};

const cancelDniPreview = async () => {
    const preview = dni_preview.value;
    dni_preview.value = null;
    // La selecció es buida abans d'esperar el servidor, perquè l'usuari no en perdi una de nova.
    // (El contracte signat no passa pel formulari de documents: no hi ha res a buidar.)
    if (!preview?.selection?.isContract) resetDniSelection();
    if (preview) {
        URL.revokeObjectURL(preview.url);
        await $DocumentManagerApiService.discardDniPreview(preview.token).catch(() => {});
    }
};

onBeforeUnmount(() => {
    unmounted = true;
    // Si es tanca la pantalla amb una previsualització oberta, es descarta al servidor.
    if (dni_preview.value) {
        revokeDniPreviewUrl();
        $DocumentManagerApiService.discardDniPreview(dni_preview.value.token).catch(() => {});
    }
});

// `selection`: tipus i text fixats en previsualitzar (si no, els que hi ha ara als camps).
const inputDocument = async (file, is_contract = false, preview_token = null, selection = null) => {
    loading_file.value = !is_contract;
    loading_contract.value = is_contract;
    try {
        let response = null;
        let save_data = {
            id: contract.value.id,
            file: file,
            dni_preview_token: preview_token,
            is_contract: is_contract,
            contract_type: selection ? selection.docType : selected_doc_type.value,
            text: selection ? selection.text : (doc_text.value || null),
        };

        if (props.is_request) {
            response = await $ContractRequestApiService.saveFile(save_data);
        } else {
            response = await $ContractApiService.saveFile(save_data);
        }
        
        if (response) {
            if (response.documentation_files !== undefined) {
                contract.value = response;
                emit('update-item', response);
            } else {
                emit('refresh');
            }
            toast.success(t("common.doc_correct_upload"));
        }
        // const response = await $ContractApiService.saveFile(save_data);
    } catch (error) {
        toast.error(t("common.error_save"));
        console.error('Error saving document:', error);
    } finally {
        loading_file.value = false;
        loading_contract.value = false;
        selected_doc_type.value = null;
        doc_file.value = null;
        doc_text.value = '';
    }
};

const handleDocumentUpdate = async (file) => {
    if (file && selected_is_dni.value && !isValidDniFile(file)) {
        toast.error(t('common.dni_file_format'));
        doc_file.value = null;
        const input = document.getElementById('docFile');
        if (input) input.value = '';
        return;
    }
    doc_file.value = file;
}

onMounted(async () => {
    await getDocTypes();
});

</script>

<template>
    <div>
        <MoleculesDocumentSignStatus v-if="documentSignEnabled && (signContractId || signContractRequestId)" :contractId="signContractId"
            :contractRequestId="signContractRequestId" :contractFileId="activeContractFile?.id"
            :defaultName="signOtpDefaultName" :defaultEmail="signOtpDefaultEmail" :defaultPhone="signOtpDefaultPhone" />

        <div v-if="activeContractFile" class="mb-10">
            <button
                class="px-4 py-2 text-gray-700 border border-gray-300 rounded shadow-sm hover:bg-gray-100 focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-sky-500 transition-all duration-200 w-full flex gap-3 items-center mb-2 bg-green-50"
                @click="printDoc(activeContractFile.id, activeContractFile.document_name)">
                <Icon name="fa6-regular:file" class="text-slate-500" />
                <span class="font-semibold">
                    {{ t('contract_block.signed_contract') }}
                </span>
                <span v-if="activeContractFile.created_at || activeContractFile.date || contract?.signature_date || contract?.created_at"
                    class="text-xs text-slate-500 bg-white px-2 py-0.5 rounded border border-slate-200 shrink-0 flex items-center gap-1">
                    <Icon name="fa6-regular:calendar-days" class="text-slate-400 text-[11px]" />
                    {{ formatDate(activeContractFile.created_at || activeContractFile.date || contract?.signature_date || contract?.created_at) }}
                </span>
                <span class="px-4 text-slate-500 ml-auto flex items-center gap-2">
                    {{ activeContractFile.document_name }}
                    <button @click.stop="deleteContractDocument(activeContractFile)"
                        class="rounded-lg text-red-500 bg-white m-auto p-auto hover:text-red-700 flex items-center">
                        <Icon name="fa6-solid:trash" class="m-auto" />
                    </button>
                </span>
            </button>
        </div>

        <div v-else-if="!is_request" class="mb-10 flex justify-between">
            <!-- <span class="footering text-slate-500 p-2">
                {{ t('contract_block.no_signed_contract') }}
            </span> -->
            <!-- <fieldset class="mb-3 border px-3 py-2 bg-sky-50 w-full rounded gap-3">
                <label class="inline-block" :class="'text-slate-400'">
                    {{ t('common.add') }} {{ t('common.doc') }}
                </label>
                <span class="flex gap-3 pl-1 pt-1">
                    <AtomsInputFile @update="handleDocumentUpdate"
                        :name="'contractFile'" :uploaded="null" :fullWidth="true"
                        class="w-full" />
                </span>
            </fieldset> -->
            <span class="footering text-slate-400 py-2">
                {{ t('contract_block.no_signed_contract') }}
            </span>
            <div>
                <input type="file" @change="inputContract" ref="file" style="display: none" />
                <button v-if="!activeContractFile && !loading_contract && !loading_preview" @click="$refs.file.click()"
                    class="button-default-xs">
                    <Icon name="fa-solid:plus" class="text-slate-500 mr-1" />
                    {{ $t('common.add') }}
                </button>
                <button v-else-if="loading_contract || loading_preview" class="button-default" :disabled="true">
                    <Icon name="fa-solid:spinner" class="text-slate-500 mr-1 animate-spin" />
                    {{ loading_preview ? t('common.dni_preview_loading') : t('common.uploading') + '...' }}
                </button>
            </div>
        </div>

        <div class="flex items-center justify-between gap-x-2">
            <FieldDetail :label="$t('common.documentation')"></FieldDetail>

            <!-- <div>
                <input type="file" @change="inputOther" ref="fileOther" style="display: none" />
                <button v-if="!loading_file" @click="$refs.fileOther.click()" class="button-default-xs">
                    <Icon name="fa-solid:plus" class="text-slate-500 mr-1" />
                    {{ $t('common.add') }}
                </button>
                <button v-else-if="loading_file" class="button-default" :disabled="true">
                    <Icon name="fa-solid:spinner" class="text-slate-500 mr-1 animate-spin" />
                    {{ t('common.uploading') }}...
                </button>
            </div> -->
        </div>
        <hr class="my-2" />
        <div v-if="requestDocStatus.length > 0" class="mb-3 flex flex-col gap-2">
            <div v-for="d in requestDocStatus" :key="d.id"
                class="flex items-center gap-2 px-3 py-2 rounded border text-sm"
                :class="d.is_mandatory
                    ? (d.delivered ? 'bg-emerald-50 border-emerald-400 border-l-4' : 'bg-rose-50 border-rose-400 border-l-4')
                    : 'bg-sky-50 border-slate-200'">
                <Icon :name="d.delivered ? 'fa6-solid:circle-check' : 'fa6-regular:file'"
                    :class="d.delivered ? 'text-emerald-600' : 'text-slate-500'" />
                <span class="font-semibold">{{ d.list_name || d.name }}</span>
                <span v-if="d.is_mandatory"
                    class="px-2 py-0.5 rounded-full text-xs font-semibold uppercase tracking-wide"
                    :class="d.delivered ? 'bg-emerald-100 text-emerald-700' : 'bg-rose-100 text-rose-700'">
                    <Icon :name="d.delivered ? 'fa6-solid:circle-check' : 'fa6-solid:asterisk'" class="mr-1" />{{ t('common.mandatory') }}
                </span>
            </div>
        </div>
        <div class="bg-gradient-to-br from-slate-50 to-sky-50 rounded-lg p-4 mb-3 border border-slate-200 shadow-sm">
            <div class="flex flex-col sm:flex-row gap-3 items-stretch sm:items-end">
                <div class="flex-1 min-w-0">
                    <label for="doc_type" class="block text-xs font-medium text-slate-600 mb-1.5">
                        {{ $t('common.doc_type') }} <span class="text-red-500">*</span>
                    </label>
                    <select v-model="selected_doc_type" id="doc_type" :disabled="loading_preview || !!dni_preview"
                        class="w-full px-3 py-2.5 text-sm border border-slate-300 rounded-lg bg-white shadow-sm transition-all">
                        <option value="">{{ $t('common.select') }}...</option>
                        <option v-for="docType in doc_types" :value="docType.id" :key="docType.id">
                            {{ docType.list_name || docType.name }}<template v-if="isMandatoryToken(docType.token)"> *</template>
                        </option>
                    </select>
                </div>

                <div class="flex-1 min-w-0">
                    <label class="block text-xs font-medium text-slate-600 mb-1.5">
                        {{ $t('common.text') }}
                        <span class="text-slate-400 font-normal"></span>
                    </label>
                    <input v-model="doc_text" type="text" :disabled="loading_preview || !!dni_preview"
                        class="w-full px-3 py-2.5 text-sm border border-slate-300 rounded-lg bg-white shadow-sm transition-all"
                        :placeholder="$t('common.optional')" />
                </div>

                <div class="flex-1 min-w-0">
                    <label class="block text-xs font-medium text-slate-600 mb-1.5">
                        {{ $t('common.file') }}
                        <span class="text-slate-400 font-normal"></span>
                    </label>
                    <AtomsInputFile @update="handleDocumentUpdate" :name="'docFile'" :uploaded="null" :fullWidth="true" :dni-preview="false"
                        :accept="selected_is_dni ? DNI_ACCEPT : undefined"
                        class="w-full" />
                </div>

                <button v-if="!loading_file && !loading_preview" @click="inputOther" :disabled="!selected_doc_type || (!doc_file && !doc_text)"
                    class="button-secondary flex items-center gap-x-2">
                    <Icon name="fa-solid:plus" class="text-white my-0.5" />
                    <span class="my-0.5">{{ $t('common.add') }}</span>
                </button>
                <button v-else disabled class="button-default flex items-center gap-x-2">
                    <Icon name="fa-solid:spinner" class="animate-spin my-0.5" />
                    <span class="my-0.5">{{ loading_preview ? t('common.dni_preview_loading') : t('common.uploading') + '...' }}</span>
                </button>
            </div>
        </div>
        <div v-if="activeDocumentationFiles && activeDocumentationFiles.length > 0">
            <div v-for="d in activeDocumentationFiles" class="flex items-start grid grid-cols-[1fr,25px] gap-x-2">
                <div class="button-default w-full flex flex-col gap-1 items-start mb-2">
                    <div class="flex gap-3 items-center w-full">
                        <Icon name="fa6-regular:file" class="text-slate-500 shrink-0" />
                        <span class="font-semibold truncate min-w-0">
                            {{ d.type ? (d.type.list_name || d.type.name) : (d.contract_type?.list_name || d.contract_type?.name) }}
                        </span>
                        <span v-if="d.created_at || d.file?.created_at || d.file?.date"
                            class="text-xs text-slate-500 bg-slate-100 px-2 py-0.5 rounded border border-slate-200 shrink-0 flex items-center gap-1"
                            :title="t('common.date') || 'Data'">
                            <Icon name="fa6-regular:calendar-days" class="text-slate-400 text-[11px]" />
                            {{ formatDate(d.created_at || d.file?.created_at || d.file?.date) }}
                        </span>
                        <button v-if="d.file" @click="printDoc(d.file.id, d.file.document_name)"
                            class="ml-auto text-sky-600 hover:text-sky-800 text-xs flex items-center gap-1 shrink-0">
                            <Icon name="fa6-solid:download" class="text-[10px]" />
                            {{ d.file.document_name }}
                        </button>
                    </div>
                    <div v-if="d.text" class="pl-6 text-slate-500 italic text-sm">
                        {{ d.text }}
                    </div>
                </div>
                <button @click="deleteDocument(d)"
                    class="rounded-lg text-red-500 bg-white m-auto p-auto hover:text-red-700 flex items-center mt-3">
                    <Icon name="fa6-solid:trash" class="m-auto" />
                </button>
            </div>
        </div>
        <div v-else>
            <span class="footering text-slate-500 p-2">
                {{ t('common.no_data_found') }}
            </span>
        </div>

        <!-- Previsualització del document d'identitat emmascarat -->
        <div v-if="dni_preview" class="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
            <div class="bg-white rounded-lg shadow-xl w-full max-w-3xl max-h-[92vh] flex flex-col">
                <div class="px-5 py-3 border-b border-slate-200">
                    <h3 class="font-semibold text-slate-700">{{ t('common.dni_preview_title') }}</h3>
                    <p class="text-xs text-slate-500 mt-1">{{ t('common.dni_preview_hint') }}</p>
                    <p v-if="dni_preview.unverified" class="text-xs text-red-700 bg-red-50 border border-red-200 rounded px-2 py-1 mt-2">
                        {{ t('common.dni_preview_unverified') }}
                    </p>
                    <p v-else-if="!dni_preview.masked" class="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded px-2 py-1 mt-2">
                        {{ t('common.dni_preview_not_masked') }}
                    </p>
                </div>
                <div class="flex-1 overflow-auto bg-slate-100 p-3 min-h-[300px]">
                    <iframe v-if="dni_preview.is_pdf" :src="dni_preview.url" class="w-full h-[65vh] bg-white rounded"></iframe>
                    <img v-else :src="dni_preview.url" class="max-w-full max-h-[65vh] mx-auto rounded shadow" alt="" />
                </div>
                <div class="px-5 py-3 border-t border-slate-200 flex justify-end gap-2">
                    <button @click="cancelDniPreview" class="button-default">{{ t('common.dni_preview_cancel') }}</button>
                    <button @click="confirmDniPreview" class="button-secondary">{{ t('common.dni_preview_confirm') }}</button>
                </div>
            </div>
        </div>
    </div>

</template>