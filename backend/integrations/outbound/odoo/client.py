import requests
from django.conf import settings
from django.utils import timezone

from integrations.models import IntegrationRequestLog

from .exceptions import OdooApiError

PROVIDER = "odoo"
TRANSPORT_FASTAPI = "fastapi"
TRANSPORT_JSON2 = "json2"
INVOICES_ENDPOINT = "/invoices"
PAYMENTS_ENDPOINT = "/payments"
JSON2_INVOICE_MODEL = "x_aqua_invoice"
JSON2_PAYMENT_MODEL = "x_aqua_payment"
JSON2_INVOICE_ENDPOINT = f"/json/2/{JSON2_INVOICE_MODEL}/create"
JSON2_PAYMENT_ENDPOINT = f"/json/2/{JSON2_PAYMENT_MODEL}/create"
JSON2_USER_AGENT = "Aqua360-Customers/odoo-json2"
JSON2_COMMITMENTS_UNSUPPORTED = (
    "El transport json2 no admet compromisos de pagament. "
    "Només factures (x_aqua_invoice) i pagaments (x_aqua_payment)."
)


def normalize_odoo_transport(value) -> str:
    transport = (value or TRANSPORT_FASTAPI).strip().lower()
    if transport not in (TRANSPORT_FASTAPI, TRANSPORT_JSON2):
        raise OdooApiError(
            f"ODOO_TRANSPORT desconegut: {value!r}. "
            f"Usa '{TRANSPORT_FASTAPI}' o '{TRANSPORT_JSON2}'."
        )
    return transport


def wrap_json2_vals(payload: dict) -> dict:
    """Embolcalla el JSON del contracte per al create natiu d'Odoo."""
    aqua_id = ""
    if isinstance(payload, dict) and payload.get("aqua_id") is not None:
        aqua_id = str(payload.get("aqua_id"))
    return {
        "vals_list": [
            {
                "x_aqua_id": aqua_id,
                "x_aqua_json": payload,
            }
        ]
    }


def json2_model_for_batch(endpoint: str, object_type: str = "") -> str:
    hint = f"{endpoint or ''} {object_type or ''}".lower()
    if "commitment" in hint:
        raise OdooApiError(JSON2_COMMITMENTS_UNSUPPORTED)
    if "payment" in hint:
        return JSON2_PAYMENT_MODEL
    return JSON2_INVOICE_MODEL


def ensure_commitments_supported(client) -> None:
    if getattr(client, "is_json2", False):
        raise OdooApiError(JSON2_COMMITMENTS_UNSUPPORTED)


def _odoo_id_from_create_response(payload):
    if isinstance(payload, list):
        return payload[0] if payload else None
    if isinstance(payload, dict):
        return payload.get("id")
    if isinstance(payload, int):
        return payload
    return None


