"""
Encaminament de remeses SEPA: decideix a quin compte de l'empresa emissora
(`CompanyBank`) va cada rebut, segons la seva explotació i l'entitat bancària
del PAGADOR.

El mapa el configura cada empresa a `service.models.CompanyBankRouting` (pàgina
d'empresa, pestanya d'encaminament de remeses). Aquí només s'aplica.

Les remeses de cobrament i les de transferències de retorn tenen cadascuna el
seu mapa (`CompanyBankRouting.operation`). A les de retorn, l'IBAN que mana és
el del client que rep els diners.
"""

from collections import defaultdict

from django.db.models import OuterRef, Subquery

from billing.models import Invoice
from service.models import CompanyBank, CompanyBankRouting


def parse_payer_iban(iban):
    """
    Torna `(codi_pais, codi_entitat)` d'un IBAN de pagador.

    El codi d'entitat són els 4 dígits que segueixen el dígit de control i és el
    que `coredata.Bank.token` desa (p. ex. '2100' = CaixaBank). Només té sentit
    als IBAN espanyols; als estrangers l'entitat es torna buida i el que mana és
    el país.
    """
    if not iban:
        return None, None

    iban = str(iban).replace(' ', '').upper()
    if len(iban) < 4 or not iban[:2].isalpha():
        return None, None

    country = iban[:2]
    if country != 'ES' or len(iban) < 8:
        return country, None

    entity = iban[4:8]
    return country, entity if entity.isdigit() else None


def get_payment_company_id(payment_row):
    """
    Empresa emissora d'un rebut. Ve de la factura; els rebuts sense factura
    (compromisos i rebuts solts) pengen de l'empresa de la seva explotació.

    `payment_row` és un dict del `values()` de `build_payments_values()`.
    """
    company_id = (
        payment_row.get('invoice__company_id')
        # Hi ha clients on `Invoice.company` està buit a quasi totes les
        # factures i l'única via és l'explotació que les va emetre.
        or payment_row.get('invoice__exploitation__company_id')
        or payment_row.get('commitment_deposit__contract__supply_point_default__connection__exploitation__company_id')
        # Compromís sense contracte (per persona): l'empresa de l'explotació de les seves factures
        or payment_row.get('deposit_invoice_company_id')
        or payment_row.get('contract__supply_point_default__connection__exploitation__company_id')
    )
    if company_id:
        return company_id
    # Compromís per persona sense cap empresa a les factures: contractes de les factures, adreça,
    # empresa principal... (només per als rebuts que arriben aquí sense empresa)
    deposit_id = payment_row.get('commitment_deposit_id')
    if deposit_id:
        from billing.models import CommitmentDeposit
        from billing.utils.commitment_deposit_resolvers import get_deposit_company
        deposit = CommitmentDeposit.objects.filter(id=deposit_id).first()
        company = get_deposit_company(deposit) if deposit else None
        return company.id if company else None
    return None


def get_payment_exploitation_id(payment_row):
    """Explotació d'un rebut, amb els mateixos camins que `get_payment_company_id()`."""
    exploitation_id = (
        payment_row.get('invoice__exploitation_id')
        or payment_row.get('invoice__contract__supply_point_default__connection__exploitation_id')
        or payment_row.get('commitment_deposit__contract__supply_point_default__connection__exploitation_id')
        or payment_row.get('deposit_invoice_exploitation_id')
        or payment_row.get('contract__supply_point_default__connection__exploitation_id')
    )
    if exploitation_id:
        return exploitation_id
    # Compromís per persona: contractes de les factures, adreça, titular...
    deposit_id = payment_row.get('commitment_deposit_id')
    if deposit_id:
        from billing.models import CommitmentDeposit
        from billing.utils.commitment_deposit_resolvers import get_deposit_exploitation
        deposit = CommitmentDeposit.objects.filter(id=deposit_id).first()
        exploitation = get_deposit_exploitation(deposit) if deposit else None
        return exploitation.id if exploitation else None
    return None


