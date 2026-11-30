"""
Bloqueig per usuari del login de la LecturApp, amb django-axes.

El login dels operaris no passa per `django.contrib.auth.authenticate`, i per això axes no el
veu sol: aquí es consulta i es registra a mà, amb la mateixa configuració que el login de l'API
(AXES_FAILURE_LIMIT intents fallits i AXES_COOLOFF_TIME de bloqueig). El nom d'usuari porta un
prefix perquè un operari i un usuari del backoffice amb el mateix nom no comparteixin bloqueig.

El bloqueig només impedeix iniciar sessió: les sessions obertes (tokens) no es tanquen, de manera
que qui provi contrasenyes amb el nom d'un operari no el treu de l'app.
"""
from axes.handlers.proxy import AxesProxyHandler
from axes.utils import reset as axes_reset

AXES_USERNAME_PREFIX = 'lecturapp:'


def axes_username(username):
    return f'{AXES_USERNAME_PREFIX}{username or ""}'


def _credentials(username):
    return {'username': axes_username(username)}


def is_login_allowed(request, username):
    """False si l'operari està bloquejat per massa intents fallits. `request` és el HttpRequest."""
    return AxesProxyHandler.is_allowed(request, _credentials(username))


def register_failed_login(request, username, sender=None):
    """Compta un intent fallit (també d'usuaris inexistents, per no revelar quins existeixen)."""
    AxesProxyHandler.user_login_failed(sender, _credentials(username), request=request)
    # En arribar al límit, axes marca la petició (axes_locked_out) i el seu middleware en
    # substitueix la resposta per una de bloqueig en text pla. Aquesta petició respon el 401
    # de la vista, com el login de l'API; el bloqueig (429 en JSON) s'aplica des del següent intent.
    request.axes_locked_out = False


def reset_login_failures(username):
    """Esborra els intents fallits de l'operari (login correcte o contrasenya nova)."""
    if username:
        axes_reset(username=axes_username(username))
