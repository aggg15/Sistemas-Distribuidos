# Release 2 · Referencia de las API REST

Contrato final de las tres API REST de la Release 2 (Issue [#31](https://github.com/aggg15/Sistemas-Distribuidos/issues/31)).
Las decisiones de diseño (por qué cada ruta es así) están en
[`ARCHITECTURE.md`](ARCHITECTURE.md) §3 y §4; aquí está cómo llamarlas.

| API | Dónde | Puerto | Código |
|---|---|---|---|
| API_Central | Proceso de CENTRAL | 8080 (HTTP) | `WM_Central/api_central.py` |
| WM_Registry | Contenedor `registry` | 8443 (HTTPS) | `WM_Registry/app.js` |
| Front | Contenedor `front` | 8000 (HTTP) | `WM_Front/app.js` |

Convenciones comunes:

- Cuerpos y respuestas en JSON (`Content-Type: application/json`).
- Errores siempre como `{"error": "texto"}` con el código HTTP adecuado:
  400 petición no válida, 401 token o credencial no válidos, 404 no existe,
  405 método no admitido en esa ruta, 409 conflicto con el estado actual,
  503 función desactivada porque falta un secreto en el servidor.
- `Cache-Control: no-store` en todas las respuestas.
- Ninguna respuesta incluye credenciales, claves ni tokens (lo comprueba
  `tests/test_api_central.py`).
- Los tokens se envían como `Authorization: Bearer <token>` y se comparan en
  tiempo constante; un token erróneo se audita como `AUTH_KO` con la IP.

## 1. API_Central (`http://IP:8080/api/v1`)

### 1.1 Consultas (públicas)

| Método y ruta | Respuesta |
|---|---|
| `GET /estado` | `{kafka: {conectado, broker}, estaciones: {DISPONIBLE: n, REGANDO: n, FUGA: n, FUERA_SERVICIO: n, DESCONECTADA: n}, total_estaciones, alertas_activas, riegos_en_curso}` |
| `GET /estaciones` | `{estaciones: [estación]}`: todas las de la BD, también las dadas de alta que nunca se han conectado |
| `GET /estaciones/{ws_id}` | Una estación (abajo) o 404 |
| `GET /operarios` | `{operarios: [{fo_id, nombre, ultima_actividad, total_riegos, riegos_en_curso: [{riego_id, ws_id}]}]}` |
| `GET /riegos?activos=1` | `{riegos: [riego]}` en curso |
| `GET /riegos?limite=N` | Historial, del más reciente al más antiguo (`limite` 1–1000, 100 por defecto) |
| `GET /riegos/{id}` | Un riego o 404 |
| `GET /eventos` | `{eventos: [{nivel, texto}]}`: últimos 100 mensajes de CENTRAL |
| `GET /auditoria?desde=&hasta=&accion=&ws_id=&limite=` | `{auditoria: [evento]}`, más recientes primero; fechas ISO 8601 (sin zona = UTC); `limite` 1–500 |
| `GET /alertas` | `{alertas: [{ws_id, ubicacion, estado, detalle}]}` activas |
| `GET /clima` | `{clima: [{ws_id, ciudad, temperatura_c, condicion, recibida}]}`: última lectura de WM_W |

**Estación:**

```json
{
  "ws_id": "WS-04", "ubicacion": "River Park",
  "estado": "FUERA_SERVICIO", "motivo_fuera_servicio": "CLIMA",
  "conectada": true, "averia": false, "bloqueada": false,
  "ultima_conexion": "2026-12-05T10:15:02+00:00",
  "registro": {"estado": "ALTA", "fecha_alta": "2026-12-05T10:14:40+00:00", "fecha_baja": null},
  "clave": {"vigente": true, "emitida": "2026-12-05T10:15:02+00:00", "revocada": false},
  "incidencia": null,
  "alerta_clima": {"activa": true, "detalle": {"motivo": "HELADA", "ciudad": "Oslo,NO", "temperatura_c": -4.2}},
  "riego": null,
  "volumen_total_l": 12.5
}
```

`estado`: `DISPONIBLE`, `REGANDO`, `FUGA`, `FUERA_SERVICIO` o `DESCONECTADA`.
`motivo_fuera_servicio`: `BLOQUEO`, `CLAVE_REVOCADA` o `CLIMA`. De la clave
solo se informa si hay una vigente y cuándo se emitió, nunca su valor.

**Riego:** `{riego_id, ws_id, fo_id, origen, inicio, fin, duracion_s, volumen_l, motivo_fin, en_curso}` (y `caudal_lpm` si está en curso).

**Evento de auditoría:** `{id, fecha, origen_tipo, origen_id, ip, accion, resultado, detalle}` (catálogo de acciones en ARCHITECTURE.md §3.7).

### 1.2 Operaciones de control (`Authorization: Bearer <WM_API_TOKEN>`)

Mismo efecto que las órdenes del panel de CENTRAL; cada una se audita como
`API_OPERACION` con la IP del cliente. Sin `WM_API_TOKEN` en el servidor
responden 503.

| Método y ruta | Cuerpo | Respuesta |
|---|---|---|
| `PUT /estaciones/{ws_id}/estado` | `{"accion": "BLOQUEAR"}` o `{"accion": "ACTIVAR"}` | 200 con la estación |
| `PUT /estaciones/estado` | Igual, sobre todas | 200 `{accion, estaciones}` |
| `POST /riegos` | `{"ws_id": "WS-04", "duracion_s": 30}` | **202** `{riego_id, ws_id, duracion_s, estado: "SOLICITADO"}`: la orden está en Kafka y el riego empieza cuando el Engine lo confirma |
| `DELETE /estaciones/{ws_id}/clave` | — | 200 con la estación: claves revocadas, FUERA_SERVICIO hasta que el Monitor se autentique de nuevo |

409 si la estación no se ha conectado desde que arrancó CENTRAL, si no está
DISPONIBLE para regar o si no tiene clave que revocar.

```bash
curl -X PUT -H "Authorization: Bearer $WM_API_TOKEN" -H "Content-Type: application/json" \
     -d '{"accion": "BLOQUEAR"}' http://IP:8080/api/v1/estaciones/WS-04/estado
curl -X POST -H "Authorization: Bearer $WM_API_TOKEN" -H "Content-Type: application/json" \
     -d '{"ws_id": "WS-04", "duracion_s": 30}' http://IP:8080/api/v1/riegos
```

### 1.3 WM_W (`Authorization: Bearer <WM_W_TOKEN>`)

| Método y ruta | Cuerpo | Respuesta |
|---|---|---|
| `PUT /alertas/{ws_id}` | `{"motivo": "HELADA", "ciudad": "Oslo,NO", "temperatura_c": -4.2, "condicion": "Snow"}` (`motivo` obligatorio) | 200 con la estación |
| `DELETE /alertas/{ws_id}` | — | 204, haya o no alerta |
| `PUT /clima/{ws_id}` | `{"ciudad", "temperatura_c", "condicion"}` (todos opcionales), o `{"ciudad", "error"}` si OpenWeather no da datos | 200 con la lectura y `recibida`. Con `error` se conserva la última lectura buena y CENTRAL avisa una vez: «Imposible acceder al clima de WS-04. Conexión con OpenWeather no disponible» |

Idempotentes: repetir el `PUT` de una alerta activa solo actualiza el detalle
(no reenvía la orden al Engine ni vuelve a auditar). Textos de 1 a 100
caracteres; `temperatura_c` entre −100 y 100.

### 1.4 Rutas de la Release 1 (panel de CENTRAL)

Se mantienen para el panel `http://IP:8080` (decisión D12):
`GET /api/estado` y `POST /api/orden` `{"accion": "INICIAR"|"BLOQUEAR"|"ACTIVAR"|"REVOCAR", "ws_id", "duracion_s"}`.

## 2. WM_Registry (`https://IP:8443/registry/v1`)

Siempre por HTTPS con el certificado firmado por la CA del proyecto
(`certs/ca.pem`). El Monitor lo usa desde su menú (opciones 1 y 2).

| Método y ruta | Autenticación | Respuesta |
|---|---|---|
| `GET /` (fuera del prefijo) | — | `{servicio: "WM_Registry", api}` |
| `GET /estaciones` | — | `[{id, ubicacion, estado_registro, fecha_alta, fecha_baja}]` |
| `PUT /estaciones/{ws_id}` | — (alta) | **201** con la estación y su `credencial`, que solo se envía esta vez. 409 si ya está de alta |
| `PUT /estaciones/{ws_id}` | Credencial | Cambio de ubicación: 200 con la estación |
| `GET /estaciones/{ws_id}` | Credencial | 200 con la estación |
| `DELETE /estaciones/{ws_id}` | Credencial | 204: baja lógica (se conserva el historial) |
| `POST /estaciones/{ws_id}/autenticacion` | Credencial | 200 `{ws_id, autenticada: true}` |

La credencial (256 bits aleatorios) va como `Authorization: Bearer
<credencial>`. El Registry solo guarda su hash PBKDF2-SHA256; CENTRAL lo
verifica cuando el Monitor se autentica por sockets (`AUTENTICAR#id#credencial`)
y comprueba que no haya caducado (24 h por defecto). Cada alta, baja,
modificación y autenticación (también las fallidas) se audita con la IP.

```bash
curl --cacert certs/ca.pem -X PUT -H "Content-Type: application/json" \
     -d '{"ubicacion": "River Park"}' https://IP:8443/registry/v1/estaciones/WS-04
```

## 3. Front (`http://IP:8000`)

| Ruta | Respuesta |
|---|---|
| `GET /` | Dashboard (`public/`) |
| `GET /api/...` | Se reenvía tal cual a API_Central (`WM_API_CENTRAL_URL`); 502 si no responde |
| `POST`, `PUT`, `DELETE /api/...` | **405**: el Front es de solo consulta (decisión D7) |
| `GET /salud` | `{servicio: "WM_Front", api_central}` |

## 4. Mensajes que no son REST

- **Sockets CENTRAL ↔ Monitor** (TLS, `<STX>DATOS<ETX><LRC>`): ARCHITECTURE.md §3.2
  y [`docs/COMUNICACIONES.md`](../COMUNICACIONES.md).
- **Monitor ↔ Engine** (socket local): ARCHITECTURE.md §3.3.
- **Kafka** (sobre `{"ws_id", "cifrado"}` con AES-256-GCM): ARCHITECTURE.md §3.4 y D1.
