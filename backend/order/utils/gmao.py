from django.conf import settings


def gmao_enabled():
    """Hi ha un GMAO connectat, sigui per RabbitMQ o per l'API HTTP (/gmao/v1/)."""
    return settings.RABBITMQ_ENABLED or settings.GMAO_HTTP_ENABLED
