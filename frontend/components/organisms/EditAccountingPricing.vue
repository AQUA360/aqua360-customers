<script setup>
import { onMounted } from 'vue';
import { checkPermission } from '~/middleware/permission';
import {
    createAccountingPricingContext,
    provideAccountingPricingContext,
} from '~/composables/accounting-pricing/context';
import { AP_FIELD_THEME } from '~/composables/accounting-pricing/accountingPricingUtils';
import { useAccountingPricingWatchers } from '~/composables/accounting-pricing/useAccountingPricingWatchers';
import AccountingPricingHeader from './accounting-pricing/AccountingPricingHeader.vue';
import AccountingPricingStepTabs from './accounting-pricing/AccountingPricingStepTabs.vue';
import AccountingPricingRelationsStep from './accounting-pricing/AccountingPricingRelationsStep.vue';
import AccountingPricingValuesStep from './accounting-pricing/AccountingPricingValuesStep.vue';
import AccountingPricingAdditionalLineModal from './accounting-pricing/AccountingPricingAdditionalLineModal.vue';

const { $PriceRateApiService } = useNuxtApp();

const props = defineProps({
    id: {
        type: Number,
        default: null,
    },
});

const emit = defineEmits(['close', 'changed']);

// The form state and logic live in composables (composables/accounting-pricing/), built in dependency
// order on one shared context that every child component injects.
const ctx = createAccountingPricingContext(props, emit);
provideAccountingPricingContext(ctx);
useAccountingPricingWatchers(ctx);

const { formStep, getData, loading, loadingData, objectPermissions, save, t, toast } = ctx;

onMounted(async () => {
    objectPermissions.value = await checkPermission($PriceRateApiService);
    if (!objectPermissions.value.can_change) {
        toast.error(t('common.no_permissions'));
        emit('close');
        return;
    }
    await getData();
});
</script>

<template>
    <div v-if="objectPermissions?.can_change" class="region__content pr-4 pb-8 text-base"
        :class="AP_FIELD_THEME">
        <AccountingPricingHeader />

        <AccountingPricingStepTabs />

        <div class="relative rounded-b-lg rounded-tr-lg border border-sky-300 bg-white">
            <span class="absolute right-0 top-0 z-[1] h-11 w-1.5 rounded-bl-md rounded-tr-md bg-sky-700" />

            <div v-if="loading || loadingData" class="flex items-center justify-center p-10">
                <AtomsAppLoading />
            </div>

            <form v-else class="[counter-reset:ap-sec]" @submit.prevent="save">
                <Transition mode="out-in"
                    enter-active-class="transition duration-300 ease-out"
                    leave-active-class="transition duration-200 ease-in"
                    enter-from-class="translate-x-4 opacity-0" leave-to-class="-translate-x-4 opacity-0">
                    <AccountingPricingRelationsStep v-if="formStep === 'relations'" key="relations" />
                    <AccountingPricingValuesStep v-else key="values" />
                </Transition>
            </form>
        </div>

        <AccountingPricingAdditionalLineModal />
    </div>
</template>
