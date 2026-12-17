<script setup>
import { format } from 'date-fns';
import H1Region from '../atoms/H1Region.vue';
import ButtonSeleccio from '~/components/atoms/ButtonSeleccio.vue';
import PersonBankSelect from '~/components/molecules/PersonBankSelect.vue';
import BankDetail from '~/components/molecules/BankDetail.vue';
import SelectPaymentType from '~/components/molecules/SelectPaymentType.vue';

const props = defineProps({
    id: Number,
});

const { t } = useI18n();
const pinnedContractCoversPage = usePinnedContractCoversPage();
const emit = defineEmits(['change']);
const { $CommitmentDepositApiService, $PaymentCommitmentApiService } = useNuxtApp();

const showRegionComponent = ref('');
const showRegion = ref(false);

const loading = ref(true);
const error = ref(null)
const attemptedSave = ref(false);
const saving = ref(false);

const paymentTypeOptionsById = ref([]);

const depositData = ref(null);
const payableInfo = ref({ requested_payments: [], unrequested_amount: 0 });
const linkedPaymentId = ref(null);
const data = ref(null)

const paymentDate = ref()
const paymentAmount = ref(null)
const selectedPaymentMethod = ref(null);
const selectedBankDebit = ref(null);

const newPayerName = ref(null);
const newPayerNIF = ref(null);

const availableBalance = computed(() => {
    return depositData.value.contract_piggy_bank;
});

const linkedPayment = computed(() =>
    payableInfo.value.requested_payments.find(p => p.id === linkedPaymentId.value) || null
);

// Sense pagament vinculat, el nou només pot cobrir quotes encara no sol·licitades.
const isBlocked = computed(() => !linkedPayment.value && Number(payableInfo.value.unrequested_amount) <= 0);
const exceedsUnrequested = computed(() =>
    !linkedPayment.value && Number(paymentAmount.value) > Number(payableInfo.value.unrequested_amount)
);

const isBalanceSelected = computed(() =>
    paymentTypeOptionsById.value[selectedPaymentMethod.value]?.token == 'BALANCE'
);

// Amb saldo, el saldo ha de cobrir sencer el pagament sol·licitat (no es cobra parcialment).
const balanceInsufficient = computed(() =>
    !!linkedPayment.value && isBalanceSelected.value && Number(availableBalance.value) < Number(linkedPayment.value.amount)
);

// Import d'un pagament nou amb saldo: el mínim entre el saldo, el que queda per cobrar i les quotes lliures.
const newBalanceAmount = () => Math.min(
    Number(availableBalance.value),
    Number(depositData.value.remaining),
    Number(payableInfo.value.unrequested_amount),
);

const onLinkedPaymentChange = () => {
    if (linkedPayment.value) {
        paymentAmount.value = Number(linkedPayment.value.amount);
    } else if (isBalanceSelected.value && availableBalance.value > 0) {
        // El camp és desactivat amb saldo: s'ha de recalcular, no deixar-lo buit.
        paymentAmount.value = Math.max(newBalanceAmount(), 0);
    } else {
        paymentAmount.value = null;
    }
};

const paymentTypeExcludeTokens = computed(() =>
    availableBalance.value <= 0 ? ['BALANCE'] : []
);

const getData = async () => {
    loading.value = true
    try {
        const result = await $CommitmentDepositApiService.getDetail(props.id);
        depositData.value = result;
        payableInfo.value = await $CommitmentDepositApiService.getPayableInfo(props.id);
        paymentDate.value = format(new Date(), 'yyyy-MM-dd').toString();

    } catch (err) {
        error.value = err;
        console.error(err)
    } finally {
        loading.value = false;
    }
}

const onPaymentTypesLoaded = ({ byId }) => {
    paymentTypeOptionsById.value = byId;
};

const isValid = () => {
    if (!paymentDate.value) return false;
    if (!paymentAmount.value || paymentAmount.value == 0) return false;
    if (!selectedPaymentMethod.value) return false;
    if (isBlocked.value || exceedsUnrequested.value || balanceInsufficient.value) return false;

    return true;
}

