"""Receptors de senyals que es poden apagar només al context (petició o tasca) actual.

Els receptors estan sempre connectats: disconnect/connect és global al procés i
apagava els automatismes de les peticions dels altres fils.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

_muted = ContextVar('muted_receivers', default=frozenset())
_registry = {}


def mutable_receiver(func):
    """Posa la guarda a un receptor. Va a dins de @receiver, perquè Django connecti l'embolcall."""
    name = func.__name__
    if _registry.setdefault(name, func) is not func:
        raise ValueError(f"Ja hi ha un receptor registrat amb el nom '{name}'")

    @wraps(func)
    def wrapper(*args, **kwargs):
        if name in _muted.get():
            return None
        return func(*args, **kwargs)

    return wrapper


def _validated(names):
    unknown = sorted(set(names) - _registry.keys())
    if unknown:
        raise ValueError(f"Receptors desconeguts: {', '.join(unknown)}")
    return frozenset(names)


def mute(names):
    """Apaga sense token. Preferiu muted_receivers(), que restaura l'estat anterior."""
    _muted.set(_muted.get() | _validated(names))


def unmute(names):
    _muted.set(_muted.get() - _validated(names))


@contextmanager
def muted_receivers(*names):
    """Apaga els receptors indicats dins del bloc i en sortir restaura l'estat d'abans."""
    token = _muted.set(_muted.get() | _validated(names))
    try:
        yield
    finally:
        _muted.reset(token)


def is_receiver_muted(name):
    return name in _muted.get()
