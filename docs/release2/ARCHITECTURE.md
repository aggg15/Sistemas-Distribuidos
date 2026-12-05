# Release 2 · Arquitectura y decisiones técnicas

Documento de diseño previo a la implementación. Lo que aquí aparece como
contrato (mensajes, endpoints, esquema) es la **propuesta de partida** de cada
Issue: si al implementarlo cambia algo, se actualiza este documento en el mismo
Pull Request. La documentación de Release 1 (`docs/DISENO.md`,
`docs/COMUNICACIONES.md`, `docs/PERSISTENCIA.md`, `docs/DESPLIEGUE_AWS.md`) no
se modifica: describe el sistema base.

## 1. Arquitectura actual (Release 1, commit `07a4dbd`)

| Componente | Código | Responsabilidad | Comunicaciones |
|---|---|---|---|
| WM_Central | `WM_Central/WM_Central.py` | Servidor TCP concurrente de Monitores, consumidor/productor Kafka, estado en memoria (`RegistroConexiones`), SQLite. | Sockets TCP :9999 (Monitor), Kafka, SQLite. |
| Gestor de riegos | `WM_Central/gestor_riegos.py` | Ciclo de riego: solicitud → reserva → `INICIAR_RIEGO` → telemetría → resumen; cortes por fuga, bloqueo, desconexión; `ESTADO_RED` cada 2 s. | Kafka (vía función `publicar`). |
| Panel web | `WM_Central/panel_web.py`, `panel/index.html` | `GET /`, `GET /api/estado`, `POST /api/orden` (INICIAR/BLOQUEAR/ACTIVAR), sin autenticación. | HTTP :8080 (stdlib `http.server`). |
| Panel remoto | `WM_Central/panel_remoto.py` | Sirve el panel desde otra máquina (ECS) y reenvía las dos rutas a CENTRAL. | HTTP. |
| Monitor | `WM_WS/WM_WS_M.py` | `REGISTRO#id#ubicacion`, `PING` cada 2 s, `AVERIA`/`RESUELTA`; servidor del Engine (`ID`, `CHECK` cada 1 s). Sin menú. | Sockets con CENTRAL y con el Engine. |
| Engine | `WM_WS/WM_WS_E.py` | Electroválvula y caudalímetro simulados, menú, persistencia local del riego, reenvío de pendientes. | Socket con Monitor, Kafka. |
| Operario | `WM_FO/WM_FO.py` | Solicitudes manuales o desde fichero, notificaciones y estado de la red. | Kafka. |
| Común | `common/` | Protocolo `<STX>DATA<ETX><LRC>` con ACK/NACK/ENQ/EOT (`protocolo.py`), Kafka JSON (`kafka_utils.py`), SQLite (`base_datos.py`), consola, validaciones, latido. | — |
| Persistencia | `common/base_datos.py` | Tablas `operarios`, `estaciones`, `riegos`; WAL; conexión por operación. Altas con `scripts/gestionar_bd.py`. | Fichero `data/wm.db`. |
| Despliegue | `Dockerfile`, `docker-compose.yml`, `deploy/arrancar_aws.sh`, `.github/workflows/deploy.yml` | Imagen única; CENTRAL + Kafka 3.9.1 (KRaft) en EC2; CI que construye y publica en Docker Hub (sin ejecutar pruebas). | — |

Topics: `wm.peticiones` (FO/Engine → CENTRAL), `wm.ordenes` (CENTRAL → Engine),
`wm.eventos_ws` (Engine → CENTRAL), `wm.notificaciones` (CENTRAL → FO),
`wm.estado_red` (CENTRAL → FO y Engine, latido).

Seguridad actual: ninguna. Sockets, Kafka y HTTP en claro; el panel acepta
órdenes de cualquiera; no hay credenciales ni cifrado.

## 2. Arquitectura objetivo (Release 2)

