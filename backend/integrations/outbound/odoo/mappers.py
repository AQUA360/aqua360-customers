from datetime import date
from decimal import Decimal

from django.utils import timezone

from billing.models import CommitmentDeposit, Invoice, InvoiceLineItem, PaymentMovement
from coredata.models import ConfigProject
from coredata.utils.other_utils import round_ceil
from service.models import Company
from service.utils.company_bank_service import get_company_bank

from .exceptions import OdooMappingError


def _to_float(value):
    if value is None:
        return 0.0
    return float(value)


def _round2(value):
    return round(_to_float(value), 2)


def resolve_partner_aqua_id(invoice: Invoice) -> str:
    """
    Àncora del partner a Odoo.

    Si la factura té contracte (directe, via sol·licitud o via baixa), l'aqua_id
    és el token del contracte. Si no, és customer_token_final.
    contract_request.token coincideix amb el token del contracte.
    """
    if invoice.contract and invoice.contract.token:
        return invoice.contract.token
    if invoice.contract_request and invoice.contract_request.token:
        return invoice.contract_request.token
    termination = invoice.contract_termination
    if termination and termination.contract and termination.contract.token:
        return termination.contract.token
    return invoice.customer_token_final or ""


def resolve_partner(invoice: Invoice) -> dict:
    if not invoice.customer_final:
        raise OdooMappingError(
            f"La factura {invoice.token} no té customer_final (nom del partner)."
        )
    if not invoice.customer_token_final:
        raise OdooMappingError(
            f"La factura {invoice.token} no té customer_token_final (vat del partner)."
        )

    return {
        "aqua_id": resolve_partner_aqua_id(invoice),
        "name": invoice.customer_final,
        "vat": resolve_partner_vat(invoice),
    }


def resolve_partner_vat(invoice: Invoice) -> str:
    """NIF/CIF del partner a Odoo: sempre customer_token_final."""
    return invoice.customer_token_final or ""


def resolve_journal(invoice: Invoice) -> dict:
    serie = invoice.serie
    if not serie or not serie.token:
        raise OdooMappingError(
            f"La factura {invoice.token} no té sèrie (billing.InvoiceSerie) per al diari Odoo."
        )
    return {
        "aqua_id": serie.token,
        "name": serie.name or serie.token,
    }


def resolve_payment_mode(payment_type_token: str, payment_type_name: str = "") -> dict:
    if not payment_type_token:
        raise OdooMappingError("Cal payment_type_token per al mode de pagament Odoo.")
    return {
        "id": payment_type_token,
        "name": payment_type_name or payment_type_token,
    }


def _product_company(product) -> dict:
    company = getattr(product, "company", None) if product else None
    return {
        "name": (company.name or "") if company else "",
        "vat": (company.vat or "") if company else "",
    }


def _abs_if(value, flag: bool):
    return abs(value) if flag and value is not None else value


def resolve_original_invoice(invoice: Invoice) -> Invoice | None:
    """
    Factura original retornada per un abonament (FR).

    Un abonament és una factura amb is_suppressed=True i l'original és la que
    té return_token == invoice.token.
    """
    if not invoice.is_suppressed or not invoice.token:
        return None
    return (
        Invoice.objects.filter(return_token=invoice.token)
        .exclude(pk=invoice.pk)
        .order_by("id")
        .first()
    )


def map_line_item(line: InvoiceLineItem, *, is_refund: bool = False) -> dict:
    product = line.product
    # if not product or not product.token:
    #     raise OdooMappingError(
    #         f"La línia {line.id} de factura no té producte amb token (pricing.Product)."
    #     )

    tax_token = line.tax.token if line.tax and line.tax.token else None
    if not tax_token:
        raise OdooMappingError(
            f"La línia {line.id} no té impost amb token (pricing.Tax)."
        )

    return {
        "product_id": {
            "aqua_id": product.token if product else "CUSTOM",
            "name": product.name or product.token if product else line.product_name,
            "company": _product_company(product),
        },
        "name": line.name or line.description or line.product_name or product.name,
        "quantity": _abs_if(_to_float(line.units), is_refund),
        "price_unit": line.price_unit,
        "discount": 0.0,
        "tax_ids": [tax_token],
        "price_subtotal": _abs_if(round_ceil(line.price), is_refund),
        "price_tax": _abs_if(round_ceil(line.tax_price), is_refund),
        "price_total": _abs_if(round_ceil(line.total), is_refund),
    }