const save = async () => {
    attemptedSave.value = true;
    if (!isValid()) return;

    if (!confirm(t('confirmation_text_block.confirm_pay_payment'))) return;
    saving.value = true;
    try {
        let save_data = {
            commitment_deposit_id: props.id,
            payment_date: paymentDate.value,
            currently_paid: paymentAmount.value,
            payment_type_id: selectedPaymentMethod.value,
            payment_bank: selectedBankDebit.value || null,
            payment_bank_final: selectedBankDebit.value?.iban || null,
            payment_swift_final: selectedBankDebit.value?.swift || null,
            new_payer_name: newPayerName.value && newPayerNIF.value ? newPayerName.value : null,
            new_payer_nif: newPayerName.value && newPayerNIF.value ? newPayerNIF.value : null,
            payment_id: linkedPaymentId.value || null,
            is_guide: false,
        };

        let response = await $PaymentCommitmentApiService.save(save_data);
        emit('change')
    } catch (error) {
        console.error(error);
    } finally {
        saving.value = false;
        attemptedSave.value = false;
    }

}

const onSelectPaymentMethod = () => {
    selectedBankDebit.value = null;
    if (!linkedPayment.value && availableBalance.value > 0 && isBalanceSelected.value) {
        paymentAmount.value = Math.max(newBalanceAmount(), 0);
    }
}

const openPersonBankSelect = () => {
    closeAllRegions();
    showRegionComponent.value = 'PersonBankSelect';
    showRegion.value = true;
};


const onPersonBankSelected = (bank) => {
    selectedBankDebit.value = bank;
    closeAllRegions();
};

const closeAllRegions = () => {
    showRegionComponent.value = '';
    showRegion.value = false;
};

onMounted(async () => {
    await getData()
})

</script>

