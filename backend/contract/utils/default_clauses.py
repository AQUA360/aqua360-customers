from contract.models import ContractClause


def apply_default_clauses(contract_request):
    """Add to a new contract request the clauses marked as default for its type.

    Only active templates are added, and a template already present on the request is skipped.
    """
    request_type = contract_request.type
    if not request_type:
        return []
    existing = set(ContractClause.objects.filter(contract_request=contract_request).values_list('template_id', flat=True))
    created = []
    for template in request_type.default_clause_templates.filter(is_active=True).order_by('token'):
        if template.id in existing:
            continue
        created.append(ContractClause.objects.create(
            token='{}/{}'.format(contract_request.id, template.token),
            title=template.title,
            clause=template.clause,
            contract_request=contract_request,
            template=template,
        ))
    return created
