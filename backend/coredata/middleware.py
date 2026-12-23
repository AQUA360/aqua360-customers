from django.contrib.auth import SESSION_KEY, logout
from django.db import DatabaseError, connection
from django.http import JsonResponse


class LoginAccessSessionMiddleware:
    """Aplica els rangs del control d'accés també a la sessió de Django (admin i fitxers privats
    amb la cookie): un usuari controlat pels rangs que hi entra des de fora en perd la sessió.

    Els tokens de l'API ja es comproven a l'autenticació (coredata.authentication)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        session = getattr(request, "session", None)
        # Amb un token, la identitat de la petició és la del token (l'API només autentica per
        # token i els fitxers privats també el fan servir primer), que ja es comprova a
        # l'autenticació: la cookie de Django no compta i no es toca.
        uses_token = request.META.get("HTTP_AUTHORIZATION", "").startswith("Token ")
        if session is not None and not uses_token and session.get(SESSION_KEY):
            from coredata.models import LoginEvent
            from coredata.utils import login_access_service, login_event_service
            user = request.user
            if user.is_authenticated:
                try:
                    login_access_service.check_django_session(user, request)
                except login_access_service.LoginAccessDenied as denied:
                    login_event_service.record(
                        LoginEvent.EVENT_REQUEST, login_event_service.outcome_for_denied(denied.code),
                        request=request, user=user, channel=LoginEvent.CHANNEL_ADMIN, collapse=True,
                    )
                    logout(request)
                    return JsonResponse({"detail": "Access is not allowed from this network."}, status=403)
        return self.get_response(request)


class SetPostgresUserMiddleware:
    """
    Middleware to set PostgreSQL session variable with current user ID.
    Useful for:
    - PostgreSQL Row-Level Security (RLS) policies
    - Database-level audit triggers
    - Tracking user context in database functions
    """
    
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Set the user ID BEFORE processing the request
        if hasattr(request, 'user') and request.user is not None and request.user.is_authenticated:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('myapp.user_id', %s, false)",
                    [str(request.user.id)]
                )
        else:
            # Clear the config for unauthenticated users
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('myapp.user_id', '', false)"
                )
        
        try:
            return self.get_response(request)
        finally:
            # La variable és de sessió (els triggers d'auditoria la llegeixen a cada sentència,
            # i fora d'una transacció una variable local desapareixeria): s'esborra en acabar,
            # també si la vista falla, perquè una connexió reutilitzada no arrossegui l'usuari
            # d'aquesta petició a la següent.
            self._clear_user()

    @staticmethod
    def _clear_user():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('myapp.user_id', '', false)")
        except DatabaseError:
            # Connexió trencada o transacció avortada: el servidor la descarta igualment
            pass

