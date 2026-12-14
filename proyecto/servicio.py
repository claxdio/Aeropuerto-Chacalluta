"""Servicios de puerta, mesón y bus. Se ejecutan con python servicio.py 0, 1 o 2."""
import sys

from almacen import Almacen
from bloqueo import con_bloqueos
from cfg import CAMPO_OP, CAMPO_REC, CFG, ruta
from mini import App, error

I = int(sys.argv[1]) if len(sys.argv) > 1 else 0
S = CFG['servicios'][I]
app = App(S['id'])
almacen = Almacen(S['bd'], S['id'])


def reservar(op, recursos):
    ### NUEVO AGREGADO
    def ejecutar():
        registro = almacen.leer_op(op)
        if registro is None:
            cupos = {r: almacen.leer_cupo(r, S['capacidad']) for r in recursos}
            estado = 'RECHAZADO'
            if all(cupo > 0 for cupo in cupos.values()):
                for recurso, cupo in cupos.items():
                    almacen.guardar_cupo(recurso, cupo - 1)
                estado = 'RESERVADO'
            almacen.guardar_op(op, {'estado': estado, 'recursos': recursos})
        else:
            estado = registro['estado']

        if estado == 'RECHAZADO':
            return error(409, 'sin_cupo', 'No hay cupo para todos los recursos')
        if estado == 'LIBERADO':
            return error(409, 'op_liberada', 'La operación ya fue liberada')
        return 200, {'estado': estado}

    claves = ['op:' + op] + ['recurso:' + r for r in recursos]
    return con_bloqueos(claves, ejecutar)
    ### FIN NUEVO AGREGADO


def liberar(op, recursos):
    ### NUEVO AGREGADO
    def ejecutar():
        registro = almacen.leer_op(op)
        if registro is None:
            almacen.guardar_op(op, {'estado': 'LIBERADO', 'recursos': []})
        elif registro['estado'] in ('EMITIDO', 'NOTIFICADO'):
            return error(409, 'no_compensable', 'La operación ya fue confirmada o notificada')
        elif registro['estado'] == 'RESERVADO':
            reservados = registro['recursos']

            def devolver_cupos():
                for recurso in reservados:
                    cupo = almacen.leer_cupo(recurso, S['capacidad'])
                    almacen.guardar_cupo(recurso, cupo + 1)
                almacen.guardar_op(op, {'estado': 'LIBERADO', 'recursos': reservados})

            # La clave de operación va antes de las claves de recurso, igual que en reservar.
            con_bloqueos(['recurso:' + r for r in reservados], devolver_cupos)
        return 200, {'estado': 'LIBERADO'}

    return con_bloqueos(['op:' + op], ejecutar)
    ### FIN NUEVO AGREGADO


def emitir(op, recursos):
    ### NUEVO AGREGADO
    def ejecutar():
        registro = almacen.leer_op(op)
        if registro and registro['estado'] == 'LIBERADO':
            return error(409, 'op_liberada', 'La operación ya fue liberada')
        if not registro or registro['estado'] not in ('EMITIDO', 'NOTIFICADO'):
            guardados = registro['recursos'] if registro else recursos
            almacen.guardar_op(op, {'estado': 'EMITIDO', 'recursos': guardados})
        return 200, {'estado': 'EMITIDO'}

    return con_bloqueos(['op:' + op], ejecutar)
    ### FIN NUEVO AGREGADO


def notificar(op, recursos):
    ### NUEVO AGREGADO
    def ejecutar():
        registro = almacen.leer_op(op)
        if not registro or registro['estado'] != 'NOTIFICADO':
            guardados = registro['recursos'] if registro else recursos
            almacen.guardar_op(op, {'estado': 'NOTIFICADO', 'recursos': guardados})
        return 200, {'estado': 'NOTIFICADO'}

    return con_bloqueos(['op:' + op], ejecutar)
    ### FIN NUEVO AGREGADO


def _registrar(accion, funcion):
    @app.post(ruta(I, accion))
    def manejador(s):
        c = s.cuerpo if isinstance(s.cuerpo, dict) else {}
        op, recursos = c.get(CAMPO_OP), c.get(CAMPO_REC)
        if not isinstance(op, str) or not op:
            return error(400, 'falta_' + CAMPO_OP, 'falta el campo ' + CAMPO_OP)
        if accion == 'reservar' and (not isinstance(recursos, list) or not 1 <= len(recursos) <= 2
                                     or not all(isinstance(r, str) and r for r in recursos)
                                     or len(set(recursos)) != len(recursos)):
            return error(400, 'recursos_invalidos', CAMPO_REC + ' debe ser una lista de 1 o 2 nombres distintos')
        if not isinstance(recursos, list):
            recursos = []
        return funcion(op, recursos)


for _accion, _funcion in (('reservar', reservar), ('liberar', liberar), ('emitir', emitir), ('notificar', notificar)):
    _registrar(_accion, _funcion)


@app.get('/salud')
def salud(s):
    return 200, {'servicio': S['id'], 'ok': True}


@app.get('/estado')
def estado(s):
    return 200, dict(almacen.volcado(), servicio=S['id'], capacidad=S['capacidad'])


if __name__ == '__main__':
    app.ejecutar(S['puerto'])