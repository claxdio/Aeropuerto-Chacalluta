"""Balanceador de carga (Clase 6):   python3 balanceador.py
Reparte las solicitudes entre las dos instancias del gateway (round robin) y, si una se cae,
sigue con la otra. Cuando la instancia vuelve, la reincorpora.
  POST /solicitudes, GET /solicitudes/<op>  -> reenviados a una instancia
  GET  /instancias                          -> [{'url': ..., 'activa': true/false}, ...]"""
import threading
import time

from cfg import CFG
from mini import App, ServicioNoDisponible, error, llamar_servicio

app = App('balanceador')
INSTANCIAS = ['http://127.0.0.1:%d' % CFG['puertos'][k] for k in ('gateway', 'gateway2')]
ACTIVA = {u: True for u in INSTANCIAS}
_m = threading.Lock()
_turno = [0]


def siguiente():
    """Devuelve la URL de la proxima instancia ACTIVA en orden round robin, o None si no hay ninguna."""
    # Dentro de _m: desde _turno[0] busca la proxima url de INSTANCIAS con ACTIVA[url] verdadera;
    # avanza _turno[0] a la posicion siguiente a la elegida y devuelve la url. Si ninguna esta activa, None.
    # NUEVO AGREGADO
    with _m:
        n = len(INSTANCIAS)
        for k in range(n):
            pos = (_turno[0] + k) % n
            u = INSTANCIAS[pos]
            if ACTIVA[u]:                       # round robin: se salta las instancias caidas
                _turno[0] = (pos + 1) % n
                return u
        return None


def reenviar(metodo, ruta, cuerpo, clave):
    """Manda la solicitud a una instancia (llamar_servicio con el encabezado X-Clave). Si la instancia no responde
    (ServicioNoDisponible) la marca inactiva y prueba con la siguiente. Si ninguna responde: error 503."""
    # Repite hasta len(INSTANCIAS) veces: u = siguiente(); si es None sal del ciclo; intenta
    # llamar_servicio(u + ruta, metodo, cuerpo, 8, {'X-Clave': clave}) y devuelve (codigo, datos);
    # ante ServicioNoDisponible pon ACTIVA[u] = False (con _m) y sigue. Al final devuelve error(503, 'sin_instancias', ...).
    # NUEVO AGREGADO
    for _ in range(len(INSTANCIAS)):
        u = siguiente()
        if u is None:
            break
        try:
            return llamar_servicio(u + ruta, metodo, cuerpo, 8, {'X-Clave': clave})
        except ServicioNoDisponible:
            with _m:
                ACTIVA[u] = False               # no respondio: se saca del reparto
            print('[BAL] %s no responde, se marca caida' % u, flush=True)
    return error(503, 'sin_instancias', 'ninguna instancia del gateway responde')


def vigilar():
    """Hilo de fondo: cada 1 s revisa las instancias INACTIVAS (GET /salud) y reactiva las que responden 200."""
    # Ciclo infinito: para cada url inactiva intenta llamar_servicio(u + '/salud', 'GET', None, 1);
    # si devuelve 200 pon ACTIVA[u] = True (con _m); ServicioNoDisponible se ignora. Luego time.sleep(1).
    # NUEVO AGREGADO
    while True:
        with _m:
            caidas = [u for u in INSTANCIAS if not ACTIVA[u]]
        for u in caidas:                        # health check solo a las caidas
            try:
                codigo, _ = llamar_servicio(u + '/salud', 'GET', None, 1)
            except ServicioNoDisponible:
                continue                        # sigue caida, se prueba en la proxima vuelta
            if codigo == 200:
                with _m:
                    ACTIVA[u] = True            # volvio: se reincorpora al round robin
                print('[BAL] %s volvio, se reincorpora' % u, flush=True)
        time.sleep(1)


# ------------------------------------------------------------------ lo de abajo ya viene resuelto
@app.get('/salud')
def salud(s):
    return 200, {'servicio': 'balanceador', 'ok': True}


@app.get('/instancias')
def instancias(s):
    with _m:
        return 200, [{'url': u, 'activa': ACTIVA[u]} for u in INSTANCIAS]


@app.post('/solicitudes')
def crear(s):
    return reenviar('POST', '/solicitudes', s.cuerpo, s.encabezados.get('x-clave', ''))


@app.get('/solicitudes/<op>')
def ver(s):
    return reenviar('GET', '/solicitudes/' + s.parametros['op'], None, s.encabezados.get('x-clave', ''))


if __name__ == '__main__':
    threading.Thread(target=vigilar, daemon=True).start()
    app.ejecutar(CFG['puertos']['balanceador'])
