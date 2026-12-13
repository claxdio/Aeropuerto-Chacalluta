"""El orquestador de la saga:   python3 orquestador.py
Recibe solicitudes (POST /sagas), ejecuta los pasos de CFG['pasos'] llamando a los servicios,
compensa si algo falla, guarda una bitacora en disco y avisa cada evento por WebSocket (/ws).

Reglas de la saga (iguales para todos los proyectos):
  * Cada llamada a un servicio usa el timeout CFG['timeout_paso'].  Resultado de una llamada:
      'OK' (codigo 200) | 'RECHAZO' (el servicio respondio otro codigo) | 'SIN_RESPUESTA' (timeout o caido)
  * Pasos 'reservar' (compensables): si fallan, se compensa lo ya hecho en orden inverso.
    Si fallo por SIN_RESPUESTA tambien se compensa ESE paso (no sabemos si alcanzo a ejecutarse).
  * Paso pivote ('emitir'): una sola llamada. Si falla, se compensan los pasos anteriores.
  * Ultimo paso ('notificar'): se reintenta hasta CFG['reintentos_final'] veces esperando
    CFG['espera_reintento'] segundos. Si no se logra, la saga termina COMPLETADA_SIN_NOTIFICAR.
  * Las compensaciones se reintentan (hasta CFG['reintentos_comp'] veces) hasta lograrlas.
  * Estado final:  COMPLETADA | COMPENSADA (fallo del paso 1 en adelante) | RECHAZADA (fallo del paso 0)
"""
import json
import os
import threading
import time

from cfg import CAMPO_OP, CAMPO_REC, CAMPO_SOL, CFG, DATOS, ruta, url
from mini import App, ServicioNoDisponible, error, llamar_servicio

app = App('orquestador')
RUTA_BIT = os.path.join(DATOS, 'bitacora.log')
SAGAS = {}            # id de operacion -> saga (diccionario, ver nueva_saga)
EVENTOS = []          # todos los eventos, en orden (cada uno lleva su 'seq')
SEQ = 0               # ultimo numero de secuencia usado
CERROJO = threading.RLock()   # protege SEQ, EVENTOS, la bitacora y los envios por WebSocket


def nueva_saga(op, solicitante, recursos):
    return {'op': op, 'solicitante': solicitante, 'recursos': recursos, 'estado': 'EN_CURSO',
            'fallo': None, 'incierto': False, 'motivo': None,
            'pasos': [{'nombre': p['nombre'], 'estado': 'PENDIENTE'} for p in CFG['pasos']]}


def resumen(s):
    return {'op': s['op'], 'estado': s['estado'], 'motivo': s['motivo'],
            'pasos': [{'nombre': p['nombre'], 'estado': p['estado']} for p in s['pasos']]}


def anotar(entrada):
    """Gancho: agrega datos a cada evento antes de escribirlo (lo usa el modulo extra)."""
    pass


def hablar(i, accion, cuerpo):
    """Hace la llamada HTTP al servicio i. Devuelve (codigo, datos). Lanza ServicioNoDisponible."""
    codigo, datos = llamar_servicio(url(i, ruta(i, accion)), 'POST', cuerpo, espera=CFG['timeout_paso'])
    return codigo, datos


# ------------------------------------------------------------------ bitacora y WebSocket
def registrar(evento):
    """Agrega un evento a la bitacora y lo difunde. evento es un dict con al menos 'tipo' y 'op'."""
    ### NUEVO AGREGADO
    global SEQ
    with CERROJO:
        SEQ += 1
        entrada = dict(evento, seq=SEQ, t=time.time())
        anotar(entrada)
        os.makedirs(DATOS, exist_ok=True)
        with open(RUTA_BIT, 'a', encoding='utf-8') as f:
            f.write(json.dumps(entrada, ensure_ascii=False) + '\n')
            f.flush()
            os.fsync(f.fileno())
        EVENTOS.append(entrada)
        difundir(entrada)
        return entrada
    # FIN NUEVO AGREGADO


def difundir(entrada):
    """Manda el evento a todas las pantallas conectadas por WebSocket."""
    ### NUEVO AGREGADO
    for conexion in app.conexiones():
        conexion.enviar(entrada)
    # FIN NUEVO AGREGADO