def map_invoice_to_odoo(invoice: Invoice) -> dict:
    if not invoice.token:
        raise OdooMappingError("La factura no té token (aqua_id).")
    if not invoice.serie_final:
        raise OdooMappingError(f"La factura {invoice.token} no té serie_final (name Odoo).")
    if not invoice.issue_date:
        raise OdooMappingError(f"La factura {invoice.token} no té issue_date.")
    if invoice.subtotal_final is None or invoice.total_final is None:
        raise OdooMappingError(f"La factura {invoice.token} no té totals finals.")

    lines = invoice.line_items.filter(is_active=True).select_related(
        "product__company", "tax"
    )
    if not lines.exists():
        raise OdooMappingError(f"La factura {invoice.token} no té línies actives.")

    original_invoice = resolve_original_invoice(invoice)
    is_refund = original_invoice is not None
    move_type = "out_refund" if is_refund else "out_invoice"
    amount_untaxed = _abs_if(round_ceil(invoice.subtotal_final), is_refund)
    amount_total = _abs_if(round_ceil(invoice.total_final), is_refund)
    amount_tax = round_ceil(Decimal(str(amount_total)) - Decimal(str(amount_untaxed)))

    payload = {
        "aqua_id": invoice.token,
        "move_type": move_type,
        "name": invoice.serie_final,
        "invoice_date": invoice.issue_date.isoformat(),
        "partner_id": resolve_partner(invoice),
        "journal_id": resolve_journal(invoice),
        "payment_mode_id": resolve_payment_mode(
            invoice.payment_type_token_final or "",
            invoice.payment_type_final or "",
        ),
        "invoice_line_ids": [map_line_item(line, is_refund=is_refund) for line in lines],
        "amount_untaxed": amount_untaxed,
        "amount_tax": amount_tax,
        "amount_total": amount_total,
    }

    if invoice.due_date:
        payload["invoice_date_due"] = invoice.due_date.isoformat()

    if is_refund:
        if not original_invoice.token:
            raise OdooMappingError(
                f"L'original de l'abonament {invoice.token} no té token."
            )
        payload["reversed_aqua_id"] = original_invoice.token

    return payload


def _company_bank_journal(company_bank) -> dict | None:
    if not company_bank or not company_bank.token:
        return None

    # El nom de diari del compte; si no en té, el nom del banc.
    journal_name = (company_bank.accounting_journal or "").strip()
    if not journal_name and company_bank.bank:
        journal_name = company_bank.bank.name

    return {
        "aqua_id": company_bank.token,
        "name": journal_name or company_bank.token,
    }


def _default_main_company_bank():
    """
    Banc per defecte de l'empresa amb VAT = ConfigProject main_company_token.
    """
    config = ConfigProject.objects.filter(token="main_company_token").first()
    if not config or not config.value:
        return None
    company = Company.objects.filter(vat=config.value).first()
    if not company:
        return None
    return get_company_bank(company)


def resolve_payment_journal(movement: PaymentMovement) -> dict:
    """
    Diari bancari Odoo del moviment: sempre amb CompanyBank.

    Prioritat:
      1. CompanyBank de la remesa.
      2. payment_company_bank de la factura del pagament.
      3. Banc per defecte de l'empresa principal (main_company_token).
    """
    company_bank = None
    if movement.payment_remittance and movement.payment_remittance.company_bank:
        company_bank = movement.payment_remittance.company_bank
    elif movement.payment and movement.payment.invoice:
        company_bank = movement.payment.invoice.payment_company_bank

    journal = _company_bank_journal(company_bank)
    if journal:
        return journal

    journal = _company_bank_journal(_default_main_company_bank())
    if journal:
        return journal

    raise OdooMappingError(
        f"El moviment {movement.token or movement.id} no té banc d'empresa "
        "(ni remesa, ni factura, ni banc per defecte de la companyia "
        "principal main_company_token)."
    )


def resolve_movement_invoice(movement: PaymentMovement) -> Invoice | None:
    if movement.payoff_invoice:
        return movement.payoff_invoice
    if movement.payment and movement.payment.invoice:
        return movement.payment.invoice
    return None


