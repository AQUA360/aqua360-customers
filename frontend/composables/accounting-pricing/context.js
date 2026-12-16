import { inject, provide } from 'vue';
import { useAccountingPricingState } from './useAccountingPricingState';
import { useDeclareSettings } from './useDeclareSettings';
import { useAccountingPricingCatalogs } from './useAccountingPricingCatalogs';
import { useScopeSettings } from './useScopeSettings';
import { useValueAssignments } from './useValueAssignments';
import { useRelationSelection } from './useRelationSelection';
import { useWizardSteps } from './useWizardSteps';
import { useAdditionalLines } from './useAdditionalLines';
import { useAccountingPricingPersistence } from './useAccountingPricingPersistence';

/**
 * The accounting pricing form is split in many composables and components that all work on the same state.
 * The root component (`EditAccountingPricing`) builds that state once with `createAccountingPricingContext`
 * and shares it through provide/inject, so every child gets the same refs, computeds and actions.
 *
 * @typedef {ReturnType<typeof useAccountingPricingState>
 *   & ReturnType<typeof useDeclareSettings>
 *   & ReturnType<typeof useAccountingPricingCatalogs>
 *   & ReturnType<typeof useScopeSettings>
 *   & ReturnType<typeof useValueAssignments>
 *   & ReturnType<typeof useRelationSelection>
 *   & ReturnType<typeof useWizardSteps>
 *   & ReturnType<typeof useAdditionalLines>
 *   & ReturnType<typeof useAccountingPricingPersistence>} AccountingPricingContext
 */

const ACCOUNTING_PRICING_KEY = Symbol('accountingPricingForm');

/**
 * Composables in dependency order: each one may only read what the ones before it returned.
 * (`clearExistingLookup` and `buildRelationPayload` are the only keys read late, inside functions,
 * because the composable that returns them comes after the reader.)
 */
const COMPOSABLES = [
    useDeclareSettings,
    useAccountingPricingCatalogs,
    useScopeSettings,
    useValueAssignments,
    useRelationSelection,
    useWizardSteps,
    useAdditionalLines,
    useAccountingPricingPersistence,
];

const LATE_BOUND_KEYS = new Set(['clearExistingLookup', 'buildRelationPayload']);

/**
 * In dev, reading a key that no earlier composable provided throws instead of silently giving `undefined`
 * (a wrong order, or a typo in a destructure), and two composables returning the same key is an error.
 */
const guard = (ctx) => {
    if (!import.meta.dev) return ctx;
    return new Proxy(ctx, {
        get(target, key, receiver) {
            if (typeof key === 'string' && !(key in target) && !LATE_BOUND_KEYS.has(key)) {
                throw new Error(`[accounting-pricing] "${key}" is not in the form context yet (composable order or typo?)`);
            }
            return Reflect.get(target, key, receiver);
        },
    });
};

/**
 * @param {object} props component props of the root form
 * @param {Function} emit component emit of the root form
 * @returns {AccountingPricingContext}
 */
export const createAccountingPricingContext = (props, emit) => {
    const ctx = {};
    const add = (provided) => {
        for (const key of Object.keys(provided)) {
            if (import.meta.dev && key in ctx) {
                throw new Error(`[accounting-pricing] duplicated context key "${key}"`);
            }
        }
        Object.assign(ctx, provided);
    };
    add(useAccountingPricingState(props, emit));
    const guarded = guard(ctx);
    COMPOSABLES.forEach((composable) => add(composable(guarded)));
    return guarded;
};

export const provideAccountingPricingContext = (ctx) => provide(ACCOUNTING_PRICING_KEY, ctx);

/** @returns {AccountingPricingContext} */
export const useAccountingPricingContext = () => {
    const ctx = inject(ACCOUNTING_PRICING_KEY, null);
    if (!ctx) {
        throw new Error('useAccountingPricingContext() must be used inside <EditAccountingPricing>');
    }
    return ctx;
};