def al_conectar(conexion):
    """Se llama cuando una pantalla se conecta a /ws.  conexion.consulta trae lo que vaya despues del ?"""
    ### NUEVO AGREGADO
    with CERROJO:
        conexion.enviar({
            'tipo': 'estado',
            'seq': SEQ,
            'sagas': [resumen(s) for s in SAGAS.values()]
        })
        desde_raw = conexion.consulta.get('desde')
        if desde_raw is not None:
            try:
                desde = int(desde_raw)
            except ValueError:
                desde = 0
            for ev in EVENTOS:
                if ev['seq'] > desde:
                    conexion.enviar(ev)
    # FIN NUEVO AGREGADO


# ------------------------------------------------------------------ la saga
def llamar_paso(s, n, accion):
    """Ejecuta la accion ('reservar', 'liberar', 'emitir' o 'notificar') del paso n de la saga s.
    Devuelve 'OK', 'RECHAZO' o 'SIN_RESPUESTA' segun las reglas de arriba."""
    ### NUEVO AGREGADO
    servicio_idx = CFG['pasos'][n]['servicio']
    cuerpo = {
        CAMPO_OP: s['op'],
        CAMPO_REC: [s['recursos'][min(n, 2)]]
    }
    try:
        codigo, _ = hablar(servicio_idx, accion, cuerpo)
        return 'OK' if codigo == 200 else 'RECHAZO'
    except ServicioNoDisponible:
        return 'SIN_RESPUESTA'
    # FIN NUEVO AGREGADO


def correr_saga(s):
    """Lleva la saga hasta un estado final. Tambien sirve para RETOMAR una saga a medias (ver recuperar):
    no repitas los pasos que ya estan OK, y si ya hay un fallo registrado (s['fallo']) sigue con la compensacion."""
    ### NUEVO AGREGADO
    pasos_cfg = CFG['pasos']

    # FASE 1: ejecucion hacia adelante (solo si s['fallo'] es None)
    if s['fallo'] is None:
        for n, p_cfg in enumerate(pasos_cfg):
            if s['pasos'][n]['estado'] == 'OK':
                continue

            es_reintentable = bool(p_cfg.get('reintentable'))
            max_intentos = CFG['reintentos_final'] if es_reintentable else 1
            resultado = 'SIN_RESPUESTA'

            for intento in range(max_intentos):
                registrar({
                    'tipo': 'paso_intento',
                    'op': s['op'],
                    'paso': n,
                    'nombre': p_cfg['nombre'],
                    'intento': intento + 1
                })
                resultado = llamar_paso(s, n, p_cfg['accion'])
                if resultado == 'OK':
                    break
                if es_reintentable and intento + 1 < max_intentos:
                    time.sleep(CFG['espera_reintento'])

            if resultado == 'OK':
                with CERROJO:
                    s['pasos'][n]['estado'] = 'OK'
                registrar({
                    'tipo': 'paso_ok',
                    'op': s['op'],
                    'paso': n,
                    'nombre': p_cfg['nombre']
                })
            elif es_reintentable:
                with CERROJO:
                    s['pasos'][n]['estado'] = 'FALLO'
                    s['motivo'] = resultado
                    s['estado'] = 'COMPLETADA_SIN_NOTIFICAR'
                registrar({
                    'tipo': 'fin',
                    'op': s['op'],
                    'estado': 'COMPLETADA_SIN_NOTIFICAR'
                })
                return
            else:
                incierto = (resultado == 'SIN_RESPUESTA')
                with CERROJO:
                    s['pasos'][n]['estado'] = 'FALLO'
                    s['fallo'] = n
                    s['incierto'] = incierto
                    s['motivo'] = resultado
                registrar({
                    'tipo': 'paso_fallo',
                    'op': s['op'],
                    'paso': n,
                    'nombre': p_cfg['nombre'],
                    'motivo': resultado,
                    'incierto': incierto
                })
                break
        else:
            with CERROJO:
                s['estado'] = 'COMPLETADA'
            registrar({
                'tipo': 'fin',
                'op': s['op'],
                'estado': 'COMPLETADA'
            })
            return

    # FASE 2: compensacion en orden inverso
    paso_fallo = s['fallo']
    for n in range(paso_fallo, -1, -1):
        p_cfg = pasos_cfg[n]
        accion_comp = p_cfg.get('compensa')
        if not accion_comp:
            continue

        estado_paso = s['pasos'][n]['estado']
        debe_compensar = (estado_paso == 'OK') or (n == paso_fallo and s['incierto'])
        if not debe_compensar:
            continue

        for _ in range(CFG['reintentos_comp']):
            if llamar_paso(s, n, accion_comp) == 'OK':
                with CERROJO:
                    s['pasos'][n]['estado'] = 'COMPENSADO'
                registrar({
                    'tipo': 'comp_ok',
                    'op': s['op'],
                    'paso': n,
                    'nombre': p_cfg['nombre']
                })
                break
            time.sleep(CFG['espera_reintento'])

    estado_final = 'RECHAZADA' if paso_fallo == 0 else 'COMPENSADA'
    with CERROJO:
        s['estado'] = estado_final
    registrar({
        'tipo': 'fin',
        'op': s['op'],
        'estado': estado_final
    })
    # FIN NUEVO AGREGADO


