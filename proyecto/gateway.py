"""El gateway: la unica puerta de entrada.   python3 gateway.py [puerto]
  POST /solicitudes           (requiere el encabezado X-Clave)  -> reenvia a POST /sagas del orquestador
  GET  /solicitudes/<op>      (requiere X-Clave)                -> reenvia a GET  /sagas/<op>"""
import sys
import uuid

from cfg import CAMPO_OP, CAMPO_REC, CAMPO_SOL, CFG, URL_ORQUESTADOR
from mini import App, ServicioNoDisponible, error, llamar_servicio

PUERTO = int(sys.argv[1]) if len(sys.argv) > 1 else CFG['puertos']['gateway']
app = App('gateway:%d' % PUERTO)


def clave_valida(solicitud):
    """True si la solicitud trae el encabezado X-Clave igual a CFG['clave']."""
    # Los encabezados llegan en solicitud.encabezados con los nombres en minuscula: 'x-clave'.
    # NUEVO AGREGADO
    return solicitud.encabezados.get('x-clave') == CFG['clave']   # sin clave o clave mala: 401


def cuerpo_valido(cuerpo):
    """True si el cuerpo es un dict con CAMPO_SOL (texto no vacio) y CAMPO_REC (lista de EXACTAMENTE 3
    textos no vacios).  CAMPO_OP es opcional: si viene debe ser texto no vacio."""
    # Revisa cada condicion; devuelve False si alguna falla.
    # NUEVO AGREGADO
    if not isinstance(cuerpo, dict):
        return False
    solicitante = cuerpo.get(CAMPO_SOL)
    if not isinstance(solicitante, str) or not solicitante:
        return False
    recursos = cuerpo.get(CAMPO_REC)
    if not isinstance(recursos, list) or len(recursos) != 3:
        return False
    for r in recursos:
        if not isinstance(r, str) or not r:
            return False
    if CAMPO_OP in cuerpo:                      # opcional, pero si viene debe ser valido
        op = cuerpo[CAMPO_OP]
        if not isinstance(op, str) or not op:
            return False
    return True


def reenviar(metodo, ruta, cuerpo=None):
    """Llama al orquestador y devuelve (codigo, cuerpo). Si el orquestador no responde: 502."""
    # Usa llamar_servicio(URL_ORQUESTADOR + ruta, metodo, cuerpo). Si lanza ServicioNoDisponible
    # responde error(502, 'orquestador_no_disponible', ...). Agrega a la respuesta (si es dict)
    # el campo 'instancia' con PUERTO (asi se ve cual gateway atendio).
    # NUEVO AGREGADO
    try:
        codigo, datos = llamar_servicio(URL_ORQUESTADOR + ruta, metodo, cuerpo)
    except ServicioNoDisponible:
        return error(502, 'orquestador_no_disponible', 'el orquestador no responde')
    if isinstance(datos, dict):
        datos['instancia'] = PUERTO             # para saber que gateway atendio (balanceador)
    return codigo, datos


# ------------------------------------------------------------------ lo de abajo ya viene resuelto
@app.get('/salud')
def salud(s):
    return 200, {'servicio': 'gateway', 'instancia': PUERTO, 'ok': True}


@app.post('/solicitudes')
def crear(s):
    if not clave_valida(s):
        return error(401, 'clave_invalida', 'falta o es incorrecto el encabezado X-Clave')
    if not cuerpo_valido(s.cuerpo):
        return error(400, 'solicitud_invalida', 'se necesita %s y %s (lista de 3)' % (CAMPO_SOL, CAMPO_REC))
    cuerpo = dict(s.cuerpo)
    cuerpo.setdefault(CAMPO_OP, 'op-' + uuid.uuid4().hex[:10])
    return reenviar('POST', '/sagas', cuerpo)


@app.get('/solicitudes/<op>')
def ver(s):
    if not clave_valida(s):
        return error(401, 'clave_invalida', 'falta o es incorrecto el encabezado X-Clave')
    return reenviar('GET', '/sagas/' + s.parametros['op'])


if __name__ == '__main__':
    app.ejecutar(PUERTO)
