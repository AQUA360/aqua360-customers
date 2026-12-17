// Declare-as / sign options, return-token summaries and the concept token rules editor.
import { computed } from 'vue';
import {
    CONCEPT_RULE_FIELD_OPTIONS,
    CONCEPT_RULE_ID_FIELDS,
    CONCEPT_RULE_OP_OPTIONS,
    emptyConceptTokenRule,
    normalizeConceptTokenRules,
} from './accountingPricingUtils';

export function useDeclareSettings(ctx) {
    const {
        conceptTokenRules,
        declareAs,
        declareSign,
        returnDeclareAs,
        returnDeclareAsInvoice,
        returnDeclareAsLineitem,
        returnDeclareAsPayment,
        returnSign,
        returnSignInvoice,
        returnSignLineitem,
        returnSignPayment,
        t,
        tokenReturn,
        tokenReturnInvoice,
        tokenReturnLineitem,
        tokenReturnPayment,
    } = ctx;

    const declareAsOptions = computed(() => [
        { token: 'debt', name: t('pricing_block.accounting_declare_debt') },
        { token: 'have', name: t('pricing_block.accounting_declare_have') },
    ]);
    /** Additional lines may skip emission with "none". */
    const additionalDeclareAsOptions = computed(() => [
        ...declareAsOptions.value,
        { token: 'none', name: t('pricing_block.accounting_declare_none') },
    ]);
    const signOptions = computed(() => [
        { token: 'positive', name: t('pricing_block.accounting_sign_normal') },
        { token: 'negative', name: t('pricing_block.accounting_sign_negative') },
    ]);
    const optionalDeclareAsOptions = computed(() => [
        { token: null, name: t('pricing_block.accounting_pricing_use_default') },
        ...declareAsOptions.value,
    ]);
    const optionalSignOptions = computed(() => [
        { token: null, name: t('pricing_block.accounting_pricing_use_default') },
        ...signOptions.value,
    ]);

    const declareAsLabel = (value) => {
        if (value === 'none') return t('pricing_block.accounting_declare_none');
        return value === 'have'
            ? t('pricing_block.accounting_declare_have')
            : t('pricing_block.accounting_declare_debt');
    };
    const signLabel = (value) =>
        value === 'negative'
            ? t('pricing_block.accounting_sign_negative')
            : t('pricing_block.accounting_sign_normal');
    const additionalDeclareSummary = (declareAs, sign) => {
        if (declareAs === 'none') return declareAsLabel('none');
        return `${declareAsLabel(declareAs)} · ${signLabel(sign)}`;
    };

    const declareSettingsSummaryChips = computed(() => [
        {
            key: 'value',
            label: t('pricing_block.accounting_pricing_value_declare_as'),
            value: `${declareAsLabel(declareAs.value)} · ${signLabel(declareSign.value)}`,
        },
        {
            key: 'return',
            label: t('pricing_block.accounting_pricing_return_declare_as'),
            value: `${declareAsLabel(returnDeclareAs.value)} · ${signLabel(returnSign.value)}`,
        },
    ]);

    const returnCategoryOverrideCount = computed(() =>
        [
            returnDeclareAsInvoice.value,
            returnSignInvoice.value,
            returnDeclareAsPayment.value,
            returnSignPayment.value,
            returnDeclareAsLineitem.value,
            returnSignLineitem.value,
        ].filter((value) => value != null).length,
    );

    const conceptRuleFieldOptions = computed(() =>
        CONCEPT_RULE_FIELD_OPTIONS.map((option) => ({
            token: option.token,
            name: t(option.nameKey),
        })),
    );
    const conceptRuleOpOptionsFor = (field) => {
        const ops = CONCEPT_RULE_ID_FIELDS.has(field)
            ? CONCEPT_RULE_OP_OPTIONS.filter((op) => op.token === 'eq' || op.token === 'ne')
            : CONCEPT_RULE_OP_OPTIONS;
        return ops.map((option) => ({
            token: option.token,
            name: t(option.nameKey),
        }));
    };
    const conceptRuleFieldLabel = (field) =>
        conceptRuleFieldOptions.value.find((option) => option.token === field)?.name || field;
    const conceptRuleOpLabel = (op) => {
        const found = CONCEPT_RULE_OP_OPTIONS.find((option) => option.token === op);
        return found ? t(found.nameKey) : op;
    };

    const conceptTokenRulesSummaryChips = computed(() => {
        const rules = conceptTokenRules.value || [];
        if (!rules.length) return [];
        const chips = [
            {
                key: 'count',
                label: t('pricing_block.accounting_pricing_concept_token_rules_count', {
                    count: rules.length,
                }),
                value: '',
            },
        ];
        const first = rules[0];
        if (first?.concept_token?.trim()) {
            chips.push({
                key: 'first',
                label: conceptRuleFieldLabel(first.field),
                value: `${conceptRuleOpLabel(first.op)} → ${first.concept_token.trim()}`,
            });
        }
        return chips;
    });

    const addConceptTokenRule = () => {
        conceptTokenRules.value = [
            ...conceptTokenRules.value,
            emptyConceptTokenRule(conceptTokenRules.value.length),
        ];
    };
    const removeConceptTokenRule = (index) => {
        conceptTokenRules.value = conceptTokenRules.value
            .filter((_, i) => i !== index)
            .map((rule, i) => ({ ...rule, position: i }));
    };
    const moveConceptTokenRule = (index, delta) => {
        const next = [...conceptTokenRules.value];
        const target = index + delta;
        if (target < 0 || target >= next.length) return;
        const [row] = next.splice(index, 1);
        next.splice(target, 0, row);
        conceptTokenRules.value = next.map((rule, i) => ({ ...rule, position: i }));
    };
    const onConceptRuleFieldChange = (rule) => {
        if (CONCEPT_RULE_ID_FIELDS.has(rule.field) && !['eq', 'ne'].includes(rule.op)) {
            rule.op = 'eq';
        }
    };
    const serializeConceptTokenRules = () =>
        normalizeConceptTokenRules(conceptTokenRules.value)
            .filter((rule) => (rule.concept_token || '').trim() && (rule.field || '').trim())
            .map((rule, index) => ({
                field: rule.field,
                op: rule.op || 'eq',
                value: rule.value,
                concept_token: (rule.concept_token || '').trim(),
                apply_to_return: !!rule.apply_to_return,
                position: index,
            }));

    const tokenReturnSummaryChips = computed(() => {
        const chips = [];
        if (tokenReturn.value?.trim()) {
            chips.push({
                key: 'default',
                label: t('pricing_block.accounting_pricing_token_return_default'),
                value: tokenReturn.value.trim(),
            });
        }
        if (tokenReturnInvoice.value?.trim()) {
            chips.push({ key: 'invoice', label: t('invoice'), value: tokenReturnInvoice.value.trim() });
        }
        if (tokenReturnPayment.value?.trim()) {
            chips.push({ key: 'payment', label: t('payments'), value: tokenReturnPayment.value.trim() });
        }
        if (tokenReturnLineitem.value?.trim()) {
            chips.push({
                key: 'lineitem',
                label: t('pricing_block.line_items'),
                value: tokenReturnLineitem.value.trim(),
            });
        }
        return chips;
    });

    return {
        declareAsOptions,
        additionalDeclareAsOptions,
        signOptions,
        optionalDeclareAsOptions,
        optionalSignOptions,
        declareAsLabel,
        signLabel,
        additionalDeclareSummary,
        declareSettingsSummaryChips,
        returnCategoryOverrideCount,
        conceptRuleFieldOptions,
        conceptRuleOpOptionsFor,
        conceptRuleFieldLabel,
        conceptRuleOpLabel,
        conceptTokenRulesSummaryChips,
        addConceptTokenRule,
        removeConceptTokenRule,
        moveConceptTokenRule,
        onConceptRuleFieldChange,
        serializeConceptTokenRules,
        tokenReturnSummaryChips,
    };
}