def recuperar():
    """Se llama al arrancar. Lee la bitacora (si existe), reconstruye SAGAS, SEQ y EVENTOS, y vuelve a
    lanzar (en hilos) las sagas que quedaron a medias."""
    ### NUEVO AGREGADO
    global SEQ
    if not os.path.exists(RUTA_BIT):
        return

    with CERROJO:
        with open(RUTA_BIT, 'r', encoding='utf-8') as f:
            for linea in f:
                linea = linea.strip()
                if not linea:
                    continue
                try:
                    ev = json.loads(linea)
                except ValueError:
                    continue

                EVENTOS.append(ev)
                if ev.get('seq', 0) > SEQ:
                    SEQ = ev['seq']

                tipo = ev.get('tipo')
                op = ev.get('op')
                if tipo == 'inicio':
                    SAGAS[op] = nueva_saga(op, ev['solicitante'], ev['recursos'])
                elif op in SAGAS:
                    s = SAGAS[op]
                    if tipo == 'paso_ok':
                        s['pasos'][ev['paso']]['estado'] = 'OK'
                    elif tipo == 'paso_fallo':
                        n = ev['paso']
                        s['pasos'][n]['estado'] = 'FALLO'
                        s['fallo'] = n
                        s['incierto'] = ev.get('incierto', False)
                        s['motivo'] = ev.get('motivo')
                    elif tipo == 'comp_ok':
                        s['pasos'][ev['paso']]['estado'] = 'COMPENSADO'
                    elif tipo == 'fin':
                        s['estado'] = ev['estado']

        pendientes = [s for s in SAGAS.values() if s['estado'] == 'EN_CURSO']

    for s in pendientes:
        threading.Thread(target=correr_saga, args=(s,), daemon=True).start()
    # FIN NUEVO AGREGADO


# ------------------------------------------------------------------ lo de abajo ya viene resuelto
@app.get('/salud')
def salud(s):
    return 200, {'servicio': 'orquestador', 'ok': True, 'sagas': len(SAGAS)}


@app.post('/sagas')
def crear(s):
    c = s.cuerpo or {}
    op, sol, rec = c.get(CAMPO_OP), c.get(CAMPO_SOL), c.get(CAMPO_REC)
    if not (isinstance(op, str) and op and isinstance(sol, str) and sol and isinstance(rec, list)
            and len(rec) == 3 and all(isinstance(r, str) and r for r in rec)):
        return error(400, 'solicitud_invalida', 'se necesita %s, %s y %s (lista de 3)' % (CAMPO_OP, CAMPO_SOL, CAMPO_REC))
    with CERROJO:
        if op in SAGAS:                                 # mismo id: es la misma solicitud, no se repite
            return 200, resumen(SAGAS[op])
        saga = nueva_saga(op, sol, rec)
        SAGAS[op] = saga
        registrar({'tipo': 'inicio', 'op': op, 'solicitante': sol, 'recursos': rec})
    threading.Thread(target=correr_saga, args=(saga,), daemon=True).start()
    return 202, resumen(saga)


@app.get('/sagas/<op>')
def ver(s):
    saga = SAGAS.get(s.parametros['op'])
    return (200, resumen(saga)) if saga else error(404, 'saga_no_existe', 'no existe esa operacion')


@app.get('/sagas')
def listar(s):
    return 200, [resumen(x) for x in SAGAS.values()]


app.websocket('/ws', al_conectar)


if __name__ == '__main__':
    try:
        recuperar()
    except NotImplementedError:
        print('AVISO: recuperar() todavia no esta implementada; el orquestador arranca sin recuperar la bitacora', flush=True)
    app.ejecutar(CFG['puertos']['orquestador'])