# Aeropuerto Chacalluta: preparación de un vuelo

Todo el contrato (rutas, campos, puertos, capacidades) vive en `config.json`: **no lo edites**.

## Cómo se corre

    python3 iniciar.py     # levanta todo y lo reinicia si algo se cae
    python3 prueba.py      # verificador automático; escribe salida.txt

## Archivos que debes completar (busca `TODO`)

- `bloqueo.py`, `servicio.py` (los 3 servicios son el mismo programa)
- `orquestador.py`, `gateway.py`
- `balanceador.py` (módulo extra: Balanceador de carga con dos instancias del gateway)

Al terminar, **agrega al final de este README** los integrantes del grupo, el reparto de tareas y la comparación teórica pedida en el enunciado técnico.

Los demás archivos ya vienen resueltos y no se modifican (`mini.py`, `almacen.py`, `cfg.py`, `wscliente.py`, `pantalla.py`, `cliente.py`, `iniciar.py`, `prueba.py`).

## Servicios

| id | puerto | ruta base | BD | capacidad |
|---|---|---|---|---|
| puerta | 4101 | /puertas | sql | 3 |
| meson | 4102 | /mesones | kv | 4 |
| bus | 4103 | /buses | sql | 3 |

## Integrantes (Grupo A2, Sección A)

- César Jiménez
- Claudio Carvajal
- Bastián Sucso

## Reparto de tareas

| Integrante | Parte | Archivos y funciones |
|---|---|---|
| Bastián Sucso | 1. Servicios y concurrencia | `bloqueo.py` (`con_bloqueos`), `servicio.py` (`reservar`, `liberar`, `emitir`, `notificar`) |
| César Jiménez | 2. Orquestador y saga | `orquestador.py` (`registrar`, `difundir`, `al_conectar`, `llamar_paso`, `correr_saga`, `recuperar`) |
| Claudio Carvajal | 3. Gateway y balanceador | `gateway.py` (`clave_valida`, `cuerpo_valido`, `reenviar`), `balanceador.py` (`siguiente`, `reenviar`, `vigilar`) |

El WebSocket (`difundir` y `al_conectar`) quedó en `orquestador.py` junto con la bitácora, porque comparten el mismo
cerrojo (`CERROJO`) y el mismo número de secuencia. La prueba 01, la integración, la corrida final
(`salida.txt`, 20 de 20) y este README son responsabilidad de los tres.

### Decisiones principales

- **Servicios:** verificar y marcar el estado de la operación ocurre dentro del mismo bloqueo, así una petición
  duplicada no gasta cupo dos veces (idempotencia por `id_operacion`). `con_bloqueos` toma las claves ordenadas, así
  dos reservas cruzadas `[x,y]` y `[y,x]` no se interbloquean.
- **Orquestador:** cada evento se escribe en `datos/bitacora.log` con `flush` + `fsync` antes de seguir, con un `seq`
  creciente. Al reiniciar, `recuperar` relee la bitácora y retoma las sagas sin `fin`, sin repetir los pasos que ya
  quedaron `OK`.
- **Gateway:** revisa la clave `X-Clave` (401) y el cuerpo (400) antes de llegar al orquestador; si el orquestador no
  responde devuelve 502. Cada respuesta lleva el campo `instancia` para saber qué gateway atendió.
- **Balanceador:** reparte en round robin entre los gateways 4000 y 4010 saltándose los caídos. Si una instancia no
  responde se marca caída y la misma solicitud se reintenta en la otra (503 si no queda ninguna). Un hilo `vigilar`
  revisa `/salud` de las caídas cada 1 s y las reincorpora cuando contestan.

## Comparación teórica

### ¿Por qué una saga y no un commit en dos fases (2PC)?

Con 2PC un coordinador pregunta a todos los participantes si pueden confirmar y, si todos dicen que sí, confirma en
todos a la vez. Da atomicidad inmediata y aislamiento, pero tiene costos que no calzan con este sistema:

- **Bloquea:** entre la votación y la decisión cada participante deja sus recursos tomados. Si el coordinador o un
  servicio se cae en ese momento, los demás quedan esperando sin poder avanzar ni deshacer.
- **Exige que todas las bases hablen el mismo protocolo** y estén disponibles al mismo tiempo. Aquí cada servicio es
  dueño de su propio almacén (puerta y bus en SQLite, mesón en un clave-valor) y no comparten un gestor de
  transacciones.

Por eso usamos una **saga orquestada**: cada paso es una transacción local y corta en su propio servicio, y si algo
falla se ejecutan **compensaciones** en orden inverso (`desbloquear` devuelve el cupo). El paso 3 (`confirmar`) es el
**pivote**: después de él ya no se compensa, y el paso 4 (`notificar`) solo se reintenta. Como cualquier mensaje puede
repetirse (reintentos, recuperación), todas las acciones son idempotentes por `id_operacion`. Lo que se pierde frente a
2PC es el aislamiento: los estados intermedios se ven (por ejemplo, un cupo reservado que después se devuelve) y el
sistema llega a un estado correcto con **consistencia eventual**. Compensar tampoco es un ROLLBACK: la reserva sí
ocurrió y se deshace con una operación nueva.

### CAP: si se corta la red entre el orquestador y un servicio

Un corte de red entre el orquestador y un servicio es una **partición**, y el sistema elige **disponibilidad (AP)**:
no se queda esperando.

- Cada llamada tiene un timeout de 2 s. Si el servicio no contesta, el paso queda `SIN_RESPUESTA`. Antes del pivote
  la saga compensa lo ya hecho **y también ese paso**, porque no sabemos si alcanzó a reservar, y termina `COMPENSADA`.
- Las compensaciones se reintentan hasta 30 veces con 0,3 s de espera; como `desbloquear` es idempotente, repetirla no
  devuelve cupo de más. Si la reserva llega tarde, después de la compensación, el servicio la rechaza (`op_liberada`),
  así no quedan cupos colgados.
- Si el corte ocurre después del pivote, la operación ya está confirmada: `notificar` se reintenta hasta 5 veces y, si
  no se logra, la saga termina `COMPLETADA_SIN_NOTIFICAR`.
- Durante el corte el gateway y el orquestador siguen aceptando solicitudes y consultas (disponibilidad), pero puede
  haber **inconsistencia momentánea**: un servicio puede tener un cupo reservado de una saga que ya se da por
  compensada, hasta que la compensación logre llegar.
- Límite de nuestra implementación: si el corte dura más que los 30 reintentos de compensación, la saga se marca
  `COMPENSADA` igual y ese cupo podría quedar reservado en el servicio aislado.
