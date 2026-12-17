// Loading the pricing being edited, building the save payloads, validation and saving.
import {
    RELATION_FIELDS,
    bankOptionLabel,
    costCenterIdOf,
    emptyRelationPayload,
    hydrateRelationSelection,
    idsOf,
    mapLineItemTypeOption,
    mapRelatedOptions,
    mapStretchOption,
    mergeIds,
    normalizeConceptTokenRules,
    normalizeDeclareAs,
    normalizeSign,
    optionalDeclareAs,
    optionalSign,
    optionalText,
    toSelectOption,
} from './accountingPricingUtils';

export function useAccountingPricingPersistence(ctx) {
    const {
        accountingConcepts,
        additionalLines,
        applyIbanPaymentScope,
        applyInvoiceScope,
        applyPaymentScope,
        assignmentRows,
        attemptedSave,
        bankPaymentOriginPayload,
        banks,
        companies,
        conceptTokenRules,
        contractTypes,
        costCenterOnCounterpart,
        coversUndeclared,
        declareAs,
        declareSign,
        declaredAs,
        declaredAsOnCounterpart,
        declaredAsReturn,
        emit,
        ensureAssignments,
        existingSelection,
        exploitationIdForSave,
        exploitations,
        formStep,
        getAccountingConcepts,
        getAccountingTypes,
        getIntervalsAndVariables,
        getLineItemTypesForRates,
        getPaymentTypes,
        getPriceRatesForProducts,
        getProducts,
        goToValuesStep,
        groupValues,
        hasAssignmentRows,
        hasSavableAssignments,
        hydrateSelectedCostCenter,
        ibanPaymentScopePayload,
        invoiceScopePayload,
        isEditing,
        isRestCatchAll,
        is_active,
        is_default,
        lineItemTypes,
        loadAdditionalLines,
        loadBanks,
        loadCompanies,
        loadContractTypes,
        loadCostCenters,
        loadCounterpartPricingOptions,
        loadExistingAssignments,
        loadExploitations,
        loadOrigins,
        loadedHasProductChildren,
        loading,
        loadingData,
        name,
        origins,
        paymentScopePayload,
        priceIntervals,
        priceRates,
        priceVariables,
        props,
        returnDeclareAs,
        returnDeclareAsInvoice,
        returnDeclareAsLineitem,
        returnDeclareAsPayment,
        returnSign,
        returnSignInvoice,
        returnSignLineitem,
        returnSignPayment,
        saving,
        selectAddSubtotal,
        selectAddTaxes,
        selectedAccountingConcept,
        selectedBanks,
        selectedCategory,
        selectedCompany,
        selectedContractTypes,
        selectedCostCenter,
        selectedCounterpartPricing,
        selectedExploitation,
        selectedInvoiceCategory,
        selectedLineItemTypes,
        selectedOrigins,
        selectedPaymentCategory,
        selectedPaymentTypes,
        selectedPriceIntervals,
        selectedPriceRates,
        selectedPriceVariables,
        selectedProducts,
        separateByOrigin,
        separateBySign,
        separateByType,
        serializeConceptTokenRules,
        showExploitation,
        showsCostCenter,
        showsCoversUndeclared,
        showsInvoiceContractTypes,
        showsInvoiceOrigins,
        t,
        toast,
        token,
        tokenReturn,
        tokenReturnInvoice,
        tokenReturnLineitem,
        tokenReturnPayment,
        useRegisterDate,
    } = ctx;
    const { $AccountingPricingApiService } = useNuxtApp();

    const getAccountingPricingData = async () => {
        if (!props.id) return;
        loadingData.value = true;
        loadedHasProductChildren.value = false;
        try {
            const response = await $AccountingPricingApiService.getDetail(props.id);
            token.value = response.token || '';
            tokenReturn.value = response.token_return || '';
            tokenReturnInvoice.value = response.token_return_invoice || '';
            tokenReturnPayment.value = response.token_return_payment || '';
            tokenReturnLineitem.value = response.token_return_lineitem || '';
            name.value = response.name || '';
            declaredAs.value = response.declared_as || '';
            declaredAsReturn.value = response.declared_as_return || '';
            declaredAsOnCounterpart.value = response.declared_as_on_counterpart === true;
            useRegisterDate.value = response.use_register_date === true;
            conceptTokenRules.value = normalizeConceptTokenRules(response.concept_token_rules);
            declareAs.value = normalizeDeclareAs(response.declare_as);
            declareSign.value = normalizeSign(response.declare_sign);
            returnDeclareAs.value = normalizeDeclareAs(response.return_declare_as);
            returnSign.value = normalizeSign(response.return_sign, 'negative');
            returnDeclareAsInvoice.value = optionalDeclareAs(response.return_declare_as_invoice);
            returnSignInvoice.value = optionalSign(response.return_sign_invoice);
            returnDeclareAsPayment.value = optionalDeclareAs(response.return_declare_as_payment);
            returnSignPayment.value = optionalSign(response.return_sign_payment);
            returnDeclareAsLineitem.value = optionalDeclareAs(response.return_declare_as_lineitem);
            returnSignLineitem.value = optionalSign(response.return_sign_lineitem);
            is_default.value = !!response.is_default;
            coversUndeclared.value = !!response.covers_undeclared;
            is_active.value = response.is_active !== false;
            groupValues.value = response.grouped_lines !== false;

            if (response.exploitation?.id) {
                selectedExploitation.value =
                    exploitations.value.find(
                        (e) => String(e.code) === String(response.exploitation.id),
                    ) ||
                    toSelectOption(
                        response.exploitation,
                        (i) => `${i.token}${i.name ? ` · ${i.name}` : ''}`,
                    );
            }

            if (response.company?.id) {
                selectedCompany.value =
                    companies.value.find(
                        (c) => String(c.code) === String(response.company.id),
                    ) ||
                    toSelectOption(
                        response.company,
                        (i) => {
                            if (i.alias && i.name && i.alias !== i.name) {
                                return `${i.alias} · ${i.name}`;
                            }
                            return i.alias || i.name || String(i.id);
                        },
                    );
            }

            selectedCategory.value = response.accounting_concept?.category || null;
            if (response.accounting_concept) {
                selectAddTaxes.value = !!response.accounting_concept.type?.add_taxes;
                selectAddSubtotal.value = !!response.accounting_concept.type?.add_subtotals;
                await getAccountingConcepts();

                const concept =
                    accountingConcepts.value.find(
                        (c) => c.id === response.accounting_concept.id,
                    ) || response.accounting_concept;
                selectedAccountingConcept.value = {
                    ...concept,
                    code: concept.id,
                    label: `${concept.token || '—'} · ${concept.name}`,
                };
            }

            if (selectedCategory.value === 'invoice') {
                applyInvoiceScope(response);
                hydrateSelectedCostCenter(response);
                if (showsInvoiceOrigins.value) {
                    const savedOrigins = response.origins || [];
                    const hydratedOrigins = hydrateRelationSelection(
                        origins.value,
                        savedOrigins,
                        (item) => toSelectOption(item),
                    );
                    origins.value = hydratedOrigins.options;
                    selectedOrigins.value = hydratedOrigins.selected;

                    const savedContractTypes = response.contract_types || [];
                    const hydratedContractTypes = hydrateRelationSelection(
                        contractTypes.value,
                        savedContractTypes,
                        (item) => toSelectOption(item),
                    );
                    contractTypes.value = hydratedContractTypes.options;
                    selectedContractTypes.value = hydratedContractTypes.selected;
                }
            }

            if (selectedCategory.value === 'payment') {
                selectedPaymentTypes.value = mapRelatedOptions(response.payment_types);
                const savedBanks = (response.banks || []).map((item) =>
                    item && typeof item === 'object' ? item : { id: item },
                );
                const hydratedBanks = hydrateRelationSelection(
                    banks.value,
                    savedBanks,
                    (item) => toSelectOption(item, bankOptionLabel),
                );
                banks.value = hydratedBanks.options;
                selectedBanks.value = hydratedBanks.selected;
                selectedPaymentCategory.value = response.invoice_category || "normal";
                applyIbanPaymentScope(response);
                applyPaymentScope(response);
                hydrateSelectedCostCenter(response);
            }

            if (selectedCategory.value === 'lineitem') {
                hydrateSelectedCostCenter(response);

                selectedProducts.value = mapRelatedOptions(response.products);
                if (selectedProducts.value.length) {
                    await getPriceRatesForProducts();
                    const rateIds = new Set((response.price_rates || []).map((r) => r.id));
                    selectedPriceRates.value = priceRates.value.filter((r) =>
                        rateIds.has(r.code),
                    );

                    const savedLineItems = response.line_item_types || [];
                    const savedIntervals = response.price_intervals || [];
                    const savedVariables = response.price_variables || [];

                    if (selectedPriceRates.value.length || savedLineItems.length) {
                        const ratesForLineItems = selectedPriceRates.value.length
                            ? selectedPriceRates.value
                            : priceRates.value;
                        if (ratesForLineItems.length) {
                            await getLineItemTypesForRates(ratesForLineItems);
                        }
                        const hydratedLineItems = hydrateRelationSelection(
                            lineItemTypes.value,
                            savedLineItems,
                            mapLineItemTypeOption,
                        );
                        lineItemTypes.value = hydratedLineItems.options;
                        selectedLineItemTypes.value = hydratedLineItems.selected;
                    }

                    if (selectedLineItemTypes.value.length) {
                        await getIntervalsAndVariables();
                    }

                    const hydratedIntervals = hydrateRelationSelection(
                        priceIntervals.value,
                        savedIntervals,
                        mapStretchOption,
                    );
                    priceIntervals.value = hydratedIntervals.options;
                    selectedPriceIntervals.value = hydratedIntervals.selected;

                    const hydratedVariables = hydrateRelationSelection(
                        priceVariables.value,
                        savedVariables,
                        mapStretchOption,
                    );
                    priceVariables.value = hydratedVariables.options;
                    selectedPriceVariables.value = hydratedVariables.selected;
                }
                loadedHasProductChildren.value =
                    selectedProducts.value.length > 0 &&
                    (selectedPriceRates.value.length > 0 ||
                        selectedLineItemTypes.value.length > 0 ||
                        selectedPriceIntervals.value.length > 0 ||
                        selectedPriceVariables.value.length > 0);
            }

            ensureAssignments();
            // Edit mode opens on values step (token/name); relations stay available via back.
            formStep.value = 'values';
            await loadExistingAssignments();
            additionalLines.value = (response.aditional_lines || []).filter(
                (line) => line.is_active !== false,
            );
            await loadAdditionalLines();
        } catch (error) {
            console.error(error);
            toast.error(t('common.error'));
        } finally {
            loadingData.value = false;
        }
    };

    const getData = async () => {
        loading.value = true;
        try {
            await loadExploitations();
            await loadCompanies();
            await getAccountingTypes();
            await getPaymentTypes();
            await loadBanks();
            await loadCostCenters();
            await loadCounterpartPricingOptions();
            await getProducts();
            await loadOrigins();
            await loadContractTypes();
            await getAccountingPricingData();
        } catch (error) {
            console.error(error);
        } finally {
            loading.value = false;
        }
    };

    const buildBasePayload = () => ({
        id: props.id || null,
        token: (token.value || '').trim(),
        token_return: optionalText(tokenReturn.value),
        token_return_invoice: optionalText(tokenReturnInvoice.value),
        token_return_payment: optionalText(tokenReturnPayment.value),
        token_return_lineitem: optionalText(tokenReturnLineitem.value),
        name: (name.value || '').trim(),
        declared_as: optionalText(declaredAs.value),
        declared_as_return: optionalText(declaredAsReturn.value),
        declared_as_on_counterpart: declaredAsOnCounterpart.value === true,
        use_register_date: useRegisterDate.value === true,
        concept_token_rules: serializeConceptTokenRules(),
        declare_as: normalizeDeclareAs(declareAs.value),
        declare_sign: normalizeSign(declareSign.value),
        return_declare_as: normalizeDeclareAs(returnDeclareAs.value),
        return_sign: normalizeSign(returnSign.value, 'negative'),
        return_declare_as_invoice: returnDeclareAsInvoice.value,
        return_sign_invoice: returnSignInvoice.value,
        return_declare_as_payment: returnDeclareAsPayment.value,
        return_sign_payment: returnSignPayment.value,
        return_declare_as_lineitem: returnDeclareAsLineitem.value,
        return_sign_lineitem: returnSignLineitem.value,
        is_default: is_default.value,
        covers_undeclared: showsCoversUndeclared.value ? coversUndeclared.value : false,
        is_active: is_active.value,
        group_values: groupValues.value,
        separate_by_type: selectedCategory.value === 'payment' && groupValues.value ? !!separateByType.value : false,
        separate_by_sign: selectedCategory.value === 'payment' && groupValues.value ? !!separateBySign.value : false,
        separate_by_origin: selectedCategory.value === 'invoice' && groupValues.value ? !!separateByOrigin.value : false,
        ...bankPaymentOriginPayload(),
        exploitation: exploitationIdForSave(),
        company: selectedCompany.value?.code ?? null,
        banks: selectedCategory.value === 'payment' ? idsOf(selectedBanks.value) : [],
        accounting_concept: selectedAccountingConcept.value?.code ?? null,
        category: selectedCategory.value,
        cost_center: showsCostCenter.value
            ? costCenterIdOf(selectedCostCenter.value)
            : null,
        cost_center_on_counterpart:
            selectedCategory.value === 'payment' && showsCostCenter.value
                ? costCenterOnCounterpart.value === true
                : false,
        ...invoiceScopePayload(),
        ...paymentScopePayload(),
        counterpart_accounting_pricing_id:
            selectedCategory.value === 'payment'
                ? (selectedCounterpartPricing.value?.id
                    ?? selectedCounterpartPricing.value?.code
                    ?? null)
                : null,
    });

    /** Full selection payload (edit / invoice / no per-value rows). */
    const buildRelationPayload = () => {
        const payload = emptyRelationPayload();

        if (selectedCategory.value === 'invoice') {
            if (showsInvoiceOrigins.value) {
                payload.origins = idsOf(selectedOrigins.value);
            }
            if (showsInvoiceContractTypes.value) {
                payload.contract_types = idsOf(selectedContractTypes.value);
            }
            return payload;
        }

        if (selectedCategory.value === 'payment') {
            payload.payment_types = idsOf(selectedPaymentTypes.value);
            payload.banks = idsOf(selectedBanks.value);
            return payload;
        }

        payload.products = idsOf(selectedProducts.value);
        payload.price_rates = idsOf(selectedPriceRates.value);
        payload.line_item_types = idsOf(selectedLineItemTypes.value);
        payload.price_intervals = idsOf(selectedPriceIntervals.value);
        payload.price_variables = idsOf(selectedPriceVariables.value);
        return payload;
    };

    /**
     * One entry scoped to a single cascade value.
     * Deeper levels keep products (and payment types) but leave sibling/parent
     * relation arrays empty so each level is saved as its own accounting pricing.
     */
    const buildScopedRelationPayload = (kind, item) => {
        const payload = emptyRelationPayload();
        const id = item.code ?? item.id;

        if (kind === 'payment_type') {
            payload.payment_types = [id];
            payload.banks = idsOf(selectedBanks.value);
            return payload;
        }

        if (kind === 'origin') {
            payload.origins = [id];
            payload.contract_types = idsOf(selectedContractTypes.value);
            return payload;
        }

        if (kind === 'contract_type') {
            payload.contract_types = [id];
            payload.origins = idsOf(selectedOrigins.value);
            return payload;
        }

        if (kind === 'product') {
            payload.products = [id];
            return payload;
        }

        const productIds = item.product_id
            ? [item.product_id]
            : idsOf(selectedProducts.value);

        if (kind === 'price_rate') {
            payload.products = productIds;
            payload.price_rates = [id];
            return payload;
        }

        if (kind === 'line_item_type') {
            const rateId = item.price_rate_id;
            const parentRate = rateId
                ? selectedPriceRates.value.find(
                    (rate) => String(rate.code ?? rate.id) === String(rateId),
                )
                : null;
            payload.products = parentRate?.product_id
                ? [parentRate.product_id]
                : productIds;
            payload.line_item_types = [id];
            return payload;
        }

        if (kind === 'price_interval' || kind === 'price_variable') {
            const litId = item.line_item_type_id;
            const parentLit = litId
                ? selectedLineItemTypes.value.find(
                    (lit) => String(lit.code ?? lit.id) === String(litId),
                )
                : null;
            const rateId = parentLit?.price_rate_id || null;
            const parentRate = rateId
                ? selectedPriceRates.value.find(
                    (rate) => String(rate.code ?? rate.id) === String(rateId),
                )
                : null;

            payload.products = parentRate?.product_id
                ? [parentRate.product_id]
                : productIds;

            if (kind === 'price_interval') payload.price_intervals = [id];
            else payload.price_variables = [id];
            return payload;
        }

        return payload;
    };

    const resolveRowToken = (row) =>
        row.useDefault ? token.value.trim() : (row.customToken || '').trim();

    const resolveRowTokenReturn = (row) =>
        optionalText(row.useDefault ? tokenReturn.value : row.customTokenReturn);

    const resolveRowName = (row) =>
        row.useDefault ? name.value.trim() : (row.customName || '').trim();

    const resolveRowDeclaredAs = (row) =>
        optionalText(row.useDefault ? declaredAs.value : row.customDeclaredAs);

    const resolveRowCostCenter = (row) => {
        if (!showsCostCenter.value) return null;
        return row.useDefault
            ? selectedCostCenter.value
            : (row.customCostCenter || null);
    };

    const resolveRowGroupValues = (row) =>
        row.useDefault ? groupValues.value : !!row.customGroupValues;

    /**
     * Build save entries from assignment rows.
     * Rows with group_values true sharing kind + token + name + cost center merge
     * into one payload entry; rows with group_values false are each saved alone.
     */
    const buildSaveEntries = () => {
        if (!hasAssignmentRows.value) {
            if (!isEditing.value && existingSelection.value) {
                return [];
            }
            return [
                {
                    token: token.value.trim(),
                    token_return: optionalText(tokenReturn.value),
                    name: name.value.trim(),
                    declared_as: optionalText(declaredAs.value),
                    is_default: is_default.value,
                    covers_undeclared: isRestCatchAll.value,
                    group_values: groupValues.value,
                    cost_center: showsCostCenter.value
                        ? costCenterIdOf(selectedCostCenter.value)
                        : null,
                    ...buildRelationPayload(),
                },
            ];
        }

        const editableRows = assignmentRows.value.filter((row) => !row.alreadyExists);
        const entries = [];
        const groups = new Map();

        editableRows.forEach((row) => {
            const resolvedToken = resolveRowToken(row);
            const resolvedTokenReturn = resolveRowTokenReturn(row);
            const resolvedName = resolveRowName(row);
            const resolvedDeclaredAs = resolveRowDeclaredAs(row);
            const resolvedCostCenterId = costCenterIdOf(resolveRowCostCenter(row));
            const resolvedGroupValues = resolveRowGroupValues(row);
            const scoped = buildScopedRelationPayload(row.kind, row.item);

            if (!resolvedGroupValues) {
                entries.push({
                    token: resolvedToken,
                    token_return: resolvedTokenReturn,
                    name: resolvedName,
                    declared_as: resolvedDeclaredAs,
                    is_default: row.useDefault ? is_default.value : false,
                    covers_undeclared: false,
                    group_values: false,
                    cost_center: resolvedCostCenterId,
                    ...scoped,
                });
                return;
            }

            const groupKey = `${row.kind}||${resolvedToken}||${resolvedTokenReturn || ''}||${resolvedName}||${resolvedDeclaredAs || ''}||${resolvedCostCenterId ?? ''}`;

            if (!groups.has(groupKey)) {
                groups.set(groupKey, {
                    token: resolvedToken,
                    token_return: resolvedTokenReturn,
                    name: resolvedName,
                    declared_as: resolvedDeclaredAs,
                    is_default: row.useDefault ? is_default.value : false,
                    covers_undeclared: false,
                    group_values: true,
                    cost_center: resolvedCostCenterId,
                    ...emptyRelationPayload(),
                });
            }

            const entry = groups.get(groupKey);
            RELATION_FIELDS.forEach((field) => {
                entry[field] = mergeIds(entry[field], scoped[field]);
            });
        });

        entries.push(...groups.values());
        if (entries.length) return entries;

        if (isEditing.value) {
            return [
                {
                    token: token.value.trim(),
                    token_return: optionalText(tokenReturn.value),
                    name: name.value.trim(),
                    declared_as: optionalText(declaredAs.value),
                    is_default: is_default.value,
                    covers_undeclared: isRestCatchAll.value,
                    group_values: groupValues.value,
                    cost_center: showsCostCenter.value
                        ? costCenterIdOf(selectedCostCenter.value)
                        : null,
                    ...buildRelationPayload(),
                },
            ];
        }

        return [];
    };

    const isValid = () => {
        if (showExploitation.value && !selectedExploitation.value) return false;
        if (!selectedCompany.value) return false;
        if (!selectedCategory.value) return false;
        if (!selectedAccountingConcept.value) return false;

        if (selectedCategory.value === 'payment') {
            if (!selectedPaymentCategory.value) return false;
            if (!isRestCatchAll.value && !selectedPaymentTypes.value.length) return false;
        }

        if (selectedCategory.value === 'lineitem') {
            if (!isRestCatchAll.value && !selectedProducts.value.length) return false;
        }

        if (selectedCategory.value === 'invoice') {
            if (!selectedInvoiceCategory.value) return false;
        }

        if (!hasSavableAssignments.value) return true;

        if (!token.value?.trim()) return false;
        if (!name.value?.trim()) return false;

        if (hasAssignmentRows.value) {
            for (const row of assignmentRows.value) {
                if (row.alreadyExists || row.useDefault) continue;
                if (!(row.customToken || '').trim()) return false;
                if (!(row.customName || '').trim()) return false;
            }
        }

        return true;
    };

    const save = async () => {
        if (formStep.value !== 'values') {
            await goToValuesStep();
            return;
        }

        attemptedSave.value = true;
        if (!isValid()) {
            toast.error(t('common.required_fields'));
            return;
        }

        if (!hasSavableAssignments.value) {
            toast.error(t('pricing_block.accounting_pricing_nothing_to_save'));
            return;
        }

        saving.value = true;
        try {
            const entries = buildSaveEntries();
            if (!entries.length) {
                toast.error(t('pricing_block.accounting_pricing_nothing_to_save'));
                return;
            }

            const base = buildBasePayload();
            const defaultToken = token.value.trim();
            const defaultTokenReturn = optionalText(tokenReturn.value);
            const defaultName = name.value.trim();
            const defaultDeclaredAs = optionalText(declaredAs.value);
            let updateIndex = isEditing.value
                ? entries.findIndex(
                    (entry) =>
                        entry.token === defaultToken &&
                        (entry.token_return || null) === defaultTokenReturn &&
                        entry.name === defaultName &&
                        (entry.declared_as || null) === defaultDeclaredAs,
                )
                : -1;
            if (isEditing.value && updateIndex < 0) updateIndex = 0;

            const payloads = entries.map((entry, index) => {
                const payload = {
                    ...base,
                    token: entry.token,
                    token_return: entry.token_return ?? base.token_return,
                    name: entry.name || base.name,
                    declared_as: entry.declared_as ?? base.declared_as,
                    is_default: entry.is_default,
                    covers_undeclared: entry.covers_undeclared ?? false,
                    grouped_lines: entry.grouped_lines,
                    separate_by_type: selectedCategory.value === 'payment' && groupValues.value ? !!separateByType.value : false,
                    separate_by_sign: selectedCategory.value === 'payment' && groupValues.value ? !!separateBySign.value : false,
                    separate_by_origin: selectedCategory.value === 'invoice' && !!entry.group_values ? !!separateByOrigin.value : false,
                    ...bankPaymentOriginPayload(entry.payment_types, entry.group_values),
                    cost_center: showsCostCenter.value
                        ? (entry.cost_center ?? null)
                        : null,
                    payment_types: entry.payment_types,
                    products: entry.products,
                    price_rates: entry.price_rates,
                    line_item_types: entry.line_item_types,
                    price_intervals: entry.price_intervals,
                    price_variables: entry.price_variables,
                    origins: entry.origins || [],
                    contract_types: entry.contract_types || [],
                    banks: selectedCategory.value === 'payment'
                        ? idsOf(selectedBanks.value)
                        : (entry.banks || []),
                    ...ibanPaymentScopePayload(entry.payment_types),
                    ...invoiceScopePayload(),
                    ...paymentScopePayload(),
                };

                if (isEditing.value && index === updateIndex) {
                    payload.id = props.id;
                } else {
                    delete payload.id;
                }

                return payload;
            });
            // console.log("payloads");
            // console.log(payloads);
            // return;

            await $AccountingPricingApiService.bulkSave({ items: payloads });

            emit('changed');
            emit('close');
        } catch (error) {
            console.error(error);
            toast.error(t('common.error'));
        } finally {
            saving.value = false;
        }
    };

    return {
        getAccountingPricingData,
        getData,
        buildBasePayload,
        buildRelationPayload,
        buildScopedRelationPayload,
        resolveRowToken,
        resolveRowTokenReturn,
        resolveRowName,
        resolveRowDeclaredAs,
        resolveRowCostCenter,
        resolveRowGroupValues,
        buildSaveEntries,
        isValid,
        save,
    };
}
