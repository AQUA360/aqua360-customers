"""Resolució del titular, l'explotació i l'empresa d'un compromís de pagament.

Un compromís pot tenir contracte o no (compromís per persona o per factures soltes), així que
aquestes dades no es poden llegir sempre a través del contracte.
"""
import re


def get_deposit_holder(deposit):
    """Titular del compromís: el del contracte o, sense contracte, la persona."""
    if deposit.contract_id and deposit.contract.holder_id:
        return deposit.contract.holder
    return deposit.person


def _contract_exploitation(contract):
    supply_point = contract.supply_point_default if contract else None
    connection = supply_point.connection if supply_point else None
    return connection.exploitation if connection and connection.exploitation_id else None


def _contract_city_ids(contract):
    """Ciutats de l'adreça del punt de subministrament i de la seva connexió."""
    supply_point = contract.supply_point_default if contract else None
    if not supply_point:
        return []
    city_ids = []
    if supply_point.address_id and supply_point.address.city_id:
        city_ids.append(supply_point.address.city_id)
    connection = supply_point.connection
    if connection and connection.address_city_id:
        city_ids.append(connection.address_city_id)
    return city_ids


def iter_deposit_exploitations(deposit):
    """
    Explotacions candidates d'un compromís, de la més fiable a la menys:
    1. el contracte del compromís;
    2. els contractes de les factures del compromís;
    3. l'explotació (o la connexió) de les mateixes factures;
    4. l'adreça (ciutat) dels contractes de les factures, via les ciutats de l'explotació;
    5. els contractes de la persona titular.
    Pot repetir explotacions; qui consumeix s'atura a la primera que serveixi.
    """
    from service.models import Exploitation

    contract = deposit.contract if deposit.contract_id else None
    exploitation = _contract_exploitation(contract)
    if exploitation:
        yield exploitation

    invoices = []
    if deposit.pk:
        invoices = list(
            deposit.invoices.select_related(
                'exploitation', 'connection__exploitation',
                'contract__supply_point_default__connection__exploitation',
                'contract__supply_point_default__address',
                'contract__supply_point_default__connection',
            ).order_by('id')
        )
    for invoice in invoices:
        exploitation = _contract_exploitation(invoice.contract)
        if exploitation:
            yield exploitation
    for invoice in invoices:
        if invoice.exploitation_id:
            yield invoice.exploitation
        if invoice.connection_id and invoice.connection.exploitation_id:
            yield invoice.connection.exploitation

    city_ids = []
    for invoice in invoices:
        city_ids += _contract_city_ids(invoice.contract)
    if contract:
        city_ids += _contract_city_ids(contract)
    if city_ids:
        for exploitation in Exploitation.objects.filter(cities__in=city_ids).select_related('company').distinct().order_by('id'):
            yield exploitation

    holder = get_deposit_holder(deposit)
    if holder:
        from contract.models import Contract
        holder_contracts = Contract.objects.filter(holder=holder).select_related(
            'supply_point_default__connection__exploitation'
        ).order_by('id')
        for holder_contract in holder_contracts:
            exploitation = _contract_exploitation(holder_contract)
            if exploitation:
                yield exploitation


def get_deposit_exploitation(deposit):
    """Primera explotació que es pot deduir del compromís (vegeu `iter_deposit_exploitations`)."""
    return next(iter_deposit_exploitations(deposit), None)


def _normalize_vat(value):
    return re.sub(r'[^0-9A-Za-z]', '', value or '').upper()


def get_main_company():
    """Empresa principal: la que té el NIF de `ConfigProject main_company_token`."""
    from coredata.models import ConfigProject
    from service.models import Company

    config = ConfigProject.objects.filter(token='main_company_token').first()
    config_vat = _normalize_vat(config.value) if config else ''
    if not config_vat:
        return None
    for company in Company.objects.exclude(vat__isnull=True).exclude(vat=''):
        if _normalize_vat(company.vat) == config_vat:
            return company
    return None


def get_deposit_company(deposit):
    """
    Empresa del compromís. Primer la de la primera explotació candidata que en tingui (vegeu
    `iter_deposit_exploitations`); si cap, l'empresa de les factures; si cap, l'empresa principal
    (`main_company_token`) i, per acabar, l'única empresa que hi ha si només n'hi ha una.
    """
    from service.models import Company

    for exploitation in iter_deposit_exploitations(deposit):
        if exploitation.company_id:
            return exploitation.company
        company = exploitation.companies.order_by('id').first()
        if company:
            return company

    if deposit.pk:
        invoice = deposit.invoices.filter(company__isnull=False).select_related('company').order_by('id').first()
        if invoice:
            return invoice.company

    main_company = get_main_company()
    if main_company:
        return main_company

    companies = list(Company.objects.order_by('id')[:2])
    return companies[0] if len(companies) == 1 else None
