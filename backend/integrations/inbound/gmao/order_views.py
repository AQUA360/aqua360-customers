"""API HTTP per a un GMAO que no parla RabbitMQ.

Entrada: les mateixes accions que consumeix `run_gmao_consumer`, amb els mateixos
handlers d'`order.services.consumer`. Sortida: els esdeveniments que amb RabbitMQ es
publiquen a la cua, aquí es recullen i es confirmen. Contracte per al proveïdor:
docs/integrations/gmao/http-api.md
"""
import logging
import uuid

from django.conf import settings
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from coredata.authentication import ExpiringTokenAuthentication
from integrations.models import GmaoOutboundEvent
from order.models import Order
from order.utils.upload_rules import valid_username

from .permissions import IsGMAOUser

logger = logging.getLogger(__name__)

# El mateix límit que té un missatge de RabbitMQ
MAX_BODY_BYTES = 1024 * 1024
MAX_TOKEN_LENGTH = 255


def _consumer():
    # Import diferit: el consumer consulta ConfigProject en importar-se, i aquest mòdul
    # es carrega amb les URLs, també quan la BD encara no té taules (CI, primer migrate).
    from order.services import consumer

    return consumer


def _error(code, message, http_status):
    return Response({"error": message, "code": code}, status=http_status)


class _GMAOHttpView(APIView):
    authentication_classes = [ExpiringTokenAuthentication]
    permission_classes = [IsGMAOUser]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        # Després d'autenticar: sense credencials no es revela si l'API està activada
        if not settings.GMAO_HTTP_ENABLED:
            raise NotFound()


class _GMAOActionView(_GMAOHttpView):
    handler_name = None
    requires_existing_order = True
    success_status = status.HTTP_200_OK

    def validate(self, payload):
        """Missatge d'error si el cos no és vàlid, o None."""
        return None

    def post(self, request):
        if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_BODY_BYTES:
            return _error("payload_too_large", "Body exceeds 1 MB", 413)

        payload = request.data
        if not isinstance(payload, dict):
            return _error("invalid_payload", "Body must be a JSON object", 400)

        token = payload.get("order_token")
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
            return _error("invalid_payload", "order_token is required (string, max 255)", 400)

        message = self.validate(payload)
        if message:
            return _error("invalid_payload", message, 400)

        if self.requires_existing_order and not Order.objects.filter(token=token).exists():
            return _error("order_not_found", "Order not found", 404)

        try:
            result = getattr(_consumer(), self.handler_name)(dict(payload))
        except ValueError:
            # El handler ja registra la causa; no es retorna perquè pot portar detalls interns
            return _error("processing_failed", "The request could not be processed", 422)

        http_status = self.success_status
        if result.get("idempotent"):
            http_status = status.HTTP_200_OK
        return Response(result, status=http_status)


class GMAOOrderCreateView(_GMAOActionView):
    """POST /gmao/v1/orders/ — equivalent al missatge `order.created`."""

    handler_name = "handle_order_created"
    requires_existing_order = False
    success_status = status.HTTP_201_CREATED


class GMAOOrderStatusView(_GMAOActionView):
    """POST /gmao/v1/orders/status/ — equivalent al missatge `order.status.changed`."""

    handler_name = "handle_order_status_change"

    def validate(self, payload):
        value = payload.get("status_token")
        if not isinstance(value, str) or not value or len(value) > MAX_TOKEN_LENGTH:
            return "status_token is required (string, max 255)"
        if not isinstance(payload.get("reports", []), list):
            return "reports must be a list"
        return None


class GMAOObservationCreateView(_GMAOActionView):
    """POST /gmao/v1/orders/observations/ — equivalent al missatge `observation.created`."""

    handler_name = "handle_observation_created"
    success_status = status.HTTP_201_CREATED

    def validate(self, payload):
        if not valid_username(payload.get("username")):
            return "username is required (letters, digits and _ . @ + -, max 100)"
        message = payload.get("message")
        if not isinstance(message, str) or not message.strip():
            return "message is required (non-empty string)"
        return None


class GMAOEventListView(_GMAOHttpView):
    """GET /gmao/v1/events/?limit=<n> — esdeveniments pendents, del més antic al més nou."""

    default_limit = 100
    max_limit = 500

    def get(self, request):
        try:
            limit = int(request.query_params.get("limit", self.default_limit))
        except ValueError:
            return _error("invalid_limit", "limit must be an integer", 400)
        if not 1 <= limit <= self.max_limit:
            return _error("invalid_limit", f"limit must be between 1 and {self.max_limit}", 400)

        pending = GmaoOutboundEvent.objects.order_by("id")
        return Response({
            "pending": pending.count(),
            "results": [
                {
                    "event_id": str(event.event_id),
                    "key": event.key,
                    "created_at": event.created_at,
                    "payload": event.payload,
                }
                for event in pending[:limit]
            ],
        })


class GMAOEventAckView(_GMAOHttpView):
    """POST /gmao/v1/events/ack/ {"event_ids": [...]} — esborra els esdeveniments rebuts."""

    max_ids = 500

    def post(self, request):
        ids = request.data.get("event_ids") if isinstance(request.data, dict) else None
        if not isinstance(ids, list) or not 1 <= len(ids) <= self.max_ids:
            return _error("invalid_payload", f"event_ids must be a list of 1 to {self.max_ids} ids", 400)
        try:
            parsed = {uuid.UUID(value) for value in ids}
        except (ValueError, TypeError, AttributeError):
            return _error("invalid_payload", "event_ids must contain valid UUIDs", 400)

        acknowledged, _ = GmaoOutboundEvent.objects.filter(event_id__in=parsed).delete()
        return Response({"acknowledged": acknowledged})
