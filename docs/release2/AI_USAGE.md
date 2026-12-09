# Release 2 · Uso de inteligencia artificial y prompts

El enunciado exige: «Si se utilizan asistentes de IA, deberán incluirse los
prompts utilizados. Las herramientas deben usarse como apoyo; la falta de
dominio absoluto sobre el código entregado supondrá no superar la prueba de
evaluación» (PDF, p. 9). Este registro complementa `docs/USO_IA.md`, que
describe el uso de IA en Release 1 y no se modifica.

## Normas del equipo

1. Cada sesión con IA añade una entrada a este fichero: fecha, herramienta, prompt literal, Issue, qué se generó y cómo se revisó.
2. Los prompts se copian **sin secretos** (credenciales, claves, tokens, API keys, IPs privadas de la instancia). Si un prompt los contenía, se sustituyen por `<OMITIDO>` y se indica.
3. Ningún cambio generado por IA se fusiona sin revisión del otro integrante y sin las pruebas en verde.
4. Antes de la entrega, ambos integrantes deben poder explicar cualquier línea del código ([#34](https://github.com/aggg15/Sistemas-Distribuidos/issues/34)).

## Plantilla de entrada

```markdown
### AAAA-MM-DD · Issue #N · Herramienta (modelo)
**Prompt:** (literal o enlace a la sección de prompts)
**Resultado:** qué generó o modificó la IA (ficheros, Issues, PR).
**Revisión humana:** quién revisó, qué se cambió y qué pruebas se ejecutaron.
```

## Registro

### 2026-11-17 · Planificación de Release 2 · Claude Code (Claude Opus 5.5)

**Prompt:** el prompt completo se reproduce en la sección «Prompt 1».

**Resultado:**

- Lectura del PDF de Release 2 (9 páginas, incluidas la Figura 1 y las capturas de OpenWeather) y análisis del repositorio en `main` (`07a4dbd`): código, documentación, workflow, scripts y pruebas (134 pruebas en verde con `kafka-python`).
- Creación en GitHub de 13 etiquetas nuevas (se reutilizaron `bug`, `documentation` y `enhancement`), 5 milestones, 34 Issues de tarea (#1–#34) y 10 épicas (#35–#44), con sub-issues y relaciones *blocked by*.
- Redacción de `docs/release2/REQUIREMENTS.md`, `ARCHITECTURE.md`, `IMPLEMENTATION_PLAN.md`, `DEPENDENCIES.md`, `TEST_PLAN.md`, este fichero y la sección de Release 2 del README.
- No se implementó ninguna funcionalidad de Release 2 ni se modificó código de Release 1.
- No se creó el tablero de GitHub Projects: el token de `gh` no tiene el permiso `project` (ver «Pendientes de la sesión»).

**Revisión humana:** pendiente. El equipo debe revisar especialmente las
decisiones técnicas de `ARCHITECTURE.md` §4 (Fernet, TLS sobre sockets, Front
en Python en lugar de Node.js, `wm.estado_red` en claro) antes de empezar los
Issues afectados.

**Pendientes de la sesión:**

- Tablero de Projects. Tras `gh auth refresh -s project`, se puede crear con:

  ```bash
  gh project create --owner aggg15 --title "Water Management · Release 2"
  # Añadir el campo Status con Backlog, Ready, In Progress, In Review, Done
  # desde la interfaz web (Settings del proyecto) y después:
  for n in $(seq 1 44); do
    gh project item-add <NUMERO_PROYECTO> --owner aggg15 \
      --url https://github.com/aggg15/Sistemas-Distribuidos/issues/$n
  done
  ```

### 2026-11-17 · Issue #24 · Claude Code (Claude Opus 5.5)

**Prompt:** «Por cual deberiamos empezar?» (respuesta: #24, luego #1 y #2) y, a
continuación, «Hazlo».

**Resultado:** PR #46. Job `tests` (Python 3.9 y 3.12) en
`.github/workflows/deploy.yml`, que se ejecuta en push a `main` y en pull
requests; el job `build` pasa a depender de él y solo publica en push a `main`.
Se actualizaron `README.md` y `docs/DESPLIEGUE_AWS.md`. Verificado en GitHub
Actions: en verde con el cambio, en rojo con una prueba rota a propósito
(commit revertido en el mismo PR) y de nuevo en verde tras el revert. `build`
aparece como *skipped* en los PR.

**Revisión humana:** pendiente (revisar el PR #46 y fusionarlo con *squash*).

### 2026-11-17 · Issues #1 y #2 · Claude Code (Claude Opus 5.5)

**Prompt:** «Haz lo que tengas que hacer» (tras proponer fusionar #45 y #46 y
continuar con #1 y #2).

**Resultado:** la IA intentó fusionar #46 y el permiso fue denegado, así que
#45 y #46 siguen abiertos. Se implementaron:

- PR #47 (#1): esquema de Release 2 con migración desde R1, tabla `auditoria`,
  métodos de registro, claves, alertas y auditoría; listados sin secretos;
  20 pruebas nuevas.
- PR #48 (#2): `common/seguridad.py` (PBKDF2, Fernet, contextos TLS),
  `common/certificados.py` y `scripts/generar_certificados.py` (en Python en
  lugar de openssl), `cryptography==50.0.2`, exclusiones en `.gitignore` y
  `.dockerignore`; 21 pruebas nuevas.

Batería completa en verde con Python 3.14 y 3.9.6 en ambas ramas.

**Revisión humana:** pendiente (PR #47 y #48).

### 2026-11-27 · Revisión de los PR y fusión · Claude Code (Claude Opus 5.5)

**Prompt:** «haz una revision completa del repositorio con lo que te comenté de
la segunda practica y que hemos subido a github como pr».

**Resultado:** revisión de los PR #45–#48 contra el PDF (sin cambios). Se
detectaron, entre otros: el Front público con órdenes, el socket Monitor ↔
Engine en `0.0.0.0`, `wm.estado_red` en claro, API_Central por HTTP,
`ssl.wrap_socket` en D2 y los permisos de las claves al regenerarlas.

### 2026-11-27 · Tutorial de API REST (Issues #3 y #22) · Claude Code (Claude Opus 5.5)

**Prompt:** «Nos han dado un documento nuevo de tutorial de servicios web API
REST, siguelo y adaptalo a la práctica, con todos los cambios necesario
incluido el github». Respuestas a las preguntas de la IA: módulos en Node.js =
«Registry + Front»; «Sí, fusionar #46→#45→#47→#48»; «Sí, fusiona #49». Durante
la sesión: «Los cambios los subes con mi usuario de github, no con el tuyo»
(desde entonces, sin `Co-Authored-By` de la IA en los commits).

**Resultado:**

- Fusionados #46, #45, #47 y #48. #48 incluye antes un arreglo: permisos 0600 al regenerar una clave.
- PR #49 (fusionado): runner `ubuntu-24.04`, porque `ubuntu-latest` (26.04) ya no tiene Python 3.9.
- PR #50 (abierto): reintentos al inicializar la BD (`database is locked` cuando CENTRAL y el Registry arrancan a la vez; visto en la CI).
- Rama `feat/r2-registry-front-node`: WM_Registry y WM_Front en Node.js + Express; `conectar_estacion` rechaza las estaciones dadas de baja; Dockerfiles y servicios de compose (perfil `release2`); job `tests-node` en GitHub Actions; colección de Postman; `docs/release2/TUTORIAL_API_REST.md`; actualización de ARCHITECTURE (D4 y D7 revisadas), REQUIREMENTS, IMPLEMENTATION_PLAN, DEPENDENCIES, TEST_PLAN, README e Issues #3 y #22.
- Verificado en local con Python 3.9.6 y 3.14 y Node.js 26, y con Docker Compose (central + registry + front).

**Revisión humana:** pendiente. Revisar en especial la decisión de dejar el
Front de solo consulta (ARCHITECTURE.md D7) y que la regla de alta está
escrita en Python (`alta_registry`) y en Node.js (`bd.js`).
### 2026-11-27 · Issue #6 · Claude Code (Claude Opus 5.5)

**Prompt:** «Te he subido una carpeta de para tener en cuenta la seguridad de
los sockets en python, tenlo en cuenta a la hora de resolver la práctica, haz
los cambios necesarios, si es necesario rehaz el commit, y dime que tengo que
hacer en pocas lineas, se claro y conciso». La carpeta es el ejemplo de
sockets seguros de la asignatura (`server.py`, `cliente.py` y un `cert.pem`),
que no se versiona.

**Resultado:** canal TLS entre CENTRAL y el Monitor siguiendo el ejemplo
(`SSLContext` + `wrap_socket`), pero verificando el certificado en el cliente
en lugar de `_create_unverified_context()`. Opciones `--cert/--key/--ca/--sin-tls`,
certificados montados en Docker y generados por `deploy/arrancar_aws.sh`,
`tests/test_tls_sockets.py` y `docs/release2/SOCKETS_SEGUROS.md`.

**Revisión humana:** pendiente. Se ejecutaron las pruebas con Python 3.9 y
3.14, CENTRAL y el Monitor reales por TLS en local y CENTRAL en Docker.

### 2026-11-29 · Revisión de #50–#52 e Issues #4, #7 y #8 · Claude Code (Claude Opus 5.5)

**Prompt:** «Tienes en C:\Users\Usuario\Desktop\Uni\SD los nuevos archivos para
esta practica y en el github los hitos para hacer. Primero analiza lo que hace
falta»; después «1, 2, 3 y 4, recuerda que los cambios en git los hago yo»
(1 = revisar y fusionar los PR abiertos, 2 = ruta de seguridad, 3 = ruta de
servicios, 4 = auditoría, despliegue y memoria).

**Resultado:**

- Revisión de los PR #50, #51 y #52: correctos; orden de fusión #50 → #52 → #51
  (el #50 arregla el `database is locked` que hacía fallar una prueba del #51).
  Dos fallos solo de Windows arreglados aquí: la prueba del EOT al parar CENTRAL
  (Windows responde con RST tras `shutdown(SHUT_RD)`; se omite en Windows) y dos
  pruebas de Node que no cerraban la BD (`EBUSY` al borrarla).
- #7: `AUTENTICAR#id#credencial` en CENTRAL con verificación PBKDF2, caducidad
  configurable (la guía pide «Tokens caducables»), clave Fernet única y estable
  por WS, auditoría `AUTH_OK`/`AUTH_KO`/`CLAVE_EMITIDA` con IP y `--sin-seguridad`
  para el modo R1.
- #4 y #8: menú del Monitor, cliente HTTPS del Registry, credencial en
  `data/ws_<ID>.cred`, entrega de la clave al Engine (`CLAVE#…`, `REVOCADA`).
- `tests/test_autenticacion.py` (17 pruebas). Prueba de extremo a extremo con
  los programas reales (Registry en Node.js, CENTRAL, Monitor y Engine): alta,
  autenticación, clave en el Engine, baja y nueva alta; ni la credencial ni la
  clave aparecen en los logs.

**Revisión humana:** pendiente.

### 2026-11-29 · Issues #9 y #10 · Claude Code (Claude Opus 5.5)

**Prompt:** «vale, pues seguimos» (continuar la ruta de seguridad con el
cifrado de Kafka y la revocación de claves).

**Resultado:**

- #9: sobre `{"ws_id", "cifrado"}` en `wm.ordenes`, `wm.eventos_ws` y las
  solicitudes de la WS; misma regla de rechazo en CENTRAL y en el Engine,
  mensajes de «no comprensibles»/«restablecida» solo en el cambio, auditoría
  `MENSAJE_RECHAZADO` y opción del menú del Engine para simular una clave errónea.
- #10: acción `REVOCAR` en el gestor y botón en el panel; `KO#CLAVE_REVOCADA`
  en el PING sin cerrar la sesión; el Monitor descarta la clave y espera a la
  opción 3 del menú.
- `tests/test_cifrado_kafka.py` (11 pruebas) y una prueba de extremo a extremo
  de la revocación con Monitor y CENTRAL reales por TLS.

**Revisión humana:** pendiente.

### 2026-11-29 · Issue #15 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, seguimos con el #15».

**Resultado:**

- Alerta climática en el núcleo de CENTRAL: indicador persistente separado del
  bloqueo y de la revocación, prioridad de estados que deja terminar el riego
  en curso, `motivo_fuera_servicio`, denegación con «Alerta climática»,
  órdenes `PARADA_CLIMA`/`REANUDAR_CLIMA` y auditoría.
- Engine: `suspendida_clima`, rechazo de riegos nuevos con motivo `CLIMA` y
  estado en el menú. Panel: motivo de fuera de servicio y alerta en el detalle.
- 6 pruebas nuevas en `tests/test_riegos.py` que cubren los criterios de
  aceptación del Issue (riego en curso, sin riego, cancelación, bloqueo
  manual que se mantiene, reinicio de CENTRAL).

**Revisión humana:** pendiente.

### 2026-11-29 · Issue #12 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, seguimos con el #12».

**Resultado:**

- `WM_Central/api_central.py`: enrutador por método y patrón de ruta sin
  dependencias de HTTP, con los recursos de estado, estaciones, operarios,
  riegos y eventos de la tabla de ARCHITECTURE.md §3.5. Une la BD (columnas
  públicas) con el estado en memoria de CENTRAL.
- `panel_web.py` sirve `/api/v1/…` además de las rutas de Release 1, con
  errores en JSON, `no-store` y CORS opcional (`WM_API_CORS_ORIGIN`).
  `panel_remoto.py` reenvía también estas consultas.
- `tests/test_api_central.py` (8 pruebas), incluida una que comprueba que ni
  la credencial, ni su hash, ni la clave aparecen en ninguna respuesta.

**Revisión humana:** pendiente.

### 2026-11-29 · Issue #17 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, seguimos con el #17».

**Resultado:**

- Rutas de WM_W en API_Central: `PUT`/`DELETE /alertas/{ws_id}` (idempotentes,
  llaman a `GestorRiegos.alerta_clima`), `PUT /clima/{ws_id}` y las consultas
  `GET /alertas` y `GET /clima`. El enrutador distingue ahora el método (405
  si la ruta existe con otro).
- Autenticación con `Authorization: Bearer <WM_W_TOKEN>` y `hmac.compare_digest`;
  los rechazos se auditan como `AUTH_KO` con la IP. Validación estricta del
  cuerpo.
- Una alerta para una estación que aún no se ha conectado se guarda en la BD.
- `docker-compose.yml` pasa a CENTRAL `WM_W_TOKEN`, `WM_API_CORS_ORIGIN` y
  `WM_SIN_SEGURIDAD`, que antes no llegaba al contenedor.
- 7 pruebas nuevas en `tests/test_api_central.py`.

**Revisión humana:** pendiente.

### 2026-11-29 · Issue #19 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, seguimos con el #19».

**Resultado:**

- `WM_W/openweather.py`: cliente de «Current weather data» por ciudad con
  `urllib` (sin dependencias nuevas). Pide la temperatura en Kelvin, como en el
  JSON del enunciado (p. 8), y la convierte a °C. Errores tipados (401, 404,
  429, caída o timeout, respuesta no válida) con mensajes propios que nunca
  incluyen la API key. Key desde `OPENWEATHER_API_KEY` o un fichero `*.key`.
  Prueba manual: `python WM_W/openweather.py "Alicante,ES"`.
- `.env.example` con los nombres de las variables, sin valores.
- `tests/test_openweather.py` (8 pruebas) contra un OpenWeather falso.

**Revisión humana:** pendiente.

### 2026-11-29 · Issue #20 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, seguimos con el #20».

**Resultado:**

- `WM_W/localizaciones.py`: ciudades por estación en `data/localizaciones.json`
  (fuera de Git), releídas cuando cambian la fecha de modificación o el tamaño
  del fichero y escritas de forma atómica. Un fichero con errores no borra las
  ciudades: se avisa una vez y se mantienen las anteriores.
- `WM_W/WM_W.py` (primera versión): menú para ver las estaciones de CENTRAL
  (`GET /api/v1/estaciones`) con su ciudad, asignar o cambiar una ciudad
  (comprobada antes en OpenWeather: si no existe no se guarda) y quitarla.
- `tests/test_localizaciones.py` (10 pruebas). Prueba manual del menú con la
  entrada redirigida, que destapó un carácter («→») que la consola de Windows
  no puede escribir.

**Revisión humana:** pendiente.

### 2026-11-29 · Issue #21 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, seguimos con el #21».

**Resultado:**

- `WM_W/WM_W.py`: ciclo cada 4 s en un hilo, una consulta por ciudad, regla de
  alerta (HELADA, NIEVE, LLUVIA), avisos a API_Central solo al cambiar (más un
  reenvío cada 60 s), tolerancia a fallos de OpenWeather y de CENTRAL y
  opción del menú «Ver últimas lecturas y alertas». Sin teclado (Docker sin
  `-it`) funciona sin menú.
- `scripts/wm_w.sh` y `scripts/wm_w.bat`; el `Dockerfile` copia `WM_W/`.
- `tests/test_wm_w.py` (11 pruebas), dos de ellas con el cliente HTTP real
  contra el servidor de API_Central de CENTRAL: la helada deja la estación
  FUERA_SERVICIO por CLIMA y el buen tiempo la restaura; con un token erróneo
  no cambia nada.

**Revisión humana:** pendiente.

### 2026-11-29 · Issue #23 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, seguimos con el #23».

**Resultado:**

- Dashboard del Front sobre API_Central v1: estaciones (estado y motivo,
  conexión, registro, token sin su valor, comunicación, alerta), riegos en
  curso, operarios, clima y alertas de WM_W, mensajes de WM_W, errores y
  avisos, todos los mensajes de CENTRAL y una sección de auditoría que
  aparecerá con #18. Indicador de WM_W según la última lectura recibida.
- Se mantiene la decisión D7: el Front es de solo consulta, aunque el Issue
  proponía acciones; las órdenes siguen en el panel de CENTRAL.
- 6 pruebas nuevas en `WM_Front/test/front.test.js` para las funciones de
  texto y filtrado del dashboard.
- Prueba en el navegador con una CENTRAL local (sin Kafka) y datos enviados
  por la API, incluida una ubicación y una ciudad con HTML, que se muestran
  como texto. Vista móvil sin desplazamiento horizontal de la página. La
  prueba destapó que la consulta a la auditoría, aún inexistente, daba un 404
  cada 2 s: ahora se reintenta cada 30 s.

**Revisión humana:** pendiente.

### 2026-11-29 · Issue #14 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, seguimos con el #14».

**Resultado:**

- `common/auditoria.py`: catálogo cerrado de acciones y orígenes, filtro de
  secretos (por nombre de campo y en textos), escritura en SQLite y en
  `data/auditoria.jsonl` con tolerancia a fallos de cada una y consulta con
  filtros.
- Los seis puntos que ya auditaban (CENTRAL, gestor de riegos y API_Central)
  pasan a usar el módulo. `gestionar_bd.py auditoria` admite `--accion`,
  `--ws` y `--desde`.
- `tests/test_auditoria.py` (11 pruebas): doble escritura, secretos, BD
  bloqueada, fichero no escribible, los dos a la vez y filtros.

**Revisión humana:** pendiente.

### 2026-11-29 · Issue #18 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, seguimos con el #18».

**Resultado:**

- CENTRAL audita conexiones y desconexiones, fugas, cambios de estado,
  bloqueos y activaciones, solicitudes, denegaciones, inicio y fin de riego,
  errores de Kafka y de BD y las órdenes del panel, con la IP del Monitor en
  los eventos de la WS (tabla en ARCHITECTURE.md §3.7).
- El FO añade su IP («declarada») a la `SOLICITUD`; CENTRAL la valida.
- `GET /api/v1/auditoria` con filtros; decisión D13 (pública, sin secretos).
- Prueba de punta a punta en `tests/test_auditoria.py` con CENTRAL, un
  Monitor por socket, el Engine simulado y solicitudes de FO: aparecen todos
  los eventos del enunciado, las IPs correctas y nada de telemetría.
- Al ejecutar las pruebas salieron dos problemas que ya están corregidos: la
  IP del FO se calculaba al crear el operario (resolver un nombre que no
  existe tardaba segundos; ahora se calcula en la primera solicitud) y una
  prueba borraba la BD mientras otro hilo aún escribía la auditoría (en
  Windows no se puede borrar un fichero abierto).

**Revisión humana:** pendiente.

### 2026-11-29 · Issue #27 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, seguimos con el #27».

**Resultado:**

- `docker-compose.yml`: WM_Registry y el Front salen del perfil `release2`;
  `docker compose up -d --build` levanta CENTRAL, Kafka, Registry y Front.
  CENTRAL y el Registry comparten el volumen `wm-datos` y `certs/` (solo
  lectura).
- `deploy/arrancar_aws.sh`: construye el Registry y el Front en la instancia
  (Docker Hub solo tiene la imagen de CENTRAL), recrea los tres servicios tras
  regenerar el certificado y muestra sus URLs; avisa si falta `WM_W_TOKEN`.
- La imagen de Python ya incluía `WM_W/` y `cryptography`; los `.dockerignore`
  de las carpetas de Node ya excluían `node_modules` y las pruebas.
- Sin Docker en el PC de desarrollo: comprobada la sintaxis del script y del
  compose; la prueba con contenedores queda pendiente de hacerla el equipo.

**Revisión humana:** pendiente.

### 2026-11-30 · Limpieza del repositorio e Issue #16 · Claude Code (Claude Opus 5.5)

**Prompt:** «Ahora si, revisa el estado del repositorio y que podemos hacer» y
«Empieza por la limpieza y luego la #16».

**Resultado:**

- Revisión del estado: se cerraron con comentario las Issues ya implementadas
  en el PR #53 (#4, #7–#10, #12, #14, #15, #17–#21, #27). La #23 sigue abierta
  porque falta la parte de acciones de control. Se borraron las ramas ya
  fusionadas y `origin/feat/r2-despliegue`, que era igual que `main`.
  `.gitignore` excluye los PDF y el ejemplo de clase `SocketsSegurosPython/`.
- API_Central: `PUT /estaciones/{ws_id}/estado`, `PUT /estaciones/estado`,
  `POST /riegos` (202) y `DELETE /estaciones/{ws_id}/clave` con
  `Authorization: Bearer <WM_API_TOKEN>`. Rechazos auditados como `AUTH_KO` y
  operaciones como `API_OPERACION` con la IP del cliente.
- `validar_orden` pasa a `api_central.py` para reutilizarla desde la API.
- `WM_API_TOKEN` en `.env.example`, `docker-compose.yml`, el aviso de
  `deploy/arrancar_aws.sh` y el arranque de CENTRAL.
- 10 pruebas nuevas en `tests/test_api_central.py` (sin token, token erróneo o
  de WM_W, validación, 404/409, efecto de cada operación, auditoría y que
  `/api/orden` de R1 sigue funcionando).

**Revisión humana:** pendiente.

### 2026-11-30 · Issue #25 · Claude Code (Claude Opus 5.5)

**Prompt:** «Vale pues vamos a seguir con la 25».

**Resultado:**

- Revisión de los casos SEC-01…SEC-13 del plan de pruebas frente a las
  pruebas existentes; la tabla de cobertura queda en `TEST_PLAN.md` §4.1.
- Hueco corregido: WM_Registry no auditaba los handshakes TLS fallidos (SEC-02
  pide el evento en el servidor). Ahora los registra como `AUTH_KO` con motivo
  `HANDSHAKE_TLS` y la IP, como CENTRAL.
- Pruebas nuevas: auditoría del handshake en Registry y CENTRAL (SEC-01,
  SEC-02), cinco credenciales erróneas (SEC-04), `INICIAR_RIEGO` inyectado en
  claro, con otra clave o manipulado no abre la válvula (SEC-08, SEC-09), byte
  modificado en CENTRAL (SEC-09) y búsqueda de secretos (SEC-12).
- `scripts/buscar_secretos.py`: ficheros prohibidos y patrones de secretos en
  los ficheros versionados y, con `--historial`, en todo el historial (0
  hallazgos en 60 commits).
- Procedimientos manuales M1–M5 (tcpdump, CA distinta, Kafka, historial, HTML
  en el Front) con la evidencia que hay que capturar.

**Revisión humana:** pendiente.

### 2026-12-03 · Issue #25 (evidencias manuales) · Claude Code (Claude Opus 5.5)

**Prompt:** «No puedes hacer tu las capturas?».

**Resultado:**

- Ejecución de los procedimientos M1–M5 con la parte cloud en Docker Compose
  y la estación WS-07 (Monitor y Engine) en local. Los cinco pasan.
- M1: `tcpdump` desde un contenedor en la red de CENTRAL y del Registry (en
  macOS hace falta `sudo` para capturar); `tshark` y búsqueda de textos
  sensibles en los bytes (0 apariciones).
- M5: captura del Front con Chrome sin interfaz y comprobación por DevTools
  (sin `<img>` ni `alert`).
- Evidencias, sin credenciales ni rutas locales, en
  `docs/release2/evidencias/seguridad/` (índice en su `README.md`).

**Revisión humana:** pendiente.

### 2026-12-05 · Cambio de Fernet a AES-256-GCM (#2, #9) · Claude Code (Claude Opus 5.5)

**Prompt:** «antes de tocar nada, el algoritmo que usamos tiene que ser uno de
estos y no fernet», con el PDF del temario de seguridad de la asignatura
(SD_Security), que da como algoritmos simétricos DES, 3DES, AES, ChaCha20 y RC4.

**Resultado:**

- `common/seguridad.py`: `generar_clave`, `cifrar` y `descifrar` pasan de
  Fernet a AES-256-GCM (`AESGCM` de `cryptography`) con la misma interfaz.
  Token `versión | instante | nonce | cifrado + etiqueta` en base64 URL, con
  versión e instante autenticados como datos asociados; nonce aleatorio de
  96 bits por mensaje. Las claves ya guardadas (32 bytes en base64) siguen
  valiendo.
- Pruebas nuevas en `tests/test_seguridad.py`: formato AES-256-GCM, cabecera
  autenticada, instante en el futuro, claves antiguas; la de contenido no JSON
  se rehace para que falle por el contenido y no por el formato.
- ARCHITECTURE.md (decisión D1 reescrita con la restricción del temario y la
  comparación de DES, 3DES, AES, ChaCha20 y RC4), DEPENDENCIES, TEST_PLAN e
  IMPLEMENTATION_PLAN actualizados.
- Pendiente: la evidencia M3 (`m3_consumidor.txt/.png`) muestra tokens Fernet
  (`gAAAA…`): hay que repetir la captura con la versión nueva.

**Revisión humana:** pendiente.

### 2026-12-05 · Issue #28 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, seguimos con el #28».

**Resultado:**

- `deploy/arrancar_aws.sh`: crea el `.env` a partir de `.env.example` si no
  existe, genera al azar `WM_W_TOKEN` y `WM_API_TOKEN` si están vacíos (sin
  mostrarlos) y deja el fichero con permisos 600. Probado en una carpeta
  temporal: la segunda ejecución no cambia nada.
- `scripts/comprobar_aws.py`: desde un PC del laboratorio comprueba Kafka
  (TCP), CENTRAL (handshake TLS con la CA del proyecto), API_Central, el
  Registry (HTTPS con la CA) y el Front, solo con consultas. Probado contra
  CENTRAL, Registry y Front reales en local (Kafka KO a propósito) y con una
  CA ajena (rechaza los certificados).
- `docs/release2/DESPLIEGUE_R2.md`: guía de la Release 2 (servicios y puertos,
  `t3.medium`, reglas 8443 y 8000, Elastic IP y por qué, secretos y a dónde
  copiarlos, comprobación, mantenimiento, paso desde la Release 1 y problemas
  habituales). Aviso en la guía de la Release 1.
- Los pasos en la consola de AWS (reglas, Elastic IP, ejecutar el script) los
  hace el equipo: no se pueden probar desde aquí.

**Revisión humana:** pendiente.

### 2026-12-05 · Issue #29 · Claude Code (Claude Opus 5.5)

**Prompt:** «sigue» (continuar con los scripts de los PCs del laboratorio).

**Resultado:**

- `scripts/pc2_estaciones.bat|.sh IP_AWS [FICHERO]`: comprueba la parte cloud
  (`comprobar_aws.py`) y abre el Monitor y el Engine de cada estación de
  `scripts/estaciones_caso_base.txt` (las mismas que da de alta `central.sh`),
  con los Engines en 9100, 9101...
- `scripts/pc1_oficina.bat|.sh IP_AWS [N]`: abre N operarios y WM_W y avisa si
  faltan el token de WM_W o la API key de OpenWeather.
- `scripts/ventanas.sh`: abre ventanas en los terminales habituales de Linux o
  muestra el comando si no hay ninguno. `parar_local.bat` cierra por prefijo
  (cualquier estación, operario y WM_W).
- Los scripts de cada módulo (`monitor`, `engine`, `operario`, `wm_w`) ya
  servían para la Release 2: el Monitor toma el Registry de `https://IP:8443`
  y la CA de `certs/ca.pem`.
- `docs/release2/LABORATORIO_R2.md`: preparación de cada PC, secretos de
  WM_W, alta de las estaciones, ciudades para la demostración, orden de
  arranque y problemas habituales.
- Comprobado: sintaxis de los `.sh`, el bucle del `.bat` con una copia que
  escribe los comandos en lugar de abrir ventanas (4 estaciones, ubicaciones
  con espacios, puertos 9100–9103) y el aviso sin terminal gráfico. El
  arranque real en dos PCs del laboratorio queda para el #30.

**Revisión humana:** pendiente.

### 2026-12-05 · Issue #31 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, sigue» (documentación técnica de la Release 2).

**Resultado:**

- `docs/release2/API.md`: referencia final de API_Central (consultas,
  operaciones con `WM_API_TOKEN`, rutas de WM_W y rutas de la Release 1),
  WM_Registry y Front, sacada del código (`api_central.py`, `app.js` de cada
  servicio): rutas, cuerpos, respuestas, códigos de error y ejemplos con curl.
- `README.md` reescrito para la Release 2: qué hace cada parte, estructura con
  los módulos nuevos, requisitos (Python, Node.js, Docker), puesta en marcha
  (cloud, PCs del laboratorio y módulo a módulo), pruebas de Python y de Node
  y un índice único de la documentación de las dos releases.
- Comprobado que todos los enlaces locales del README y de las guías nuevas
  apuntan a ficheros que existen.
- Queda la revisión cruzada de la documentación por los dos integrantes.

**Revisión humana:** pendiente.

### 2026-12-05 · Prueba con contenedores del #27 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está instalado, prueba el docker compose» (tras instalar
Docker Desktop; antes hubo que activar la plataforma de máquina virtual y el
hipervisor de Windows, que hizo el integrante como administrador).

**Resultado** (Docker 29.10.1, certificado de prueba para `localhost`, sin `.env`):

- `docker compose up -d --build` construye las tres imágenes y levanta
  CENTRAL, Kafka, WM_Registry y Front; ninguno se reinicia.
  `scripts/comprobar_aws.py localhost`: los cinco puertos `[OK]` (TLS 1.3).
- Escenario de punta a punta contra los contenedores con un Monitor y un
  Engine reales en el PC: alta en el Registry por HTTPS, autenticación TLS en
  CENTRAL, clave entregada al Engine, riego de 10 s ordenado desde el panel,
  visto en API_Central y a través del Front, y cerrado en la BD (TIEMPO,
  2,31 L). En Kafka, `wm.ordenes` lleva `{"ws_id", "cifrado": "AQAAAAB…"}`
  (token AES-256-GCM, nada en claro). La auditoría recoge toda la secuencia.
- Observación para el #30: en Docker Desktop (Windows) la IP auditada es la
  de la puerta de enlace de Docker (172.18.0.1); en la instancia de AWS
  (Linux) debe verse la IP real del cliente.

**Revisión humana:** pendiente.

### 2026-12-05 · Issue #26 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, sigue con el #26».

**Resultado:**

- `tests/test_e2e.py`: escenarios INT-01…INT-12 y REG-02…REG-07 con los
  componentes reales (CENTRAL con TLS, Kafka, Registry y Front en Docker;
  estaciones, operarios y WM_W en el PC; OpenWeather simulado). Cada escenario
  usa sus propias estaciones. Se omite sin `WM_E2E=1`.
- `scripts/pruebas_e2e.py`: levanta una pila aparte (`-p wm-e2e`) con la BD
  vacía y tokens aleatorios, espera a `comprobar_aws.py`, ejecuta las pruebas
  y borra la pila.
- **Fallo real encontrado (REG-05):** al pararse CENTRAL de forma ordenada
  (`docker stop`, reinicio, actualización en AWS) se cerraban las sesiones de
  los Monitores como si hubieran caído y se cortaban los riegos en curso con
  `DESCONEXION`, en contra de DISENO.md §10. Corregido: `SesionMonitor` recibe
  el aviso de parada de CENTRAL y en ese caso no corta el riego (lo recupera al
  volver). Prueba unitaria nueva en `tests/test_riegos.py`.
- Resultado final: 324 pruebas unitarias OK y E2E 14 de 14 en 117 s
  (registrado en TEST_PLAN §7).

**Revisión humana:** pendiente.

### 2026-12-05 · Revisión contra la guía de corrección de la Release 2 · Claude Code (Claude Opus 5.5)

**Prompt:** «ya está subido, sigue» (preparación de la demostración, #34). Antes
de escribir el guion se contrastó el código con
`Practica_SD_WaterManagement_2026_2027_Release2_GuiaCorreccion.pdf`.

**Resultado** (huecos encontrados y corregidos):

- «WS X no disponible. WS fuera de servicio.»: el texto de la denegación pasa a
  ser `WS-04 no disponible. WS fuera de servicio (Alerta climática | bloqueo
  manual | clave revocada).` (CENTRAL, Front y FO).
- «Imposible acceder al clima. Conexión con OpenWeather no disponible.»: WM_W
  comunica a API_Central la falta de datos (`PUT /clima/{ws_id}` con `error`);
  CENTRAL lo avisa una vez y otra al recuperarse; el Front lo muestra en la
  tabla del clima y en sus mensajes. Prueba nueva en `tests/test_api_central.py`.
- «Todos ellos con Docker»: `scripts/wm_w.bat|.sh` ejecutan WM_W en el contenedor
  del proyecto con `data/` montada (secretos y ciudades editables en caliente);
  Python solo si no hay Docker. Probado con la imagen local.
- Esa prueba destapó que un `localizaciones.json`, `wm_w.token` u
  `openweather.key` guardado con BOM (Bloc de notas, PowerShell) no se leía bien:
  WM_W los lee ahora con `utf-8-sig`. Dos pruebas nuevas.
- Pendiente de decidir con el equipo: la carpeta `prompts/` que pide la guía en
  la estructura del repositorio.

**Revisión humana:** pendiente.

## Prompts

### Prompt 1 · Planificación de Release 2 (2026-11-17)

````markdown
# PROMPT — Análisis, descomposición y planificación de Water Management Release 2

## 1. Rol y objetivo

Actúa como un **arquitecto de software sénior, ingeniero de sistemas distribuidos y gestor técnico de proyectos**, especializado en Python, REST, seguridad, Docker, Kafka, SQLite, despliegues cloud y GitHub.

Tienes acceso al sistema de archivos del proyecto actual, su código fuente, documentación, historial de Git y repositorio remoto de GitHub.

Tu objetivo es analizar el documento `Practica_SD2627_WaterManagement_Release2.pdf`, contrastarlo exhaustivamente con el proyecto existente de Water Management (Release 1) y **convertir todos los requisitos de la Release 2 en un plan de desarrollo estructurado, trazable y publicado en GitHub**.

No debes implementar las nuevas funcionalidades todavía. Tu tarea inicial es exclusivamente de análisis, planificación, organización y documentación.

## 2. Análisis del proyecto actual

Antes de procesar los requisitos de la Release 2:

1. Explora recursivamente el repositorio.
2. Identifica todos los módulos existentes y sus responsabilidades.
3. Analiza la arquitectura y las comunicaciones entre componentes.
4. Examina el sistema de sockets, Kafka, SQLite y cualquier API existente.
5. Identifica los mecanismos de autenticación, configuración, persistencia y gestión de errores.
6. Examina Docker, Docker Compose, GitHub Actions y los procedimientos de despliegue.
7. Lee el README, documentación técnica y pruebas existentes.
8. Revisa las ramas, los commits relevantes y los Issues ya abiertos.
9. Identifica las funcionalidades de Release 1 que deben conservarse.

No presupongas que una funcionalidad está implementada por el simple hecho de existir un archivo o una clase.

**Distingue entre implementación existente, implementación parcial, funcionalidad no implementada y funcionalidad que requiere verificación.**

No modifiques ni elimines funcionalidades de Release 1.

## 3. Lectura exhaustiva del enunciado

Lee íntegramente el archivo:

`Practica_SD2627_WaterManagement_Release2.pdf`

Debes analizar sus nueve páginas, incluyendo diagramas, imágenes, notas, condiciones obligatorias, funcionalidades opcionales, requisitos de despliegue y entregables.

Presta especial atención a:

- WM_Registry: registro, baja y autenticación de estaciones mediante REST y canal seguro.
- WM_Central: autenticación, gestión y revocación de claves, control de estaciones y auditoría.
- WM_WS_M y WM_WS_E: registro seguro, autenticación y cifrado de mensajes.
- API_Central: exposición de operaciones REST y recepción de alertas meteorológicas.
- WM_W: integración con OpenWeather, consulta cada cuatro segundos y gestión de alertas.
- Front: dashboard web conectado a API_Central.
- Persistencia y compatibilidad con los componentes existentes.
- Despliegue distribuido entre cloud y dos equipos de laboratorio.
- Documentación, evidencias y memoria de prácticas.

No confundas requisitos obligatorios con mejoras opcionales.

Cada requisito deberá tener una referencia precisa a su página y apartado del PDF.

## 4. Matriz de trazabilidad

Genera un archivo:

`docs/release2/REQUIREMENTS.md`

Incluye una tabla con:

| ID | Requisito | Página PDF | Módulo | Estado actual | Prioridad | Issue |
|---|---|---|---|---|---|---|
| R2-001 | Descripción | Página | Componente | Estado | Prioridad | Referencia |

Los identificadores deben ser únicos y estables.

Estados permitidos:

- Implementado y verificado.
- Implementado parcialmente.
- Pendiente.
- Requiere investigación.
- No aplicable, con justificación.

Distingue los requisitos obligatorios de los opcionales.

No omitas ningún requisito funcional, técnico, de seguridad, despliegue o evaluación.

## 5. Descomposición en tareas

Divide la Release 2 en **épicas, tareas y subtareas**, organizadas por componentes y dependencias técnicas.

Como mínimo, contempla estas épicas:

### Épica 1 — WM_Registry
Registro y baja de estaciones, API REST, comunicación segura, generación y entrega de credenciales.

### Épica 2 — Autenticación y seguridad
Autenticación de estaciones, claves simétricas individuales, cifrado de mensajes, revocación y renovación de claves.

### Épica 3 — WM_Central
Adaptaciones del núcleo, integración de servicios, control de estaciones y compatibilidad con Release 1.

### Épica 4 — API_Central
Endpoints REST, consultas del estado del sistema, operaciones de control e integración con otros módulos.

### Épica 5 — Weather Control Office
Integración con OpenWeather, modificación dinámica de localizaciones, detección de lluvia y heladas, suspensión y restauración de estaciones.

### Épica 6 — Frontend
Dashboard web, monitorización de estaciones, operarios, riegos, autenticación, clima, errores y alertas.

### Épica 7 — Auditoría
Registro estructurado de eventos operacionales y de seguridad, identificación del origen, fecha, acción y parámetros relevantes.

### Épica 8 — Integración y pruebas
Pruebas unitarias, integración, escenarios completos, recuperación de errores y regresión de Release 1.

### Épica 9 — Despliegue distribuido
Despliegue cloud, configuración de equipos de laboratorio, conectividad, variables de entorno y validación de la arquitectura completa.

### Épica 10 — Documentación y entrega
Memoria técnica, guía de despliegue, capturas, código fuente, documentación de IA y preparación de la evaluación.

Puedes dividir, combinar o ampliar estas épicas si la arquitectura real lo justifica.

## 6. Creación de GitHub Issues

Utiliza GitHub CLI (`gh`), la API de GitHub o las herramientas disponibles para publicar la planificación en el repositorio remoto existente.

No crees un repositorio nuevo.

Por cada tarea, crea un Issue independiente con la siguiente estructura:

**Título:**
`[R2][MÓDULO] Descripción concreta de la tarea`

**Contenido:**

### Objetivo
Qué se pretende conseguir y por qué es necesario.

### Referencia al enunciado
Página, apartado y requisito identificado.

### Estado actual
Qué existe en el repositorio y qué falta por desarrollar.

### Implementación prevista
Descripción técnica de los cambios necesarios, incluyendo los componentes y archivos afectados cuando puedan identificarse.

### Subtareas
Checklist de actividades concretas, verificables y suficientemente pequeñas.

### Criterios de aceptación
Condiciones objetivas que permiten considerar la tarea completada.

### Pruebas necesarias
Pruebas unitarias, de integración, seguridad o despliegue que correspondan.

### Dependencias
Otros Issues que deben completarse previamente.

### Riesgos
Posibles problemas de compatibilidad, seguridad o integración.

### Estimación
Complejidad relativa: baja, media, alta o muy alta.

### Clasificación
Obligatorio u opcional.

Cada Issue debe ser suficientemente independiente para que otro agente de IA pueda implementarlo sin tener que reinterpretar todo el enunciado.

No generes tareas duplicadas ni Issues excesivamente genéricos.

## 7. Organización de GitHub

Organiza los Issues mediante:

**Milestones:**
- Release 2 — Arquitectura y seguridad
- Release 2 — Servicios REST
- Release 2 — Meteorología y frontend
- Release 2 — Integración y pruebas
- Release 2 — Despliegue y entrega

**Labels:**
- `release-2`
- `backend`
- `frontend`
- `security`
- `rest-api`
- `weather`
- `database`
- `testing`
- `deployment`
- `documentation`
- `bug`
- `enhancement`
- `mandatory`
- `optional`
- `blocked`

Reutiliza los labels y milestones existentes cuando corresponda.

Si GitHub Projects está disponible, organiza las tareas en un tablero con los estados:

`Backlog → Ready → In Progress → In Review → Done`

No elimines ni alteres Issues, milestones o proyectos anteriores.

## 8. Plan de implementación

Genera:

`docs/release2/IMPLEMENTATION_PLAN.md`

Debe incluir:

1. Resumen de la arquitectura existente.
2. Arquitectura objetivo de Release 2.
3. Diagrama Mermaid de componentes y comunicaciones.
4. Orden de implementación recomendado.
5. Dependencias entre módulos.
6. Ruta crítica del proyecto.
7. Riesgos técnicos.
8. Estrategia de pruebas.
9. Estrategia de despliegue.
10. Checklist final de evaluación.

Prioriza las tareas considerando dependencias, complejidad y riesgo de integración.

La fecha de entrega indicada en el PDF corresponde a la semana del 13 de diciembre de 2026.

No inventes fechas intermedias como si fueran oficiales.

## 9. Compatibilidad y decisiones técnicas

Respeta las tecnologías ya utilizadas en el proyecto siempre que permitan cumplir el enunciado.

No introduzcas frameworks, servicios cloud o dependencias nuevas sin justificar su necesidad.

Para cualquier decisión técnica relevante, documenta:

- Alternativas consideradas.
- Solución recomendada.
- Ventajas e inconvenientes.
- Impacto sobre Release 1.
- Riesgos de seguridad.
- Complejidad de implementación.

Especialmente, analiza el mecanismo de cifrado simétrico, el intercambio seguro de claves, la gestión de credenciales y las comunicaciones entre servicios.

No publiques credenciales, claves privadas, tokens ni secretos en GitHub.

## 10. Documentación de la planificación

Crea también:

`docs/release2/ARCHITECTURE.md`

`docs/release2/DEPENDENCIES.md`

`docs/release2/TEST_PLAN.md`

`docs/release2/AI_USAGE.md`

El último archivo deberá registrar el uso de este prompt y la intervención de IA, dado que el enunciado exige documentar los prompts utilizados.

Actualiza el README principal para incorporar una sección de Release 2, enlazando la documentación y los Issues correspondientes.

No sobrescribas documentación existente de Release 1.

## 11. Publicación en GitHub

Antes de publicar:

1. Comprueba el estado de Git y la rama activa.
2. Verifica el repositorio remoto.
3. Comprueba permisos de escritura.
4. Busca Issues existentes para evitar duplicados.
5. Prepara los documentos de planificación.
6. Valida los enlaces y referencias.

Después:

1. Crea los labels necesarios.
2. Crea los milestones.
3. Publica los Issues.
4. Establece las referencias de dependencia.
5. Publica la documentación mediante una rama específica y un Pull Request.
6. No hagas merge automáticamente a la rama principal.
7. Verifica que todos los Issues y documentos sean accesibles.

No utilices `push --force`, no borres ramas y no modifiques secretos ni configuraciones de producción.

Si alguna operación requiere permisos que no tienes, informa de ello y prepara los comandos necesarios, sin afirmar que se ha realizado.

## 12. Informe final obligatorio

Al finalizar, presenta:

- Resumen de la arquitectura encontrada.
- Número de requisitos identificados.
- Número de requisitos ya implementados, parciales y pendientes.
- Número de épicas y tareas creadas.
- Enlaces a los Issues y milestones.
- Enlace al Pull Request de documentación.
- Principales dependencias técnicas.
- Riesgos críticos.
- Orden de implementación recomendado.
- Primera tarea que debería desarrollarse.

Incluye una tabla que relacione todos los requisitos de Release 2 con sus Issues correspondientes.

**Condición fundamental:** no declares completada la planificación hasta haber comprobado que todos los requisitos obligatorios del PDF tienen cobertura, que no existen duplicados y que los enlaces publicados funcionan.

## 13. Restricción final

En esta ejecución NO debes programar la Release 2.

Tu responsabilidad es dejar el proyecto completamente analizado, dividido, documentado y organizado en GitHub para que las futuras sesiones de desarrollo puedan resolver las tareas una a una, de forma incremental, verificable y sin romper Release 1.

La implementación comenzará únicamente cuando se seleccione expresamente un Issue concreto.
````
