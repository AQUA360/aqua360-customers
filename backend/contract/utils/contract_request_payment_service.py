"""No crear el contracte fins que s'hagi cobrat la factura de la sol·licitud.

Si el ConfigProject `contract_request_require_paid_invoice` val `true`, una sol·licitud de
contracte no es pot finalitzar ni convertir en contracte mentre tingui alguna factura activa
sense cobrar. S'ignoren els pressupostos, les factures cancel·lades, inactives o suprimides i
les rectificatives. Si no queda cap factura activa, la sol·licitud passa.

Per defecte val `false` i no es fa res.
"""
from coredata.models import ConfigProject

REQUIRE_PAID_CONFIG_TOKEN = 'contract_request_require_paid_invoice'

# Sense cap de les paraules que el frontend fa servir per portar un error a un pas del formulari
# (mapErrorToStep): així l'error es mostra sense el botó «Anar al pas».
UNPAID_INVOICE_ERROR = (
    "La factura de la sol·licitud encara no s'ha cobrat. "
    "No es pot continuar fins que quedi saldada."
)


def _config_value(token):
    return ConfigProject.objects.filter(token=token).values_list('value', flat=True).first()


def is_contract_request_require_paid_invoice_enabled():
    value = _config_value(REQUIRE_PAID_CONFIG_TOKEN)
    return str(value or '').strip().lower() in ('true', '1', 'yes')


def contract_request_unpaid_invoice_errors(contract_request):
    """Errors de cobrament de la sol·licitud (llista buida si es pot continuar).

    No comprova si el paràmetre està actiu: ho ha de fer qui crida. «Cobrada» és tenir l'estat
    `invoice_status_paid_token`; un cobrament parcial compta com a no cobrada.
    """
    from billing.models import Invoice

    paid_token = _config_value('invoice_status_paid_token')
    if paid_token is None:
        return []

    invoices = Invoice.objects.filter(
        contract_request=contract_request,
        is_active=True,
        is_suppressed=False,
        parent_invoice__isnull=True,
    )
    budget_token = _config_value('invoice_type_budget_token')
    if budget_token:
        invoices = invoices.exclude(type__token=budget_token)
    cancelled_token = _config_value('invoice_status_cancelled_token')
    if cancelled_token:
        invoices = invoices.exclude(status__token=cancelled_token)

    if invoices.exclude(status__token=paid_token).exists():
        return [UNPAID_INVOICE_ERROR]
    return []


def contract_request_payment_block_errors(contract_request):
    """Errors que impedeixen crear el contracte per factura sense cobrar (buit si el paràmetre és inactiu)."""
    if not is_contract_request_require_paid_invoice_enabled():
        return []
    return contract_request_unpaid_invoice_errors(contract_request)