def build_payments_values(payments):
    """
    Les dades mínimes per encaminar, en una sola consulta: no cal instanciar els
    `Payment` sencers per decidir-ne el compte.
    """
    deposit_invoice_company = Invoice.objects.filter(
        payment_commitments=OuterRef('commitment_deposit_id'), exploitation__company__isnull=False,
    ).order_by('id').values('exploitation__company_id')[:1]
    deposit_invoice_exploitation = Invoice.objects.filter(
        payment_commitments=OuterRef('commitment_deposit_id'), exploitation__isnull=False,
    ).order_by('id').values('exploitation_id')[:1]
    return payments.annotate(
        deposit_invoice_company_id=Subquery(deposit_invoice_company),
        deposit_invoice_exploitation_id=Subquery(deposit_invoice_exploitation),
    ).values(
        'id',
        'deposit_invoice_exploitation_id',
        'invoice__exploitation_id',
        'invoice__contract__supply_point_default__connection__exploitation_id',
        'commitment_deposit__contract__supply_point_default__connection__exploitation_id',
        'contract__supply_point_default__connection__exploitation_id',
        'deposit_invoice_company_id',
        'commitment_deposit_id',
        'payment_bank',
        'invoice__company_id',
        'invoice__exploitation__company_id',
        'commitment_deposit__contract__supply_point_default__connection__exploitation__company_id',
        'contract__supply_point_default__connection__exploitation__company_id',
    )


def empty_routing_map():
    return {'banks': {}, 'foreign': None, 'default': None}


def get_company_routing_maps(company_ids, operation=CompanyBankRouting.OPERATION_COLLECTION):
    """
    Per cada empresa, el seu mapa d'encaminament de l'operació demanada ja
    resolt en diccionaris:
    `{company_id: {'banks': {bank_id: company_bank_id}, 'foreign': id, 'default': id,
    'exploitations': {exploitation_id: {'banks', 'foreign', 'default'}}}}`.
    """
    maps = defaultdict(lambda: {**empty_routing_map(), 'exploitations': defaultdict(empty_routing_map)})

    routings = CompanyBankRouting.objects.filter(
        company_id__in=company_ids, operation=operation, is_active=True
    ).values('company_id', 'exploitation_id', 'bank_id', 'company_bank_id', 'match_type')

    for routing in routings:
        scope = maps[routing['company_id']]
        if routing['exploitation_id']:
            scope = scope['exploitations'][routing['exploitation_id']]
        if routing['match_type'] == CompanyBankRouting.MATCH_PAYER_BANK:
            if routing['bank_id']:
                scope['banks'][routing['bank_id']] = routing['company_bank_id']
        elif routing['match_type'] == CompanyBankRouting.MATCH_FOREIGN:
            scope['foreign'] = routing['company_bank_id']
        elif routing['match_type'] == CompanyBankRouting.MATCH_DEFAULT:
            scope['default'] = routing['company_bank_id']

    return maps


def match_routing_map(routing_map, entity_bank_id, country):
    """Compte que dona un mapa (general o d'explotació), o None si no en diu res."""
    bank_id = routing_map['banks'].get(entity_bank_id) if entity_bank_id else None
    if not bank_id and country and country != 'ES':
        bank_id = routing_map['foreign']
    return bank_id or routing_map['default']


def get_company_fallback_banks(company_ids):
    """
    Compte de recanvi de cada empresa per quan el mapa no diu res, com a
    `{company_id: (company_bank_id, es_explicit)}`.

    És el marcat com a `is_default` i, si no n'hi ha cap, el primer compte SEPA
    actiu. Aquest segon cas és una tria arbitrària (mana l'id més baix) i per
    això es marca amb `es_explicit=False`: l'empresa hauria de tenir una fila
    `default` al mapa o un compte per defecte, i mentre no en tingui s'avisa.

    L'excepció és una empresa amb un sol compte: allà no hi ha res a triar ni a
    encaminar, i marcar-ho com a ambigu només generaria soroll.
    """
    fallbacks = {}
    counts = defaultdict(int)
    banks = CompanyBank.objects.filter(
        company_id__in=company_ids, is_active=True
    ).order_by('-is_default', '-is_sepa', 'id').values('id', 'company_id', 'is_default')

    for bank in banks:
        counts[bank['company_id']] += 1
        fallbacks.setdefault(bank['company_id'], (bank['id'], bool(bank['is_default'])))

    return {
        company_id: (bank_id, is_explicit or counts[company_id] == 1)
        for company_id, (bank_id, is_explicit) in fallbacks.items()
    }


def get_bank_entity_map(entity_codes):
    """`{codi_entitat: bank_id}` del catàleg, per traduir l'IBAN a `Bank`."""
    from coredata.models import Bank

    if not entity_codes:
        return {}

    return dict(
        Bank.objects.filter(token__in=entity_codes).values_list('token', 'id')
    )