def is_movement_pushable(movement: PaymentMovement) -> bool:
    if not movement.is_active:
        return False
    if movement.is_positive is None:
        return False
    if not movement.payment:
        return False
    if movement.payment.amount is None:
        return False
    return True


def movement_signed_amount(movement: PaymentMovement) -> float:
    """Import amb signe: positiu si és cobrament, negatiu si és devolució."""
    amount = round_ceil(abs(movement.payment.amount))
    if movement.is_positive is False:
        return -amount
    return amount


def resolve_movement_partner(movement: PaymentMovement, invoice: Invoice | None) -> dict:
    if invoice:
        return resolve_partner(invoice)

    payment = movement.payment
    aqua_id = payment.customer_token_final
    name = payment.customer_final
    if not aqua_id or not name:
        raise OdooMappingError(
            f"El moviment {movement.token or movement.id} no té factura ni "
            "customer_token_final/customer_final al pagament."
        )

    vat = ""
    contract = payment.contract
    if contract and contract.company and contract.company.vat:
        vat = contract.company.vat
    elif payment.payer_token_final:
        vat = payment.payer_token_final
    else:
        vat = aqua_id

    return {
        "aqua_id": aqua_id,
        "name": name,
        "vat": vat,
    }


def build_movement_memo(movement: PaymentMovement, invoice: Invoice | None) -> str:
    label = "Cobrament rebut"
    if invoice and invoice.serie_final:
        label = f"{label} {invoice.serie_final}"
    parts = [label]
    if movement.payment_remittance and movement.payment_remittance.token:
        parts.append(f"remesa {movement.payment_remittance.token}")
    return " - ".join(parts)


def resolve_movement_payment_direction(
    movement: PaymentMovement, invoice: Invoice | None, payment_type_token
) -> str:
    """
    'inbound' per defecte. 'outbound' si el pagament (token '04...') no té
    factura ni compromís però sí contracte o persona, el mètode no és BALANCE
    i el moviment és positiu.
    """
    payment = movement.payment
    if (
        (payment.token or "").startswith("04")
        and not invoice
        and not payment.commitment_deposit_id
        and (payment.contract_id or payment.person_id)
        and payment_type_token != "BALANCE"
        and movement.is_positive
    ):
        return "outbound"
    return "inbound"


def resolve_movement_reconcile_id(
    movement: PaymentMovement, invoice: Invoice | None
) -> str:
    """
    aqua_id per a reconcile.invoice_aqua_id: factura, si no compromís,
    si no contracte, si no persona.
    """
    if invoice and invoice.token:
        return invoice.token
    payment = movement.payment
    for related in (payment.commitment_deposit, payment.contract, payment.person):
        token = getattr(related, "token", None) if related else None
        if token:
            return token
    return ""


def map_payment_movement_to_odoo(movement: PaymentMovement) -> dict:
    if not is_movement_pushable(movement):
        raise OdooMappingError(
            f"El moviment {movement.id} no és enviable a Odoo "
            "(cal is_active, is_positive informat i payment amb import)."
        )
    if not movement.token:
        raise OdooMappingError(f"El moviment {movement.id} no té token (aqua_id).")
    if not movement.movement_date:
        raise OdooMappingError(f"El moviment {movement.token} no té movement_date.")

    payment = movement.payment
    invoice = resolve_movement_invoice(movement)

    payment_type = movement.payment_type
    payment_type_token = (
        payment_type.token if payment_type else payment.payment_type_token
    )
    payment_type_name = payment_type.name if payment_type else payment.payment_type
    # default_type = ConfigProject.objects.filter(token="CARD").first()

    payload = {
        "aqua_id": movement.token,
        "payment_type": resolve_movement_payment_direction(
            movement, invoice, payment_type_token
        ),
        "partner_id": resolve_movement_partner(movement, invoice),
        "amount": movement_signed_amount(movement),
        "date": movement.movement_date.isoformat(),
        "memo": build_movement_memo(movement, invoice),
    }

    reconcile_id = resolve_movement_reconcile_id(movement, invoice)
    # de moment ho comentem, si veiem que peta al pagar un compromís o pagament suelto, ho canviem
    # if reconcile_id:
    #     payload["reconcile"] = {"invoice_aqua_id": reconcile_id}
    if invoice and invoice.token:
        payload["reconcile"] = {"invoice_aqua_id": reconcile_id}

    if payment_type_token:
        payload["payment_mode_id"] = resolve_payment_mode(
            payment_type_token,
            payment_type_name if payment_type_name else "",
        )

    if payment_type_token and payment_type_token != "CASH":
        payload["journal_id"] = resolve_payment_journal(movement)

    return payload


