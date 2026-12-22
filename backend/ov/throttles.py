from django.conf import settings
from django.core.cache import caches
from rest_framework.throttling import SimpleRateThrottle


class DniEnumerationThrottle(SimpleRateThrottle):
    """
    Rate limit for `GET /ov/contracts/`, which returns contract and holder data
    for an arbitrary DNI supplied in the query string.

    Without a limit the endpoint can be used to enumerate the customer base: a
    caller only has to guess a document number. The throttle bounds how many
    lookups one authenticated OV account can perform, which raises the cost of
    an enumeration run and makes it observable.

    The cache key is the authenticated user rather than the requested DNI: an
    attacker probing the customer base varies the DNI on every call, so a
    per-DNI counter would never trip.

    `.rate` is declared on the class from `OV_ENDPOINT_THROTTLE_RATE` (settings),
    so no `DEFAULT_THROTTLE_RATES` entry is required. Every subclass inherits it
    and keeps its own scope, i.e. its own counter.

    Note: this uses Django's default cache, which is `LocMemCache` in this
    project, so the counter is held per worker process and the effective limit
    is `rate * GUNICORN_WORKERS`. Pointing `cache` at a shared backend would
    make it exact.
    """

    scope = "ov_contracts_dni"
    # Taxa comuna dels endpoints de l'OV amb límit propi (per compte i per scope)
    rate = getattr(settings, "OV_ENDPOINT_THROTTLE_RATE", "150/min")
    # Cache pròpia dels límits de l'OV: compartida entre processos si hi ha
    # OV_THROTTLE_REDIS_URL (veure settings), en memòria per procés si no.
    cache = caches["throttle"] if "throttle" in settings.CACHES else caches["default"]

    # En mode «true», si la petició porta una signatura vàlida (X-OV-Client), hi ha dos comptadors:
    #  1) per abonat (compte + client), amb OV_CLIENT_THROTTLE_RATIO (20 %) de la taxa;
    #  2) un sostre per compte amb la taxa completa, perquè repartir peticions entre molts
    #     abonats no esquivi el límit del compte.
    # Així un abonat que esgota el seu límit no bloqueja la resta fins que s'arriba al sostre.
    # Sense client validat (mode «false» o «debug», que no el desen, o sense capçaleres) tot es
    # comporta com abans: només compta el compte.
    # Els comptadors només són exactes entre processos amb OV_THROTTLE_REDIS_URL.
    # Una petició només es compta si passa els dos comptadors: un 429 no en consumeix cap.
    _account_only = False
    _wait = None

    @staticmethod
    def _validated_client(request):
        return getattr(request, "_ov_client", None)

    def get_cache_key(self, request, view):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            ident = user.pk
            client = self._validated_client(request)
            if client and not self._account_only:
                ident = f"{ident}:{client}"
        else:
            ident = self.get_ident(request)
        return self.cache_format % {"scope": self.scope, "ident": ident}

    def allow_request(self, request, view):
        if not self._validated_client(request):
            return super().allow_request(request, view)
        if self.rate is None:
            return True
        self.now = self.timer()
        full = self.num_requests
        ratio = getattr(settings, "OV_CLIENT_THROTTLE_RATIO", 0.2)
        counters, waits = [], []
        # Primer es miren els dos comptadors (abonat i compte) sense escriure res
        for account_only, limit in ((False, max(1, int(full * ratio))), (True, full)):
            self._account_only = account_only
            key = self.get_cache_key(request, view)
            history = self.cache.get(key, [])
            while history and history[-1] <= self.now - self.duration:
                history.pop()
            if len(history) >= limit:
                # Temps fins que aquest comptador torna a baixar del seu límit
                waits.append(self.duration - (self.now - history[limit - 1]))
            counters.append((key, history))
        self._account_only = False
        if waits:
            self._wait = max(waits)
            return self.throttle_failure()
        for key, history in counters:
            history.insert(0, self.now)
            self.cache.set(key, history, self.duration)
        return True

    def wait(self):
        if self._wait is not None:
            return self._wait
        return super().wait()


class PersonDataThrottle(DniEnumerationThrottle):
    """
    Rate limit for `GET /ov/person-data/?dni=`, which exposes the phones,
    emails and addresses of an arbitrary DNI. Same enumeration risk as
    `/ov/contracts/`, but contact data is more sensitive, so it has its own
    scope (it does not consume the contracts budget).

    The counter is keyed by the authenticated OV account (see the parent
    class), which is shared by the external Virtual Office service.
    """

    scope = "ov_person_data_dni"


class QuickPayThrottle(DniEnumerationThrottle):
    """
    Rate limit for `POST /ov/invoice/quick-pay/`, which resolves an invoice
    from a contract number, an invoice number and its exact amount supplied by
    the caller without a contract token.

    The three fields make guessing harder than a bare DNI, but the endpoint
    still leaks whether a given combination exists, so it shares the same
    per-account budget approach as the other enumeration-prone endpoints. It
    has its own scope (it does not consume the contracts or person-data
    budgets).
    """

    scope = "ov_quick_pay"