def resolve_payment_banks(payments, manual_assignments=None, companies=None, is_return=False):
    """
    Decideix el compte de cada rebut i torna `(assignacions, avisos)`:

      - `assignacions`: `{id_pagament (str): id_company_bank (int)}`, amb només
        els rebuts que s'han pogut encaminar.
      - `avisos`: llista de `{code, count, payments}` per ensenyar a la pantalla
        de remeses. No bloquegen mai la generació.

    Precedència, de més concret a més general:
      0. assignació manual feta per l'usuari al llistat de rebuts,
      1. el mapa propi de l'explotació del rebut, si en té,
      2. el mapa general de l'empresa,
      3. el compte per defecte de l'empresa.
    A cada mapa: entitat del pagador, IBAN estranger i `default`.

    `companies` (ids de les empreses emissores seleccionades) només serveix per
    avisar dels rebuts que són d'una altra empresa: no els deixa fora, perquè
    qui tria les factures de la remesa és l'usuari.

    `is_return` tria el mapa de transferències de retorn en lloc del de
    cobraments.
    """
    manual_assignments = manual_assignments or {}
    selected_companies = {str(c) for c in companies} if companies else None

    rows = list(build_payments_values(payments))
    if not rows:
        return {}, []

    single_company_id = (
        int(next(iter(selected_companies)))
        if selected_companies and len(selected_companies) == 1 else None
    )
    # Rebuts sense factura ni contracte (p. ex. devolucions a una persona) no
    # tenen d'on treure l'empresa. Si la remesa és d'una sola empresa no hi ha
    # cap ambigüitat i s'hi atribueixen, en lloc de quedar-se fora sense que
    # ningú se n'adoni. S'ha de fer abans de carregar els mapes, perquè també
    # se'n carreguin el d'aquesta empresa i el seu compte per defecte.
    payment_companies = {
        row['id']: get_payment_company_id(row) or single_company_id for row in rows
    }
    company_ids = set(payment_companies.values())
    company_ids.discard(None)

    routing_maps = get_company_routing_maps(
        company_ids, operation=CompanyBankRouting.operation_for(is_return)
    )
    fallback_banks = get_company_fallback_banks(company_ids)

    parsed = {row['id']: parse_payer_iban(row['payment_bank']) for row in rows}
    entity_codes = {entity for _, entity in parsed.values() if entity}
    bank_by_entity = get_bank_entity_map(entity_codes)

    assignments = {}
    warnings = defaultdict(list)

    for row in rows:
        payment_id = str(row['id'])

        manual_bank = manual_assignments.get(payment_id, manual_assignments.get(row['id']))
        if manual_bank:
            assignments[payment_id] = int(manual_bank)
            continue

        company_id = payment_companies[row['id']]
        if not company_id:
            warnings['payment_without_company'].append(row['id'])
            continue

        if selected_companies is not None and str(company_id) not in selected_companies:
            warnings['payment_from_other_company'].append(row['id'])

        country, entity = parsed[row['id']]
        if not country:
            warnings['payment_without_iban'].append(row['id'])

        company_map = routing_maps[company_id]
        entity_bank_id = bank_by_entity.get(entity) if entity else None
        # Sense cap mapa propi no cal esbrinar l'explotació del rebut.
        exploitation_map = company_map['exploitations'] and company_map['exploitations'].get(
            get_payment_exploitation_id(row))

        bank_id = match_routing_map(exploitation_map, entity_bank_id, country) if exploitation_map else None
        if not bank_id:
            bank_id = match_routing_map(company_map, entity_bank_id, country)
        if not bank_id:
            bank_id, is_explicit = fallback_banks.get(company_id, (None, False))
            if bank_id and not is_explicit:
                # L'empresa no té ni fila `default` al mapa ni cap compte
                # marcat per defecte: el compte que s'hi acaba fent servir
                # és el primer de la llista i no l'ha triat ningú.
                warnings['company_without_default_bank'].append(row['id'])

        if not bank_id:
            warnings['company_without_bank'].append(row['id'])
            continue

        assignments[payment_id] = bank_id

    # Els avisos viatgen amb una mostra d'ids: el llistat sencer no cap a la
    # pantalla i el que interessa és el recompte.
    warning_list = [
        {'code': code, 'count': len(ids), 'payments': ids[:20]}
        for code, ids in warnings.items()
    ]

    return assignments, warning_list
