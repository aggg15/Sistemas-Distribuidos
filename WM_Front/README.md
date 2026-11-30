# WM_Front

Aplicación web pública con el cuadro de monitorización de CENTRAL (enunciado
de la Release 2, p. 5). Está hecha con **Node.js + Express**, como recomienda el
enunciado y siguiendo el tutorial «Servicios web – API REST con Node.js».

- `GET /` sirve el dashboard (`public/`).
- `GET /api/...` se reenvía tal cual a API_Central: el navegador solo habla con el Front, así que no hay CORS ni certificados que aceptar.
- `GET /salud` devuelve el estado del propio Front.
- **Solo consulta.** `POST`, `PUT` y `DELETE` sobre `/api` responden `405`. Las órdenes (bloquear, activar, restaurar claves) se dan desde WM_Central, porque el Front es público.

El dashboard (Issue #23) consulta cada 2 s API_Central v1 (`/api/v1/estado`,
`/estaciones`, `/operarios`, `/clima` y `/eventos`) y muestra lo que pide el
enunciado (p. 5):

- **Estaciones:** estado y motivo de fuera de servicio, conexión, registro
  (alta o baja y fecha), token (vigente desde cuándo, revocado o sin
  autenticar; nunca el valor), problemas de comunicación, alerta climática y
  agua suministrada.
- **Riegos en curso** y **operarios** (última actividad y riegos en curso).
- **Clima y alertas de WM_W:** ciudad, temperatura, tiempo y alerta de cada
  estación, y los mensajes de CENTRAL sobre WM_W.
- **Errores y avisos** de CENTRAL y todos sus mensajes.
- **Auditoría reciente:** aparece sola cuando exista `GET /api/v1/auditoria`
  (Issue #18).

Todo el texto se escribe con `textContent`: una ubicación o una ciudad con
HTML se muestra como texto.

## Puesta en marcha

```bash
cd WM_Front
npm ci
npm start -- --api http://IP_CENTRAL:8080     # http://localhost:8000
```

| Opción | Variable de entorno | Por defecto |
|---|---|---|
| `--puerto` | `WM_FRONT_PORT` | `8000` |
| `--host` | `WM_FRONT_HOST` | `0.0.0.0` |
| `--api` | `WM_API_CENTRAL_URL` | `http://localhost:8080` |

Con Docker: `docker compose up -d --build central kafka front` (perfil `release2`).

Pruebas: `npm test`.