<template>
    <div class="region__content">
        <!-- OPTIONAL INFO -->
        <div v-if="loading">
            <p>{{ $t('common.loading') }}...</p>
        </div>
        <div v-else-if="error">
            <p>Error: {{ error.message }}</p>
            <p><button @click="getData" class="underline text-sky-500 hover:no-underline">{{ $t('common.load_again')
            }}</button></p>
        </div>
        <div v-else>
            <H1Region class="mb-4">{{ $t('billing_block.new_paid_payment') }}</H1Region>
            <div class="my-2 grid grid-cols-2 gap-4">
                <div class="mb-2 col-span-2">
                    <label class="block text-sm font-medium text-slate-500 mb-2">{{ t('billing_block.link_requested_payment') }}</label>
                    <select v-model="linkedPaymentId" class="input" @change="onLinkedPaymentChange">
                        <option :value="null">{{ t('billing_block.link_requested_payment_new') }}</option>
                        <option v-for="p in payableInfo.requested_payments" :key="p.id" :value="p.id">
                            {{ p.token }} · {{ p.due_date }} · {{ formatMoneyWithCurrency(p.amount) }}
                        </option>
                    </select>
                    <p v-if="!linkedPaymentId" class="text-sm mt-2" :class="isBlocked ? 'text-red-500' : 'text-slate-500'">
                        {{ t('billing_block.unrequested_amount') }}: {{ formatMoneyWithCurrency(payableInfo.unrequested_amount) }}
                    </p>
                    <p v-if="isBlocked" class="text-sm text-red-500 mt-1">{{ t('billing_block.all_installments_requested') }}</p>
                    <p v-else-if="exceedsUnrequested" class="text-sm text-red-500 mt-1">{{ t('billing_block.amount_exceeds_unrequested') }}</p>
                    <p v-else-if="balanceInsufficient" class="text-sm text-red-500 mt-1">{{ t('billing_block.balance_insufficient_linked') }}</p>
                </div>
                <div class="mb-2">
                    <AtomsInputDate v-model="paymentDate" :label="t('billing_block.payment_date')" class="mb-2"
                        :required="true" />
                </div>

                <div class="mb-2">
                    <label class="block text-sm font-medium text-slate-500 mb-2">{{ t('billing_block.total_paid') }}
                        *</label>
                    <input required type="number" v-model="paymentAmount" 
                    :disabled="!!linkedPayment || (paymentTypeOptionsById[selectedPaymentMethod] && paymentTypeOptionsById[selectedPaymentMethod].token == 'BALANCE')"
                        :class="{ 'invalid': attemptedSave && (!paymentAmount || paymentAmount == 0) }" class="input" />
                </div>

                <div class="mb-2 col-span-2">
                    <div class="flex flex-row justify-between gap-4">
                        <div class="w-[65%]">
                            <SelectPaymentType v-if="depositData" v-model="selectedPaymentMethod"
                                :exclude-tokens="paymentTypeExcludeTokens" :model-as-number="true"
                                :invalid="attemptedSave && !selectedPaymentMethod"
                                @change="onSelectPaymentMethod" @loaded="onPaymentTypesLoaded">
                                <template #label>
                                    <label class="block text-sm font-medium text-slate-500 mb-2">
                                        {{ t('common.payment_method') }} *
                                    </label>
                                </template>
                            </SelectPaymentType>
                        </div>
                        <div class="flex self-end"
                            v-if="paymentTypeOptionsById[selectedPaymentMethod] && paymentTypeOptionsById[selectedPaymentMethod].token == 'BALANCE'">
                            <div class="flex items-center gap-2 p-2 rounded border border-slate-300 w-fit">
                                <Icon name="fa6-solid:piggy-bank" class="text-slate-400" />
                                <span class="text-slate-500">
                                    {{ t('contract_block.available_balance') }}
                                </span>
                                <span class="text-green-600 font-bold">
                                    {{ formatMoneyWithCurrency(availableBalance) }}
                                </span>
                            </div>
                        </div>
                    </div>
                    <div class="select_bank mt-3 w-[65%]"
                        v-if="paymentTypeOptionsById[selectedPaymentMethod] && paymentTypeOptionsById[selectedPaymentMethod].token == 'DIRECT_DEBIT'">
                        <div v-if="selectedBankDebit" class="bg-green-100 p-4 rounded relative group">
                            <div>
                                <BankDetail :item="selectedBankDebit" />
                            </div>
                            <button @click="openPersonBankSelect"
                                class="absolute cursor-pointer shadow-md border text-sm w-8 h-8 bg-white right-3 top-3 rounded-md text-slate-600 opacity-0 transition-all duration-300 group-hover:opacity-100">
                                <Icon name="fa6-solid:pencil" />
                            </button>
                        </div>

                        <ButtonSeleccio v-else @click="openPersonBankSelect()" class="py-3">
                            <Icon name="fa6-regular:hand-pointer" class="text-slate-500" />
                            {{ $t('common.select') }} {{ $t('common.iban') }}
                        </ButtonSeleccio>
                    </div>
                </div>

                <div class="mb-2">
                    <label class="block text-sm font-medium text-slate-500 mb-2">
                        {{ t('billing_block.new_payer_name') }} ({{ $t('common.optional') }})
                    </label>
                    <input type="text" v-model="newPayerName" class="input" />
                </div>
                <div class="mb-2">
                    <label class="block text-sm font-medium text-slate-500 mb-2">
                        {{ t('billing_block.new_payer_nif') }} ({{ $t('common.optional') }})
                    </label>
                    <input type="text" v-model="newPayerNIF" class="input" />
                </div>
            </div>
            <hr />
            <div class="flex flex-row-reverse mt-4">
                <button @click="save" :disabled="saving || isBlocked" class="button-primary">
                    <Icon name="fa6-solid:floppy-disk" />&nbsp; {{ $t('common.save') }}
                </button>
            </div>
        </div>
        <!-- Selector d'IBAN: tercera regió que cobreix tota la segona -->
        <Teleport to="body">
      <Transition enter-active-class="transition-transform duration-500 ease-out"
        leave-active-class="transition-transform duration-500 ease-in" enter-from-class="translate-x-full"
        enter-to-class="translate-x-0" leave-from-class="translate-x-0" leave-to-class="translate-x-full">
        <div v-if="showRegion" role="region"
          class="fixed top-0 right-0 h-full w-[48vw] border-l border-gray-100 bg-white shadow-2xl text-base flex flex-col overflow-hidden"
          :class="pinnedContractCoversPage ? 'z-[44]' : 'z-[105]'">
          <div class="mb-3 px-3 py-2">
            <button @click="closeAllRegions()" class="px-2 py-1 text-sky-500 hover:bg-slate-200 active:bg-slate-300">
              <Icon name="fa6-solid:angles-right" class="text-slate-500" />
            </button>
          </div>
          <div class="pl-10 flex-1 overflow-y-auto pb-24 pr-2">
            <PersonBankSelect v-if="showRegionComponent === 'PersonBankSelect'"
              :title="`${$t('common.select')} ${$t('common.iban')}`" :persons="[depositData.contract.holder]"
              @selected-item="onPersonBankSelected" />
          </div>
        </div>
      </Transition>
    </Teleport>
    </div>

</template>