def _commitment_date(deposit: CommitmentDeposit, override=None):
    """
    Data del compromís a Odoo.

    Prioritat: override explícit → start_date → created_at (data civil).
    """
    if override is not None:
        return override
    if deposit.start_date:
        return deposit.start_date
    if deposit.created_at:
        return deposit.created_at.date()
    return None


def map_commitment_deposit_create_to_odoo(
    deposit: CommitmentDeposit, *, date_override=None
) -> dict:
    """
    POST /commitment/create (i cada ítem de /batch/commitment/create).

    id_compromis = CommitmentDeposit.token
    aqua_invoice_ids = tokens de les factures vinculades
    commitment_terms = PaymentCommitment amb is_guide=True (pla de terminis)
    """
    if not deposit.token:
        raise OdooMappingError(
            f"El compromís {deposit.id} no té token (id_compromis)."
        )

    commit_date = _commitment_date(deposit, date_override)
    if not commit_date:
        raise OdooMappingError(
            f"El compromís {deposit.token} no té start_date ni created_at."
        )

    # Sense repeticions (contracte Odoo: almenys una, sense duplicats).
    seen = set()
    invoice_tokens = []
    for token in (
        deposit.invoices.exclude(token__isnull=True)
        .exclude(token="")
        .order_by("id")
        .values_list("token", flat=True)
    ):
        if not token or token in seen:
            continue
        seen.add(token)
        invoice_tokens.append(token)
    if not invoice_tokens:
        raise OdooMappingError(
            f"El compromís {deposit.token} no té factures amb token "
            "(aqua_invoice_ids)."
        )

    terms_qs = (
        deposit.payment_commitments.filter(is_guide=True)
        .exclude(due_date__isnull=True)
        .exclude(amount__isnull=True)
        .order_by("due_date", "id")
    )
    terms = []
    for term in terms_qs:
        amount = _round2(term.amount)
        if amount <= 0:
            raise OdooMappingError(
                f"El termini {term.id} del compromís {deposit.token} "
                f"té amount={amount} (cal > 0)."
            )
        terms.append(
            {
                "due_date": term.due_date.isoformat(),
                "amount": amount,
            }
        )
    if not terms:
        raise OdooMappingError(
            f"El compromís {deposit.token} no té terminis guia "
            "(PaymentCommitment is_guide=True amb due_date i amount)."
        )

    return {
        "id_compromis": deposit.token,
        "date": commit_date.isoformat(),
        "aqua_invoice_ids": invoice_tokens,
        "commitment_terms": terms,
    }


def map_commitment_deposit_cancel_to_odoo(
    deposit: CommitmentDeposit, *, date_override=None
) -> dict:
    """
    POST /commitment/cancel (i cada ítem de /batch/commitment/cancel).

    date no pot ser posterior a avui (regla del connector Odoo).
    """
    if not deposit.token:
        raise OdooMappingError(
            f"El compromís {deposit.id} no té token (id_compromis)."
        )

    cancel_date = date_override
    if cancel_date is None:
        if deposit.updated_at:
            cancel_date = deposit.updated_at.date()
        else:
            cancel_date = _commitment_date(deposit)
    if not cancel_date:
        raise OdooMappingError(
            f"El compromís {deposit.token} no té data de cancel·lació."
        )

    today = timezone.localdate()
    if isinstance(cancel_date, date) and cancel_date > today:
        raise OdooMappingError(
            f"La data de cancel·lació del compromís {deposit.token} "
            f"({cancel_date.isoformat()}) no pot ser posterior a avui "
            f"({today.isoformat()})."
        )

    return {
        "id_compromis": deposit.token,
        "date": cancel_date.isoformat(),
    }