| Componente | Ubicación (p. 9) | Tecnología | Puerto | Estado |
|---|---|---|---|---|
| WM_Central + API_Central | Cloud (AWS EC2) | Python, mismo proceso | 9999 (sockets TLS), 8080 (REST) | Se amplía |
| WM_Registry | Cloud | **Node.js + Express** (`https`, `node:sqlite`) | 8443 (HTTPS) | Implementado ([#3](https://github.com/aggg15/Sistemas-Distribuidos/issues/3)) |
| Front | Cloud | **Node.js + Express** (estático + proxy de solo consulta a API_Central) | 8000 | Implementado ([#22](https://github.com/aggg15/Sistemas-Distribuidos/issues/22)); dashboard completo en [#23](https://github.com/aggg15/Sistemas-Distribuidos/issues/23) |
| Kafka | Cloud | apache/kafka 3.9.1 | 9092 | Sin cambios (seguridad nativa opcional) |
| SQLite | Cloud (volumen `wm-datos`) | `sqlite3` (CENTRAL) y `node:sqlite` (Registry) | — | Esquema ampliado; compartido por CENTRAL y Registry. Lo define `common/base_datos.py` |
| WM_FO (varios) | PC laboratorio 1 | Python | — | Sin cambios funcionales |
| WM_W | PC laboratorio 1 | Python + `urllib` | — | Nuevo |
| WM_WS_M + WM_WS_E (varias) | PC laboratorio 2 | Python | 9100+ (Engine local) | Se amplían |
| OpenWeather | Internet | REST (HTTPS) | 443 | Externo |

```mermaid
flowchart LR
    subgraph Cloud["Cloud · AWS Labs"]
        REG["WM_Registry · Node.js<br/>HTTPS :8443"]
        CEN["WM_Central<br/>sockets TLS :9999"]
        API["API_Central<br/>REST :8080"]
        FRONT["Front · Node.js<br/>:8000"]
        DB[("SQLite<br/>wm.db")]
        K[["Kafka :9092"]]
        CEN --- API
        CEN --> DB
        REG --> DB
    end
    subgraph PC1["PC laboratorio 1"]
        FO["WM_FO × n"]
        W["WM_W"]
    end
    subgraph PC2["PC laboratorio 2"]
        M["WM_WS_M × n"]
        E["WM_WS_E × n"]
    end
    OW(("OpenWeather"))
    B(("Navegador"))
    B -- HTTP --> FRONT
    FRONT -- REST --> API
    W -- "REST (alertas, clima)" --> API
    W -- "REST cada 4 s" --> OW
    M -- "REST sobre HTTPS (alta/baja)" --> REG
    M -- "sockets TLS (autenticación, estado)" --> CEN
    M -- "socket local (ID, CLAVE, CHECK)" --- E
    E -- "Kafka cifrado (AES-256-GCM)" --- K
    FO -- "Kafka (en claro, p. 5)" --- K
    CEN --- K
```

### Secuencia: alta, autenticación y primer riego

```mermaid
sequenceDiagram
    participant M as WM_WS_M
    participant R as WM_Registry
    participant C as WM_Central
    participant E as WM_WS_E
    participant K as Kafka
    M->>R: PUT /registry/v1/estaciones/WS-04 {ubicacion} (HTTPS)
    R-->>M: 201 {credencial} (solo esta vez)
    M->>C: TLS · ENQ/ACK · AUTENTICAR#WS-04#credencial
    C-->>M: OK#WS-04#clave (única por WS)
    M->>E: ID#WS-04 · CLAVE#clave
    E->>K: {ws_id, cifrado: AES-GCM(SOLICITUD)}
    K->>C: descifra con la clave de WS-04
    C->>K: {ws_id, cifrado: AES-GCM(INICIAR_RIEGO)}
    K->>E: descifra y abre la válvula
```

### Secuencia: revocación y alerta climática

```mermaid
sequenceDiagram
    participant O as Operador (panel de CENTRAL)
    participant A as API_Central
    participant C as WM_Central
    participant M as WM_WS_M
    participant E as WM_WS_E
    participant W as WM_W
    O->>A: DELETE /api/v1/estaciones/WS-04/clave (token)
    A->>C: revocar_clave(WS-04) → FUERA_SERVICIO
    M->>C: PING#WS-04
    C-->>M: KO#CLAVE_REVOCADA
    M->>E: REVOCADA (descarta la clave)
    Note over M: El operador elige «Autenticarse» en el menú → clave nueva
    W->>A: PUT /api/v1/alertas/WS-05 {motivo: HELADA}
    A->>C: alerta_clima(WS-05, activa)
    C->>E: PARADA_CLIMA (cifrada)
    Note over E: El riego en curso termina normalmente; después FUERA_SERVICIO
    W->>A: DELETE /api/v1/alertas/WS-05
    C->>E: REANUDAR_CLIMA → DISPONIBLE
```

## 3. Contratos propuestos

### 3.1 WM_Registry (HTTPS, prefijo `/registry/v1`) — [#3](https://github.com/aggg15/Sistemas-Distribuidos/issues/3)

Implementado en `WM_Registry/` con Node.js + Express, siguiendo el tutorial de
la asignatura ([TUTORIAL_API_REST.md](TUTORIAL_API_REST.md)).

| Método y ruta | Autenticación | Cuerpo | Respuesta |
|---|---|---|---|
| `GET /estaciones` | Ninguna | — | `200 [{"ws_id", "ubicacion", "estado_registro", "fecha_alta", "fecha_baja"}]` |
| `PUT /estaciones/{ws_id}` (alta) | Ninguna | `{"ubicacion": "Alicante"}` | `201 {…, "credencial"}` y `Location`; `409` si ya está en ALTA con credencial |
| `PUT /estaciones/{ws_id}` (cambio de ubicación) | `Bearer <credencial>` | `{"ubicacion": "Elche"}` | `200` datos públicos; `401` |
| `GET /estaciones/{ws_id}` | `Authorization: Bearer <credencial>` | — | `200` datos públicos; `401`; `404` |
| `DELETE /estaciones/{ws_id}` | `Bearer <credencial>` | — | `204` (baja lógica); `401`; `404` |
| `POST /estaciones/{ws_id}/autenticacion` | `Bearer <credencial>` | — | `200 {"ws_id", "autenticada": true}` / `401` |

Errores: `{"error": "texto"}` con 400, 401, 404, 409, 413, 503 (BD bloqueada) y
500. Los IDs se pasan a mayúsculas y se validan con el criterio de
`campo_valido` de R1 (sin `#`, máximo 32 caracteres; ubicación, 100). El hash
PBKDF2 tiene el formato de `common/seguridad.py`, así que CENTRAL verifica en
Python lo que el Registry generó en Node.js (probado en los dos sentidos). Tras
la baja, `conectar_estacion` devuelve `None` y CENTRAL responde
`KO#WS_NO_REGISTRADA`.

### 3.2 Sockets CENTRAL ↔ Monitor sobre TLS — [#6](https://github.com/aggg15/Sistemas-Distribuidos/issues/6), [#7](https://github.com/aggg15/Sistemas-Distribuidos/issues/7), [#10](https://github.com/aggg15/Sistemas-Distribuidos/issues/10)

El protocolo ENQ/ACK, `<STX>DATA<ETX><LRC>`, ACK/NACK y EOT no cambia: solo se
ejecuta dentro de un `ssl.SSLSocket`.

| Petición del Monitor | Respuesta de CENTRAL |
|---|---|
| `AUTENTICAR#<ws_id>#<credencial>` | `OK#<ws_id>#<clave>` · `KO#WS_NO_REGISTRADA` · `KO#WS_DADA_DE_BAJA` · `KO#CREDENCIAL_INVALIDA` · `KO#CREDENCIAL_CADUCADA` · `KO#ID_EN_USO` · `KO#ERROR_BD` |
| `PING#<ws_id>` | `OK` · `KO#CLAVE_REVOCADA` (la sesión sigue abierta, ver §3.4) |
| `AVERIA#<ws_id>` / `RESUELTA#<ws_id>` | `OK` |
| `REGISTRO#<ws_id>#<ubicacion>` | `KO#AUTENTICACION_REQUERIDA`. Solo se admite con `--sin-seguridad` (compatibilidad R1, pruebas). |

Implementado en [#7](https://github.com/aggg15/Sistemas-Distribuidos/issues/7):

- **Caducidad (guía: «Tokens caducables»).** CENTRAL rechaza con
  `KO#CREDENCIAL_CADUCADA` una credencial emitida hace más de
  `--caducidad-credencial` horas (`WM_CADUCIDAD_CREDENCIAL_H`, 24 por defecto),
  contadas desde `fecha_alta`. Para renovarla: baja y alta en el Registry.
- **Clave única por WS y estable.** La primera autenticación genera la clave
  AES-256 y la guarda en `clave_cifrado`; las siguientes (reconexiones del
  Monitor, reinicios de CENTRAL) devuelven la misma, para que el Engine pueda
  seguir descifrando. Solo cambia tras una revocación o una baja.
- **Auditoría:** `AUTH_OK`, `AUTH_KO` (con el motivo) y `CLAVE_EMITIDA`, con la
  IP de `getpeername()`; nunca la credencial ni la clave.
- **Monitor** ([#4](https://github.com/aggg15/Sistemas-Distribuidos/issues/4)): menú *1 Alta · 2 Baja · 3 Autenticarse de nuevo · 4 Ver
  estado*; credencial en `data/ws_<ID>.cred` (0600, volumen `wm-monitor` en
  Docker). Ante un rechazo por credencial no se cierra: avisa y espera a que se
  corrija desde el menú. Mensaje «WM_Registry no responde» si el Registry cae.

### 3.3 Monitor ↔ Engine — [#8](https://github.com/aggg15/Sistemas-Distribuidos/issues/8)

| Petición del Monitor | Respuesta del Engine |
|---|---|
| `ID#<ws_id>` | `OK` |
| `CLAVE#<clave>` (tras cada autenticación) | `OK` |
| `REVOCADA` | `OK` (descarta la clave; no publica ni acepta órdenes) |
| `CHECK` (cada segundo) | `OK` / `KO` |

### 3.4 Mensajes Kafka cifrados — [#9](https://github.com/aggg15/Sistemas-Distribuidos/issues/9)

```json
{"ws_id": "WS-04", "cifrado": "AQAAAABn...token AES-256-GCM..."}
```

Dentro del token va el mensaje JSON de Release 1 sin cambios. Se cifran
`wm.ordenes` (CENTRAL → Engine), `wm.eventos_ws` (Engine → CENTRAL) y las
solicitudes de `wm.peticiones` con origen WS. Siguen en claro las solicitudes y
notificaciones del FO (p. 5) y `wm.estado_red` (decisión D8). Órdenes nuevas
para el clima: `PARADA_CLIMA` y `REANUDAR_CLIMA` ([#15](https://github.com/aggg15/Sistemas-Distribuidos/issues/15)).

Implementado en [#9](https://github.com/aggg15/Sistemas-Distribuidos/issues/9) y [#10](https://github.com/aggg15/Sistemas-Distribuidos/issues/10):

- **Regla única en los dos extremos:** si la estación tiene clave, todo lo
  suyo va cifrado con ella. CENTRAL (`abrir_sobre`) y el Engine rechazan un
  sobre que no descifra, un mensaje en claro de una estación con clave y un
  sobre cuyo `ws_id` interior no coincide con el exterior (suplantación). Sin
  clave (`--sin-seguridad`) todo sigue en claro como en Release 1. Con
  seguridad, CENTRAL no envía órdenes a una estación sin clave.
- **Mensajes de la guía:** CENTRAL muestra «Imposible conectar con WS X.
  Mensajes no comprensibles» y el Engine «Mensajes con WM_Central no
  comprensibles», solo al empezar el problema (no en cada mensaje), y «…
  restablecida» al resolverse. CENTRAL lo audita como `MENSAJE_RECHAZADO` y el
  panel lo enseña en el detalle de la estación.
- **Simulación desde el menú del Engine:** opción 6 «Simular clave errónea»
  (cifra y descifra con otra clave al azar) y 7 «Restaurar la clave correcta».
- **Revocación** (botón «Revocar claves» del panel, solo de una estación):
  CENTRAL corta el riego en curso, borra `clave_cifrado`, audita
  `CLAVE_REVOCADA` y deja la WS FUERA_SERVICIO. La sesión TLS **no** se cierra:
  el siguiente `PING` responde `KO#CLAVE_REVOCADA`, el Monitor descarta la clave
  (el Engine recibe `REVOCADA`) y avisa de que use la opción 3 del menú. Al
  reautenticarse recibe una clave nueva y la estación vuelve a DISPONIBLE. Lo
  que el Engine aún envíe con la clave vieja en ese segundo se descarta sin
  alarma.

Implementado en [#15](https://github.com/aggg15/Sistemas-Distribuidos/issues/15) (núcleo; la entrada REST llega con #17):

- `GestorRiegos.alerta_clima(ws_id, activa, detalle)` guarda `alerta_clima` y
  `alerta_detalle` en la BD (sobrevive a un reinicio), envía al Engine
  `PARADA_CLIMA`/`REANUDAR_CLIMA` (cifradas como cualquier orden) y audita
  `ALERTA_CLIMA`/`ALERTA_CANCELADA`. **No** llama a `interrumpir`. Si WM_W repite
  una alerta que ya está activa, solo se actualiza el detalle: no se reenvía la
  orden ni se vuelve a auditar.
- Prioridad de estados: DESCONECTADA > FUGA > FUERA_SERVICIO (bloqueo o clave
  revocada) > REGANDO > FUERA_SERVICIO (clima) > DISPONIBLE. Así el riego en
  curso termina por TIEMPO y después la WS queda fuera de servicio. El estado
  expuesto incluye `motivo_fuera_servicio` (`BLOQUEO`, `CLAVE_REVOCADA` o
  `CLIMA`), y las solicitudes se deniegan con «Alerta climática».
- Al cancelar la alerta la WS vuelve a DISPONIBLE salvo que siga bloqueada o
  revocada. El Engine, con la alerta activa, rechaza `INICIAR_RIEGO` con motivo
  `CLIMA` sin cortar el riego en curso. El FO no cambia: ve FUERA_SERVICIO en
  `wm.estado_red`.

### 3.5 API_Central (prefijo `/api/v1`) — [#12](https://github.com/aggg15/Sistemas-Distribuidos/issues/12), [#16](https://github.com/aggg15/Sistemas-Distribuidos/issues/16), [#17](https://github.com/aggg15/Sistemas-Distribuidos/issues/17), [#18](https://github.com/aggg15/Sistemas-Distribuidos/issues/18)

| Método y ruta | Uso | Acceso |
|---|---|---|
| `GET /estado` | Resumen: Kafka, número de WS por estado, alertas activas | Público |
| `GET /estaciones` · `GET /estaciones/{ws_id}` | Registro, conexión, estado y motivo, clave vigente (sí/no, fecha), alerta, riego en curso | Público |
| `GET /operarios` | Operarios dados de alta, última actividad, riegos en curso | Público |
| `GET /riegos?activos=1` · `GET /riegos/{id}` | Riegos en curso e historial | Público |
| `GET /eventos` · `GET /auditoria` | Últimos eventos y auditoría con filtros | Público / token (decidir en [#18](https://github.com/aggg15/Sistemas-Distribuidos/issues/18)) |
| `GET /clima` · `GET /alertas` | Últimas lecturas de WM_W y alertas activas | Público |
| `PUT /estaciones/{ws_id}/estado` | `{"accion": "BLOQUEAR"}` o `{"accion": "ACTIVAR"}` | Token de operación |
| `POST /riegos` | `{"ws_id", "duracion_s"}` | Token de operación |
| `DELETE /estaciones/{ws_id}/clave` | Revocar («restaurar») claves | Token de operación |
| `PUT /alertas/{ws_id}` · `DELETE /alertas/{ws_id}` | Alerta climática y cancelación | Token de WM_W |
| `PUT /clima/{ws_id}` | Lectura informativa de WM_W | Token de WM_W |

Se mantienen `GET /api/estado` y `POST /api/orden` de Release 1.

Implementado en [#12](https://github.com/aggg15/Sistemas-Distribuidos/issues/12) (`WM_Central/api_central.py`, servido por el mismo
servidor HTTP del panel, puerto `--http`/`WM_HTTP_PORT`, 8080 por defecto):

| Ruta (GET) | Respuesta |
|---|---|
| `/api/v1/estado` | `{kafka: {conectado, broker}, estaciones: {DISPONIBLE: n, …}, total_estaciones, alertas_activas, riegos_en_curso}` |
| `/api/v1/estaciones` | `{estaciones: [estación]}`: todas las de la BD, también las dadas de alta que nunca se han conectado (DESCONECTADA) |
| `/api/v1/estaciones/{ws_id}` | `{ws_id, ubicacion, estado, motivo_fuera_servicio, conectada, averia, bloqueada, ultima_conexion, registro: {estado, fecha_alta, fecha_baja}, clave: {vigente, emitida, revocada}, incidencia, alerta_clima: {activa, detalle}, riego, volumen_total_l}` |
| `/api/v1/operarios` | `{operarios: [{fo_id, nombre, ultima_actividad, total_riegos, riegos_en_curso: [{riego_id, ws_id}]}]}` |
| `/api/v1/riegos?activos=1` | `{riegos: [riego]}` en curso; sin `activos` (o `0`), historial del más reciente al más antiguo (`limite`, 100 por defecto, máximo 1000) |
| `/api/v1/riegos/{id}` | `{riego_id, ws_id, fo_id, origen, inicio, fin, duracion_s, volumen_l, motivo_fin, en_curso}` (+ `caudal_lpm` si está en curso) |
| `/api/v1/eventos` | `{eventos: [{nivel, texto}]}`: últimos 100 mensajes de CENTRAL |
| `/api/v1/auditoria` | `{auditoria: [{id, fecha, origen_tipo, origen_id, ip, accion, resultado, detalle}]}` con filtros `desde`, `hasta`, `accion`, `ws_id`, `limite` ([#18](https://github.com/aggg15/Sistemas-Distribuidos/issues/18), §3.7) |

- Errores siempre en JSON `{"error": "…"}`: 404 (ruta o recurso inexistente),
  400 (parámetro no válido) y 405 (método no admitido en una ruta conocida).
- `Cache-Control: no-store` en todas las respuestas. Con `WM_API_CORS_ORIGIN`
  se añade `Access-Control-Allow-Origin` y `OPTIONS` responde al *preflight*.
- Las estaciones se leen con las columnas públicas de la BD: de la clave solo
  sale si hay una vigente y cuándo se emitió; nunca la credencial ni la clave.
- `panel_remoto.py` (panel en ECS) también reenvía las consultas `/api/v1/…`.

Implementado en [#17](https://github.com/aggg15/Sistemas-Distribuidos/issues/17) (rutas de WM_W, cabecera `Authorization: Bearer <WM_W_TOKEN>`):

| Ruta | Cuerpo | Respuesta |
|---|---|---|
| `PUT /api/v1/alertas/{ws_id}` | `{"motivo", "ciudad"?, "temperatura_c"?, "condicion"?}` | 200 con la estación (como `GET /estaciones/{ws_id}`) |
| `DELETE /api/v1/alertas/{ws_id}` | — | 204, haya o no alerta |
| `PUT /api/v1/clima/{ws_id}` | `{"ciudad"?, "temperatura_c"?, "condicion"?}` | 200 con la lectura y `recibida` |
| `GET /api/v1/alertas` · `GET /api/v1/clima` | — | Alertas activas · últimas lecturas (públicas) |

- **Idempotencia (D10):** repetir el `PUT` solo actualiza el detalle; no se
  reenvía `PARADA_CLIMA` ni se audita otra vez. `DELETE` sin alerta no tiene
  efectos. Ambos llaman a `GestorRiegos.alerta_clima` ([#15](https://github.com/aggg15/Sistemas-Distribuidos/issues/15)), que audita
  `ALERTA_CLIMA`/`ALERTA_CANCELADA` con la IP de WM_W.
- **Token:** CENTRAL lo lee de `WM_W_TOKEN` (en AWS, en el `.env` que usa
  `docker-compose.yml`). Se compara con `hmac.compare_digest`. Sin token o con
  uno erróneo: 401 y auditoría `AUTH_KO` (`origen_tipo` WM_W, motivo
  `TOKEN_WM_W`). Si CENTRAL no tiene `WM_W_TOKEN`, estas rutas responden 503 y
  avisa al arrancar; el resto de la API funciona igual.
- **Validación:** solo se aceptan esos campos; textos de 1 a 100 caracteres y
  `temperatura_c` numérica entre −100 y 100. Errores 400, estación inexistente
  404 y cuerpo JSON no válido 400.
- Una estación dada de alta que aún no se ha conectado también admite la
  alerta: se guarda en la BD y la tendrá al conectarse (no se envía orden al
  Engine porque no hay Engine). Las lecturas de clima solo viven en memoria.

Implementado en [#16](https://github.com/aggg15/Sistemas-Distribuidos/issues/16) (operaciones de control, cabecera `Authorization: Bearer <WM_API_TOKEN>`):

| Ruta | Cuerpo | Respuesta |
|---|---|---|
| `PUT /api/v1/estaciones/{ws_id}/estado` | `{"accion": "BLOQUEAR"\|"ACTIVAR"}` | 200 con la estación |
| `PUT /api/v1/estaciones/estado` | `{"accion": "BLOQUEAR"\|"ACTIVAR"}` | 200 `{accion, estaciones: [ws_id]}` (todas las del registro) |
| `POST /api/v1/riegos` | `{"ws_id", "duracion_s"}` (1–3600) | 202 `{riego_id, ws_id, duracion_s, estado: "SOLICITADO"}` |
| `DELETE /api/v1/estaciones/{ws_id}/clave` | — | 200 con la estación (`FUERA_SERVICIO`, motivo `CLAVE_REVOCADA`) |

- **Mismo efecto que el panel de R1:** llaman a `GestorRiegos.ordenar`,
  `iniciar` y `revocar`, y reutilizan `validar_orden` (ahora en
  `api_central.py`; `panel_web.py` la reexporta).
- **Token:** `WM_API_TOKEN` (en el `.env` de la instancia), distinto de
  `WM_W_TOKEN`: el token de WM_W no sirve para operar. Sin token o con uno
  erróneo, 401 y `AUTH_KO` (`origen_tipo` API, motivo `TOKEN_API`). Si CENTRAL
  no tiene `WM_API_TOKEN`, estas rutas responden 503 y las consultas siguen.
- **Auditoría:** cada operación aceptada o rechazada por el estado de la
  estación se registra como `API_OPERACION` (`origen_tipo` API, IP del
  cliente, `operacion`, `ruta`), además de los eventos de siempre
  (`WS_BLOQUEADA`, `RIEGO_SOLICITADO`, `CLAVE_REVOCADA`…).
- **Errores:** 400 (cuerpo o acción no válidos), 404 (la estación no está en
  la BD), 409 (no se ha conectado desde que arrancó CENTRAL, no está
  DISPONIBLE para regar o no tiene clave que revocar). Una petición rechazada
  no tiene efectos: revocar sin clave no corta el riego en curso.
- **202 en `POST /riegos`:** la orden ya está en Kafka, pero el riego empieza
  cuando el Engine lo confirma; su evolución se consulta en `GET /riegos/{id}`.
- `POST /api/orden` sigue sin token para el panel de CENTRAL (D12), y el
  Front sigue siendo de solo consulta (D7).

WM_W, implementado en [#19](https://github.com/aggg15/Sistemas-Distribuidos/issues/19)–[#21](https://github.com/aggg15/Sistemas-Distribuidos/issues/21) (`WM_W/`, solo biblioteca estándar; `scripts/wm_w.sh|.bat IP_CENTRAL`):

- **Ciclo cada 4 s** (`--intervalo`, `WM_W_INTERVALO`) con una consulta a
  OpenWeather por ciudad distinta, aunque la compartan varias estaciones. La
  temperatura llega en Kelvin (p. 8) y se pasa a °C.
- **Regla:** HELADA si baja de 0 °C; NIEVE con `Snow`; LLUVIA con `Rain`,
  `Drizzle` o `Thunderstorm`. Si no, se puede regar.
- **Avisos a CENTRAL:** `PUT /clima/{ws_id}` en cada ciclo; `PUT`/`DELETE
  /alertas/{ws_id}` solo cuando cambia el resultado y, además, se repite la
  alerta cada 60 s por si CENTRAL se reinició. La primera lectura de cada
  estación envía también `DELETE` si el clima es bueno, para limpiar una alerta
  que quedara de otra ejecución. Quitar la ciudad a una estación cancela su
  alerta.
- **Fallos:** si OpenWeather no da datos de una ciudad (429, caída…) se
  mantiene el último estado y no se cancela nada, y WM_W lo comunica con
  `PUT /clima/{ws_id}` `{"ciudad", "error"}`: CENTRAL y el Front muestran
  «Imposible acceder al clima de WS-04. Conexión con OpenWeather no
  disponible» (una vez, y otro mensaje al volver); si API_Central no responde,
  se reintenta en el siguiente ciclo. Cada fallo se avisa una vez y otra al
  resolverse. Con más de 60 consultas por minuto (más de 4 ciudades cada 4 s)
  se avisa de que se supera el plan gratuito.
- **Ciudades** en `data/localizaciones.json` (fuera de Git): se cambian por
  menú o a mano y el siguiente ciclo ya las usa ([#20](https://github.com/aggg15/Sistemas-Distribuidos/issues/20)).
  Secretos en variables de entorno o en `data/openweather.key` y
  `data/wm_w.token`.

### 3.6 Esquema SQLite — [#1](https://github.com/aggg15/Sistemas-Distribuidos/issues/1), [#14](https://github.com/aggg15/Sistemas-Distribuidos/issues/14)

Columnas nuevas de `estaciones` (añadidas con `ALTER TABLE` si faltan):

| Columna | Tipo | Uso |
|---|---|---|
| `estado_registro` | TEXT `ALTA`/`BAJA`, por defecto `ALTA` | Baja lógica (no se borra: `riegos` referencia la estación) |
| `credencial_hash` | TEXT NULL | `pbkdf2_sha256$iter$sal$hash`; NULL en filas de R1 hasta pasar por el Registry |
| `fecha_alta`, `fecha_baja` | TEXT NULL | ISO 8601 UTC |
| `clave_cifrado` | TEXT NULL | Clave AES-256 vigente (base64); NULL = sin clave o revocada |
| `clave_emitida` | TEXT NULL | Fecha de emisión (se muestra en el Front, la clave nunca) |
| `alerta_clima` | INTEGER 0/1 | Suspensión por clima, persistente |
| `alerta_detalle` | TEXT NULL | JSON con motivo, ciudad y temperatura |

Tabla nueva `auditoria (id, fecha, origen_tipo, origen_id, ip, accion, resultado, detalle)`.

### 3.7 Catálogo de acciones de auditoría — [#14](https://github.com/aggg15/Sistemas-Distribuidos/issues/14), [#18](https://github.com/aggg15/Sistemas-Distribuidos/issues/18)

`AUTH_OK`, `AUTH_KO`, `REGISTRY_ALTA`, `REGISTRY_BAJA`, `REGISTRY_KO`,
`CLAVE_EMITIDA`, `CLAVE_REVOCADA`, `WS_CONECTADA`, `WS_DESCONECTADA`,
`FUGA`, `FUGA_RESUELTA`, `WS_CAMBIO_ESTADO`, `WS_BLOQUEADA`, `WS_ACTIVADA`,
`ALERTA_CLIMA`, `ALERTA_CANCELADA`, `REGISTRY_MODIFICACION` (cambio de ubicación), `RIEGO_SOLICITADO`, `RIEGO_DENEGADO`,
`RIEGO_INICIADO`, `RIEGO_FINALIZADO`, `MENSAJE_RECHAZADO`, `API_OPERACION`,
`ERROR`. La telemetría de cada segundo no se audita.

Implementado en [#14](https://github.com/aggg15/Sistemas-Distribuidos/issues/14) (`common/auditoria.py`):

- `Auditoria(bd, ruta_jsonl).registrar(accion, resultado, origen_tipo,
  origen_id, ip, **detalle)`. Catálogo cerrado (`ACCIONES`), orígenes `WS`,
  `FO`, `WM_W`, `REGISTRY`, `API`, `CENTRAL` y resultado `OK`/`KO`: un evento
  fuera del catálogo se descarta con un aviso.
- **Doble persistencia:** tabla `auditoria` (compartida con WM_Registry) y
  `data/auditoria.jsonl` junto a la BD, una línea JSON por evento con el mismo
  instante en los dos. Si falla una se guarda en la otra; si fallan las dos,
  se avisa en el log y CENTRAL sigue: `registrar` nunca lanza excepciones.
  Cada fallo se avisa al empezar y otra vez al resolverse.
- **Filtro de secretos:** en el detalle se sustituye por `[OCULTO]` todo campo
  cuyo nombre sea o contenga credencial, clave, token, hash, password,
  authorization, api_key o appid, también dentro de diccionarios y listas, y
  se borran `Bearer …` y `appid=…` de los textos. Los textos se acotan a 500
  caracteres.
- **Consulta con filtros:** `Auditoria.consultar(desde, hasta, accion, ws_id,
  limite)` y `scripts/gestionar_bd.py auditoria --accion AUTH_KO --ws WS-04
  --desde 2026-12-01`, con las fechas en hora de Madrid.
- CENTRAL, el gestor de riegos y API_Central auditan a través de este módulo.

Eventos auditados, implementado en [#18](https://github.com/aggg15/Sistemas-Distribuidos/issues/18) (WM_Registry ya auditaba alta, baja,
modificación y `AUTH_OK`/`AUTH_KO` con la IP del cliente):

| Origen | Acciones | IP |
|---|---|---|
| WS (socket del Monitor) | `AUTH_OK`, `AUTH_KO`, `CLAVE_EMITIDA`, `WS_CONECTADA`, `WS_DESCONECTADA`, `FUGA`, `FUGA_RESUELTA`, `MENSAJE_RECHAZADO`; `RIEGO_INICIADO` (evento del Engine) | `getpeername()` del Monitor |
| FO | `RIEGO_SOLICITADO`, `RIEGO_DENEGADO` | IP **declarada** en la `SOLICITUD` (`detalle.ip_declarada`) |
| CENTRAL | `WS_CAMBIO_ESTADO` (`de`, `a`), `WS_BLOQUEADA`, `WS_ACTIVADA`, `CLAVE_REVOCADA`, `RIEGO_FINALIZADO`, `ERROR` (Kafka, BD, mensaje de Kafka que no se puede procesar) | — |
| API | `API_OPERACION` (órdenes del panel, `POST /api/orden`) | cliente HTTP |
| WM_W | `ALERTA_CLIMA`, `ALERTA_CANCELADA`, `AUTH_KO` (token no válido) | cliente HTTP |

- El FO calcula su IP con un socket UDP «conectado» a Kafka (no envía nada;
  solo elige la interfaz) y la añade a la `SOLICITUD` en el campo `ip`.
  CENTRAL la acepta solo si es una IP válida y tolera que falte.
- Los errores de Kafka se auditan al empezar, no en cada reintento; los
  cambios de estado se detectan cada 0,5 s comparando con la vuelta anterior.
- La telemetría de cada segundo no se audita.
- `GET /api/v1/auditoria?desde=&hasta=&accion=&ws_id=&limite=` (más recientes
  primero; fechas ISO 8601, sin zona se toman como UTC; límite 1–500; acción
  del catálogo; errores 400). El Front muestra los últimos 20.

## 4. Decisiones técnicas

Cada decisión indica alternativas, recomendación, ventajas e inconvenientes,
impacto sobre Release 1, riesgos de seguridad y complejidad. Las marcadas
«propuesta» se confirman al implementar el Issue indicado.

### D1. Algoritmo de cifrado simétrico de mensajes — [#2](https://github.com/aggg15/Sistemas-Distribuidos/issues/2), [#9](https://github.com/aggg15/Sistemas-Distribuidos/issues/9)

**Restricción (revisada el 05/12/2026):** el algoritmo debe ser uno de los
del temario de seguridad de la asignatura (SD_Security, «Criptografía
simétrica»): **DES, 3DES, AES** (cifradores de bloque) o **ChaCha20, RC4**
(de flujo). La primera versión usaba Fernet, que internamente es AES-128-CBC
+ HMAC-SHA256 pero es un formato propio de la biblioteca y no uno de esos
algoritmos: se sustituye por AES en modo GCM.

| Alternativa del temario | Ventajas | Inconvenientes |
|---|---|---|
| **AES-256-GCM** (`cryptography`, `AESGCM`) | El estándar actual (el temario lo recomienda); clave de 256 bits; GCM es cifrado **autenticado**: detecta manipulación y clave errónea sin HMAC aparte; permite autenticar datos en claro (la cabecera del token) | Hay que generar un nonce nuevo por mensaje (reutilizarlo con la misma clave rompe GCM) |
| ChaCha20 (con Poly1305) | Rápido sin AES por hardware; también autenticado | Menos conocido para explicarlo; sin ventaja real aquí |
| 3DES | Del temario | Lento y obsoleto (el propio temario lo dice); bloque de 64 bits |
| DES | — | Inseguro: clave de 56 bits. Descartado |
| RC4 | Muy rápido | Roto (sesgos en el flujo de clave); sin integridad. Descartado |

**Decisión: AES-256-GCM** (`common/seguridad.py`). Cumple «cifrado simétrico
elegible y justificado» (p. 4) y, con GCM, también la integridad, que es lo
que de verdad frena un MITM que quiera modificar órdenes.

- **Token** (base64 URL): `versión(1) | instante(8) | nonce(12) | cifrado + etiqueta(16)`.
  La versión y el instante van en claro pero autenticados como *datos
  asociados*: cambiar el instante para saltarse el `ttl` se detecta.
- **Nonce:** 96 bits aleatorios nuevos en cada mensaje (`secrets`). Con el
  volumen de la práctica, la probabilidad de repetir uno es despreciable
  (el NIST fija el límite en 2³² mensajes por clave con nonces aleatorios).
- **Clave:** 32 bytes aleatorios (AES-256) en base64 URL, una por WS. Las
  claves guardadas antes del cambio también eran 32 bytes en base64: siguen
  siendo válidas, sin migrar la BD.
- Misma interfaz que antes (`generar_clave`, `cifrar`, `descifrar(ttl)` y
  `MensajeNoValido`): CENTRAL, el Engine y el protocolo no cambian; solo el
  contenido del campo `"cifrado"` del sobre.

Inconveniente asumido: añadir `cryptography` a `requirements.txt` (la
biblioteca estándar de Python no incluye AES). Impacto en R1: ninguno en los
formatos internos (el mensaje de R1 viaja dentro del sobre). Riesgo: la clave
de cada WS se guarda en SQLite para poder descifrar; mitigación opcional con
clave maestra por variable de entorno. Complejidad: media.

### D2. Intercambio seguro de la clave simétrica — [#6](https://github.com/aggg15/Sistemas-Distribuidos/issues/6), [#7](https://github.com/aggg15/Sistemas-Distribuidos/issues/7)

| Alternativa | Valoración |
|---|---|
| **TLS sobre el socket existente** (`SSLContext.wrap_socket` con `contexto_tls_servidor`; `ssl.wrap_socket` ya no existe en Python 3.12), certificado de servidor firmado por una CA propia distribuida a los PCs | La autenticación sigue siendo «por sockets» (p. 4); credencial y clave viajan cifradas; el protocolo STX/ETX/LRC no cambia; `ssl` es de la biblioteca estándar |
| Desafío-respuesta HMAC + clave envuelta con una clave derivada de la credencial | Sin certificados, pero es criptografía propia, más difícil de justificar y de probar |
| RSA propio (la WS envía su clave pública y CENTRAL cifra la clave con ella) | Didáctico, pero no autentica al servidor (MITM posible) sin infraestructura de claves |
| REST HTTPS para autenticar (opcional del PDF) | Se deja como tarea opcional [#13](https://github.com/aggg15/Sistemas-Distribuidos/issues/13); no sustituye a los sockets |

**Recomendación: TLS sobre el socket.** Impacto en R1: Monitor y CENTRAL
envuelven el socket antes de crear el `Canal`; las pruebas de comunicaciones se
ejecutan también sobre TLS. Riesgo: el certificado debe incluir la IP pública
de AWS en el SAN (usar Elastic IP) y la CA debe copiarse a los PCs.
Complejidad: media.

### D3. Credenciales emitidas por el Registry — [#3](https://github.com/aggg15/Sistemas-Distribuidos/issues/3)

Credencial aleatoria de 256 bits (`secrets.token_urlsafe(32)`) devuelta una
sola vez por HTTPS. En la BD solo se guarda un hash PBKDF2-HMAC-SHA256 con sal
(`hashlib`, sin dependencias) y se compara con `hmac.compare_digest`.
Alternativas: contraseña elegida por la WS (más débil), token firmado tipo JWT
(no aporta nada si CENTRAL consulta la BD), certificado de cliente (opcional
[#5](https://github.com/aggg15/Sistemas-Distribuidos/issues/5)). El Monitor la guarda en `data/ws_<ID>.cred`, fuera de Git. Impacto en
R1: las filas de R1 sin credencial deben pasar por el Registry. Complejidad: baja.

### D4. Tecnología de WM_Registry y API_Central — [#3](https://github.com/aggg15/Sistemas-Distribuidos/issues/3), [#12](https://github.com/aggg15/Sistemas-Distribuidos/issues/12)

**Decisión revisada el 27/11/2026** tras recibir el tutorial «Servicios web –
API REST con Node.js» de la asignatura. La propuesta inicial era usar
`http.server` de Python en ambos módulos.

| Alternativa | Valoración |
|---|---|
| **Registry en Node.js + Express** (tutorial) | Es el caso del tutorial: un CRUD REST sobre una tabla. Express da el enrutado por verbo y ruta, el análisis del JSON y la gestión de errores que con `http.server` habría que escribir a mano. Corre en la nube (Docker), así que los PCs del laboratorio no necesitan Node.js |
| Registry en Python `http.server` + `ssl` | Sin runtime nuevo, pero con enrutador propio y sin seguir el material de la asignatura |
| API_Central en Node.js | Necesitaría el estado en memoria de CENTRAL (sesiones, riegos, salud de Kafka) por otra interfaz interna: más código y otro punto de fallo (D6) |

**Decisión:** WM_Registry en Node.js + Express (`https` y `node:sqlite` de
Node.js, sin dependencias nativas) y **API_Central en Python**, dentro de
CENTRAL. Cambios respecto al código del tutorial: consultas con parámetros (el
tutorial es vulnerable a inyección SQL), errores en JSON con su código HTTP en
lugar de `throw`, HTTPS obligatorio y SQLite compartida en lugar de MySQL
(detalle en [TUTORIAL_API_REST.md](TUTORIAL_API_REST.md)). Coste asumido: dos
runtimes (Python 3.9+ y Node.js 22.13+) y una regla de negocio (alta y re-alta)
escrita en los dos lenguajes. Se mitiga con pruebas que crean la BD con
`common/base_datos.py` y verifican las credenciales en los dos sentidos.

### D5. WM_Registry como proceso separado con la BD compartida — [#3](https://github.com/aggg15/Sistemas-Distribuidos/issues/3), [#27](https://github.com/aggg15/Sistemas-Distribuidos/issues/27)

Alternativas: (a) hilo dentro de CENTRAL; (b) **proceso/contenedor propio que
comparte el fichero SQLite (volumen `wm-datos`)**; (c) Registry con BD propia y
CENTRAL consultándole por REST. Recomendación (b): respeta la Figura 1 (módulo
propio), CENTRAL lee la BD en cada autenticación y la BD ya usa WAL y una
conexión por operación. Riesgo: bloqueos breves de SQLite (timeout 1 s) y
permisos del fichero compartido. (c) añade un punto de fallo más en la
autenticación.

### D6. API_Central dentro del proceso de CENTRAL — [#12](https://github.com/aggg15/Sistemas-Distribuidos/issues/12)

API_Central necesita el estado en memoria (sesiones, riegos en curso, salud).
Ponerla en otro proceso obligaría a duplicar ese estado o a inventar otra
interfaz interna. Se evoluciona `panel_web.py`, que ya vive en ese proceso.
Inconveniente: una caída de CENTRAL también tumba la API (el Front lo muestra).

### D7. Tecnología del Front — [#22](https://github.com/aggg15/Sistemas-Distribuidos/issues/22)

**Decisión revisada el 27/11/2026:** Node.js + Express, como recomienda el PDF
(p. 5) y siguiendo el tutorial de la asignatura (la propuesta inicial era
Python). Express sirve la página estática y reenvía `GET /api/*` a API_Central
con `fetch`. El proxy evita CORS y los avisos de certificado en el navegador.

El Front es **de solo consulta** (`POST`, `PUT` y `DELETE` responden `405`).
Es público y, si reenviara órdenes con un token guardado en su servidor,
cualquiera con la URL podría bloquear estaciones o revocar claves: el token no
protegería nada. El PDF solo pide que el Front *muestre* el estado (p. 5) y
sitúa la restauración de claves «en la Central» (p. 4). Las órdenes se dan
desde el panel de CENTRAL o con el token de operación contra API_Central
([#16](https://github.com/aggg15/Sistemas-Distribuidos/issues/16)).

### D8. `wm.estado_red` en claro — [#9](https://github.com/aggg15/Sistemas-Distribuidos/issues/9)

Su destinatario según el diseño de R1 es el FO, que según la p. 5 no necesita
cifrado; el Engine solo usa su llegada como latido de CENTRAL. Cifrarlo por WS
obligaría a publicar una copia por estación. Se mantiene en claro y se
documenta. Riesgo: un atacante con acceso a Kafka podría falsificar el latido
(solo afecta al aviso «CENTRAL caída» del Engine, no a las órdenes, que siguen
cifradas). Alternativa si se exige «todo cifrado»: latido cifrado por WS en
`wm.ordenes`.

### D9. IP del operario en la auditoría — [#18](https://github.com/aggg15/Sistemas-Distribuidos/issues/18)

El FO solo habla por Kafka y CENTRAL no ve su IP. Se añade un campo `ip` a la
`SOLICITUD` (cambio mínimo; el FO no cambia de funcionalidad) y se audita como
«IP declarada». Detrás del NAT del laboratorio la IP declarada es privada y la
observable sería la pública. La IP de la WS se toma de `getpeername()` del
socket del Monitor.

### D13. Auditoría consultable sin token — [#18](https://github.com/aggg15/Sistemas-Distribuidos/issues/18)

`GET /api/v1/auditoria` es pública, como el resto de consultas, para que el
Front (también público, D7) la muestre. Es aceptable porque la auditoría
nunca guarda secretos (`common/auditoria.py` los filtra) y la API es de solo
lectura. Lo que sí expone son las IPs de las WS y de los FO; en un despliegue
real se protegería con el token de operación ([#16](https://github.com/aggg15/Sistemas-Distribuidos/issues/16)).

### D10. Modelo REST de alertas climáticas — [#17](https://github.com/aggg15/Sistemas-Distribuidos/issues/17), [#21](https://github.com/aggg15/Sistemas-Distribuidos/issues/21)

`PUT/DELETE /api/v1/alertas/{ws_id}` reflejan literalmente «notificar la
alerta» y «notificar la cancelación» (p. 5) y son idempotentes: WM_W puede
reenviarlos sin efectos duplicados (útil si CENTRAL se reinicia). Las lecturas
de clima van aparte (`PUT /clima/{ws_id}`) porque el Front debe mostrar el
clima aunque no haya alerta.

### D11. Canal Monitor ↔ Engine — [#8](https://github.com/aggg15/Sistemas-Distribuidos/issues/8)

La clave pasa del Monitor al Engine por el socket local. Si ambos están en el
mismo equipo, escuchar en `127.0.0.1` basta. Los scripts de Windows con Docker
(`wm-red`) los separan en contenedores: en ese caso se envuelve también este
socket en TLS con el mismo módulo común. Se decide en [#8](https://github.com/aggg15/Sistemas-Distribuidos/issues/8).

### D12. Compatibilidad con Release 1

- Los mensajes y topics de R1 se conservan dentro de los sobres cifrados.
- El modo `--sin-seguridad` (solo pruebas locales) permite ejecutar la batería de R1 sin certificados ni Registry; desactivado por defecto.
- Las bases de datos de R1 se migran sin perder datos ([#1](https://github.com/aggg15/Sistemas-Distribuidos/issues/1)).
- `GET /api/estado` y `POST /api/orden` siguen respondiendo para el panel actual.
- Ninguna tarea elimina scripts ni documentación de R1.

## 5. Gestión de secretos

| Secreto | Dónde vive | Nunca en |
|---|---|---|
| Credencial de cada WS | Respuesta del alta → `data/ws_<ID>.cred` en el PC2 | Git, logs, auditoría, Front |
| Hash de credencial | SQLite (cloud) | API, Front |
| Clave simétrica por WS | Memoria del Monitor/Engine; SQLite en CENTRAL | Disco del PC2, logs, API, Front |
| Clave privada TLS y CA | `certs/` en la instancia (generados por script) | Git, imagen Docker |
| `OPENWEATHER_API_KEY`, `WM_W_TOKEN` | Variables de entorno en PC1 | Git, mensajes de error |
| `WM_API_TOKEN` | `.env` en la instancia (CENTRAL) | Git, Front (es de solo consulta), JavaScript del navegador |
| `DOCKER_USERNAME`, `DOCKER_PASSWORD` | Secretos de GitHub Actions (existentes, no se tocan) | — |

`.gitignore` ya excluye `.env`, `data/` y las BD; [#2](https://github.com/aggg15/Sistemas-Distribuidos/issues/2) añade `certs/`,
`*.pem`, `*.key` y `*.cred`.