class SepaDocumentThrottle(DniEnumerationThrottle):
    """
    Rate limit for `GET/POST /ov/procedures/<contract_token>/sepa-signed/` and
    `upload-sepa-signed/`: the SEPA mandate holds bank data and is requested with a
    contract token only, so guessing tokens must be slow and observable.
    """

    scope = "ov_sepa_document"


class CancelDirectDebitThrottle(DniEnumerationThrottle):
    """
    Rate limit for `POST /ov/procedures/<contract_token>/cancel-direct-debit/`, which can
    leave a contract without direct debit. Not meant to be used in bursts.
    """

    scope = "ov_cancel_direct_debit"


class PaymentReceiptThrottle(DniEnumerationThrottle):
    """
    Rate limit for `GET /ov/payment-receipt/`.

    Payment tokens are sequential, so the endpoint is enumerable even when the
    caller also has to supply the contract token and the payer's DNI. It has its
    own scope (it does not consume the contracts or person-data budgets).
    """

    scope = "ov_payment_receipt"


class ReturnRequestThrottle(DniEnumerationThrottle):
    """
    Rate limit for `POST /ov/invoice/return-request/`.

    Creating incidents is a write operation, so the endpoint must not be usable
    to flood the helpdesk queue by iterating invoice tokens. It has its own
    scope (it does not consume the contracts, person-data, quick-pay or receipt
    budgets).
    """

    scope = "ov_invoice_return_request"


class ContractProcedureThrottle(DniEnumerationThrottle):
    """
    Rate limit for `POST /ov/procedures/contract/`.

    Creating contract requests is a write operation that also materialises
    `PersonBank`/`GeneralPayment` rows, so the endpoint must not be usable to
    flood the customer-service queue or create payment records in bulk by
    iterating DNIs and properties. It has its own scope (it does not consume
    the other OV budgets).
    """

    scope = "ov_procedures_contract"


class ContractTerminationProcedureThrottle(DniEnumerationThrottle):
    """
    Rate limit for `POST /ov/procedures/contract-termination/`.

    Termination requests are write operations that land in the
    customer-service queue, and the endpoint answers differently depending on
    whether a contract token and holder DNI match, so it must not be usable to
    flood the queue or to probe contract/holder pairs. It has its own scope.
    """

    scope = "ov_procedures_contract_termination"


class ContractChangeProcedureThrottle(DniEnumerationThrottle):
    """
    Rate limit for `POST /ov/procedures/contract-change/`.

    A change of name creates a termination request, a contract request and
    payment records in one go, and answers differently depending on whether a
    contract token and holder DNI match. It must not be usable to flood the
    customer-service queue or to probe contract/holder pairs. It has its own
    scope.
    """

    scope = "ov_procedures_contract_change"


class PersonInvoicesThrottle(DniEnumerationThrottle):
    """
    Rate limit for `GET /ov/person-invoices/?dni=`, which returns every
    invoice in which an arbitrary DNI was the holder or the payer. A single
    DNI is enough to obtain the whole invoice history of a person, so it has
    the same enumeration risk as `/ov/person-data/`. It has its own scope (it
    does not consume the other OV budgets).
    """

    scope = "ov_person_invoices_dni"


class PersonContractsThrottle(DniEnumerationThrottle):
    """
    Rate limit for `GET /ov/person-contracts/?dni=`, which returns the current
    and past contracts of an arbitrary DNI with its role in each one. Same
    enumeration risk as `/ov/person-invoices/`, so it has its own scope (it
    does not consume the other OV budgets).
    """

    scope = "ov_person_contracts_dni"


class IbanUpdateThrottle(DniEnumerationThrottle):
    """
    Rate limit for `POST /ov/billing-data/update-iban/`, que canvia el compte
    de domiciliació d'un contracte. Té el seu propi marge (no consumeix els
    altres). Compta per compte OV, que és compartit.
    """

    scope = "ov_update_iban"


class InvoicePaidThrottle(DniEnumerationThrottle):
    """
    Rate limit for `POST /ov/invoice/paid/`, que marca una factura com a
    pagada. Marge propi i compartit pel compte OV, igual que el de quick-pay.
    """

    scope = "ov_invoice_paid"


class OVGeneralThrottle(DniEnumerationThrottle):
    """
    Límit general (per compte OV) per als endpoints que no en tenen un de propi: consultes
    per token de contracte o de factura, diccionaris, descàrregues. Evita l'enumeració i la
    força bruta en els que abans no tenien cap límit. La taxa és de tot el compte compartit
    de l'OV, per això és generosa; es pot ajustar amb OV_GENERAL_THROTTLE_RATE.
    """

    scope = "ov_general"

    def __init__(self):
        self.rate = getattr(settings, "OV_GENERAL_THROTTLE_RATE", "600/min")
        super().__init__()


class CreateReadingThrottle(DniEnumerationThrottle):
    """
    Límit per a `POST /ov/readings/` (crea lectures que acaben a la facturació). Marge propi.
    """

    scope = "ov_create_reading"