class OdooClient:
    def __init__(self, base_url=None, api_key=None, timeout=None, transport=None):
        self.base_url = (base_url or settings.ODOO_BASE_URL or "").rstrip("/")
        self.api_key = api_key or getattr(settings, "ODOO_API_KEY", "")
        self.timeout = timeout or getattr(settings, "ODOO_TIMEOUT", 30)
        self.database = (getattr(settings, "ODOO_DATABASE", "") or "").strip()
        if transport is None:
            transport = getattr(settings, "ODOO_TRANSPORT", TRANSPORT_FASTAPI)
        self.transport = normalize_odoo_transport(transport)

    @property
    def is_json2(self) -> bool:
        return self.transport == TRANSPORT_JSON2

    def _get_headers(self):
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if not self.api_key:
            return headers
        if self.is_json2:
            headers["Authorization"] = f"Bearer {self.api_key}"
            headers["User-Agent"] = JSON2_USER_AGENT
            if self.database:
                headers["X-Odoo-Database"] = self.database
        else:
            headers["Aqua360-Api-Key"] = self.api_key
        return headers

    def _log_request(
        self,
        *,
        method,
        endpoint,
        request_payload,
        response_payload=None,
        status_code=None,
        success=False,
        error_message="",
        object_type="",
        object_id="",
    ):
        IntegrationRequestLog.objects.create(
            provider=PROVIDER,
            direction=IntegrationRequestLog.DIRECTION_OUTBOUND,
            method=method,
            endpoint=endpoint,
            request_payload=request_payload,
            response_payload=response_payload,
            status_code=status_code,
            success=success,
            error_message=error_message,
            object_type=object_type,
            object_id=object_id,
        )

    def _parse_response_payload(self, response):
        try:
            return response.json()
        except ValueError:
            return {"raw": response.text}

    def _error_detail(self, response_payload, fallback_text):
        """
        JSON-2 respon els errors amb {name, message, arguments, context, debug}.
        Es deixa només el nom i el missatge: el traceback (debug) no s'ha de
        desar als registres ni mostrar-lo a l'usuari.
        """
        if self.is_json2 and isinstance(response_payload, dict):
            message = response_payload.get("message")
            name = response_payload.get("name")
            if message or name:
                return f"{name}: {message}" if name and message else (message or name)
        return fallback_text

    def _request(
        self,
        method,
        endpoint,
        *,
        payload=None,
        object_type="",
        object_id="",
        accept_statuses=None,
    ):
        """
        Request genèric (GET/POST).

        accept_statuses: codis HTTP tractats com a èxit (per defecte només 2xx via response.ok).
        Els lots retornen 202 (acceptat) o 200 (ja rebut); 422 rebutja el lot sencer.
        """
        if not self.base_url:
            raise OdooApiError("ODOO_BASE_URL no està configurat.")
        if not endpoint:
            raise OdooApiError("Endpoint Odoo no informat.")

        url = f"{self.base_url}{endpoint}"
        accept_statuses = set(accept_statuses or ())
        method = (method or "GET").upper()

        try:
            response = requests.request(
                method,
                url,
                json=payload if method != "GET" else None,
                headers=self._get_headers(),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            error_message = f"Error connectant amb Odoo: {exc}"
            self._log_request(
                method=method,
                endpoint=endpoint,
                request_payload=payload,
                success=False,
                error_message=error_message,
                object_type=object_type,
                object_id=object_id,
            )
            raise OdooApiError(error_message) from exc

        response_payload = self._parse_response_payload(response)
        is_accepted = response.ok or response.status_code in accept_statuses

        if not is_accepted:
            error_message = (
                f"Error resposta Odoo {response.status_code}: "
                f"{self._error_detail(response_payload, response.text)}"
            )
            self._log_request(
                method=method,
                endpoint=endpoint,
                request_payload=payload,
                response_payload=response_payload,
                status_code=response.status_code,
                success=False,
                error_message=error_message,
                object_type=object_type,
                object_id=object_id,
            )
            raise OdooApiError(error_message)

        self._log_request(
            method=method,
            endpoint=endpoint,
            request_payload=payload,
            response_payload=response_payload,
            status_code=response.status_code,
            success=True,
            object_type=object_type,
            object_id=object_id,
        )
        return {
            "status_code": response.status_code,
            "payload": response_payload,
        }

    def _post(self, endpoint, payload, *, object_type="", object_id="", accept_statuses=None):
        return self._request(
            "POST",
            endpoint,
            payload=payload,
            object_type=object_type,
            object_id=object_id,
            accept_statuses=accept_statuses,
        )

    def _get(self, endpoint, *, object_type="", object_id="", accept_statuses=None):
        return self._request(
            "GET",
            endpoint,
            object_type=object_type,
            object_id=object_id,
            accept_statuses=accept_statuses,
        )

    def _json2_find_existing(self, model: str, aqua_id: str, *, object_type: str):
        """
        Torna l'id d'Odoo del registre amb aquest x_aqua_id, o None.

        El create de JSON-2 sempre insereix: sense aquesta consulta, reenviar
        un document (timeout, lot repetit) el duplicaria.
        """
        if not aqua_id:
            return None
        result = self._post(
            f"/json/2/{model}/search",
            {"domain": [["x_aqua_id", "=", aqua_id]], "limit": 1},
            object_type=object_type,
            object_id=aqua_id,
        )
        ids = result["payload"]
        if isinstance(ids, list) and ids:
            return ids[0]
        return None

    def _push_document(self, payload: dict, *, endpoint: str, object_type: str):
        aqua_id = payload.get("aqua_id", "") if isinstance(payload, dict) else ""
        if self.is_json2:
            model = (
                JSON2_PAYMENT_MODEL
                if endpoint == JSON2_PAYMENT_ENDPOINT
                else JSON2_INVOICE_MODEL
            )
            existing_id = self._json2_find_existing(
                model, str(aqua_id or ""), object_type=object_type
            )
            if existing_id is not None:
                return [existing_id]
        body = wrap_json2_vals(payload) if self.is_json2 else payload
        result = self._post(
            endpoint,
            body,
            object_type=object_type,
            object_id=str(aqua_id or ""),
        )
        return result["payload"]

    def push_invoice(self, payload: dict):
        endpoint = JSON2_INVOICE_ENDPOINT if self.is_json2 else INVOICES_ENDPOINT
        return self._push_document(payload, endpoint=endpoint, object_type="invoice")

    def push_payment(self, payload: dict):
        endpoint = JSON2_PAYMENT_ENDPOINT if self.is_json2 else PAYMENTS_ENDPOINT
        return self._push_document(
            payload, endpoint=endpoint, object_type="payment_movement"
        )

    def push_batch(self, endpoint: str, batch_id: str, items: list, *, object_type=""):
        """
        Envia un lot.

        fastapi: { "batch_id", "items" } a l'endpoint del SendBatchType.
        Accepta 202 (nou) i 200 (ja rebut).

        json2: un POST create per ítem. No s'atura al primer error.
        Retorna un resultat final (summary + results) perquè el lot es tanqui
        sense webhook.
        """
        if self.is_json2:
            return self._push_batch_json2(
                batch_id, items, endpoint=endpoint, object_type=object_type
            )

        payload = {"batch_id": batch_id, "items": items}
        return self._post(
            endpoint,
            payload,
            object_type=object_type or "send_batch",
            object_id=batch_id,
            accept_statuses={200, 202},
        )

    @property
    def json2_chunk_size(self) -> int:
        try:
            size = int(getattr(settings, "ODOO_JSON2_BATCH_SIZE", 50))
        except (TypeError, ValueError):
            size = 50
        return max(size, 1)

    @staticmethod
    def _aqua_id_of(item) -> str:
        if isinstance(item, dict) and item.get("aqua_id") is not None:
            return str(item.get("aqua_id"))
        return ""

    def _json2_process_one(self, model, item, *, item_object_type) -> dict:
        """Un document sol: search per x_aqua_id i, si no hi és, create."""
        aqua_id = self._aqua_id_of(item)
        try:
            existing_id = self._json2_find_existing(
                model, aqua_id, object_type=item_object_type
            )
            if existing_id is not None:
                return {
                    "aqua_id": aqua_id,
                    "odoo_id": existing_id,
                    "status": "duplicate_ignored",
                    "message": None,
                }
            response = self._post(
                f"/json/2/{model}/create",
                wrap_json2_vals(item if isinstance(item, dict) else {}),
                object_type=item_object_type,
                object_id=aqua_id,
            )
            odoo_id = _odoo_id_from_create_response(response["payload"])
            if odoo_id is None:
                raise OdooApiError("Odoo no ha retornat l'ID del document creat.")
            return {
                "aqua_id": aqua_id,
                "odoo_id": odoo_id,
                "status": "ok",
                "message": None,
            }
        except OdooApiError as exc:
            return {
                "aqua_id": aqua_id,
                "odoo_id": None,
                "status": "error",
                "message": str(exc),
            }

    def _json2_existing_ids(self, model, aqua_ids, *, object_type) -> dict:
        """{x_aqua_id: id d'Odoo} dels que ja existeixen (una sola consulta)."""
        aqua_ids = [a for a in aqua_ids if a]
        if not aqua_ids:
            return {}
        result = self._post(
            f"/json/2/{model}/search_read",
            {"domain": [["x_aqua_id", "in", aqua_ids]], "fields": ["x_aqua_id"]},
            object_type=object_type,
            object_id=f"{len(aqua_ids)} documents",
        )
        rows = result["payload"]
        if not isinstance(rows, list):
            return {}
        return {
            str(row.get("x_aqua_id")): row.get("id")
            for row in rows
            if isinstance(row, dict) and row.get("id") is not None
        }

    def _json2_process_chunk(self, model, chunk, *, item_object_type) -> list:
        """
        Un grup de documents: una consulta d'existents i un sol create amb tots
        els nous. Cada crida d'Odoo és una transacció: si un document falla,
        el create del grup no desa res i es reenvia document a document, de
        manera que cada un té el seu resultat i el seu error.
        """
        if len(chunk) == 1:
            return [
                self._json2_process_one(
                    model, chunk[0], item_object_type=item_object_type
                )
            ]

        aqua_ids = [self._aqua_id_of(item) for item in chunk]
        try:
            existing = self._json2_existing_ids(
                model, aqua_ids, object_type=item_object_type
            )
        except OdooApiError:
            return [
                self._json2_process_one(model, item, item_object_type=item_object_type)
                for item in chunk
            ]

        rows = [None] * len(chunk)
        to_create = []
        seen = set()
        for index, (item, aqua_id) in enumerate(zip(chunk, aqua_ids)):
            if aqua_id and aqua_id in existing:
                rows[index] = {
                    "aqua_id": aqua_id,
                    "odoo_id": existing[aqua_id],
                    "status": "duplicate_ignored",
                    "message": None,
                }
            elif aqua_id and aqua_id in seen:
                rows[index] = {
                    "aqua_id": aqua_id,
                    "odoo_id": None,
                    "status": "error",
                    "message": "aqua_id repetit dins el mateix lot.",
                }
            else:
                if aqua_id:
                    seen.add(aqua_id)
                to_create.append(index)

        if to_create:
            vals_list = [
                wrap_json2_vals(chunk[i] if isinstance(chunk[i], dict) else {})[
                    "vals_list"
                ][0]
                for i in to_create
            ]
            created_ids = None
            try:
                response = self._post(
                    f"/json/2/{model}/create",
                    {"vals_list": vals_list},
                    object_type=item_object_type,
                    object_id=f"{len(vals_list)} documents",
                )
                payload = response["payload"]
                if isinstance(payload, list) and len(payload) == len(to_create):
                    created_ids = payload
            except OdooApiError:
                created_ids = None

            if created_ids is not None:
                for index, odoo_id in zip(to_create, created_ids):
                    rows[index] = {
                        "aqua_id": aqua_ids[index],
                        "odoo_id": odoo_id,
                        "status": "ok",
                        "message": None,
                    }
            else:
                # Un document ha fallat (o la resposta no quadra): un a un.
                for index in to_create:
                    rows[index] = self._json2_process_one(
                        model, chunk[index], item_object_type=item_object_type
                    )
        return rows

    def _push_batch_json2(self, batch_id, items, *, endpoint, object_type):
        if not self.api_key:
            raise OdooApiError(
                "ODOO_API_KEY no està configurat per al transport json2."
            )
        model = json2_model_for_batch(endpoint, object_type)
        item_object_type = (
            "payment_movement" if model == JSON2_PAYMENT_MODEL else "invoice"
        )
        size = self.json2_chunk_size
        results = []
        for start in range(0, len(items), size):
            results.extend(
                self._json2_process_chunk(
                    model,
                    items[start : start + size],
                    item_object_type=item_object_type,
                )
            )

        counts = {"ok": 0, "duplicate_ignored": 0, "error": 0}
        for row in results:
            counts[row["status"]] += 1

        now = timezone.now().isoformat()
        return {
            "status_code": 200,
            "payload": {
                "batch_id": batch_id,
                "type": "payments" if model == JSON2_PAYMENT_MODEL else "invoices",
                "status": "done",
                "received_at": now,
                "finished_at": now,
                "summary": {
                    "total": len(items),
                    "ok": counts["ok"],
                    "duplicate_ignored": counts["duplicate_ignored"],
                    "error": counts["error"],
                    "pending": 0,
                },
                "results": results,
            },
        }

    def get_batch_status(self, batch_id: str):
        """
        Consulta l'estat d'un lot a Odoo: GET /batch/{batch_id}.
        Retorna {status_code, payload} (mateix JSON que l'inbound final).

        json2 no té aquesta consulta: el resultat es tanca en enviar.
        """
        if self.is_json2:
            raise OdooApiError(
                "El transport json2 no consulta l'estat del lot a Odoo. "
                "El resultat queda tancat en enviar."
            )
        endpoint = f"/batch/{batch_id}"
        return self._get(
            endpoint,
            object_type="send_batch",
            object_id=batch_id,
        )
