"""Bloqueo por clave para coordinar operaciones concurrentes."""
import threading
from contextlib import ExitStack

### NUEVO AGREGADO
_candados = {}
_maestro = threading.Lock()


def _candado(clave):
    with _maestro:
        if clave not in _candados:
            _candados[clave] = threading.Lock()
        return _candados[clave]


def con_bloqueos(claves, funcion):
    """Ejecuta la función con todas sus claves bloqueadas en un orden fijo."""
    with ExitStack() as bloqueos:
        for clave in sorted(set(claves)):
            bloqueos.enter_context(_candado(clave))
        return funcion()
### FIN NUEVO AGREGADO