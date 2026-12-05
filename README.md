# Sistemas Distribuidos · Water Management

Práctica de Sistemas Distribuidos del curso 2026/27. Una red de estaciones de
riego (WS) se coordina desde WM_Central mediante sockets TCP (protocolo
`<STX>DATOS<ETX><LRC>`), Kafka y SQLite. La Release 2 añade una arquitectura
orientada a servicios y seguridad:

- **WM_Registry** (Node.js + Express): alta y baja de estaciones por HTTPS.
- **Autenticación** de las estaciones en CENTRAL por sockets **TLS** con la
  credencial del Registry, y una **clave AES-256** única por estación con la
  que se **cifran** (AES-256-GCM) todos los mensajes de Kafka entre CENTRAL y
  las estaciones. Las claves se pueden revocar desde CENTRAL.
- **API_Central** (REST) para consultar el estado, dar órdenes con token y
  recibir las alertas de WM_W.
- **WM_W**: consulta el clima de OpenWeather cada 4 s y suspende las
  estaciones con helada, lluvia o nieve.
- **Front** (Node.js + Express): dashboard público de solo consulta.
- **Auditoría** estructurada de todos los eventos, con IP y sin secretos.

La parte cloud (CENTRAL + API_Central, Kafka, Registry y Front) se despliega en
AWS; las estaciones (PC2), los operarios y WM_W (PC1) en el laboratorio.

## Estructura

| Ruta | Contenido |
| --- | --- |
| `WM_Central/WM_Central.py` | CENTRAL: sockets TLS con los Monitores, autenticación, Kafka cifrado y SQLite. |
| `WM_Central/gestor_riegos.py` | Ciclo de riego: autorizar, seguir, cortar y cerrar cada riego; bloqueos, revocación y alertas climáticas. |
| `WM_Central/api_central.py` | API_Central v1 (REST): consultas, operaciones con token, alertas y clima de WM_W, auditoría. |
| `WM_Central/panel_web.py`, `WM_Central/panel/` | Servidor HTTP de CENTRAL (8080): panel web y API_Central. |
| `WM_WS/WM_WS_M.py` | Monitor de la estación: menú de alta y baja en el Registry, autenticación TLS, latidos, salud del Engine. |
| `WM_WS/WM_WS_E.py` | Engine de la estación: electroválvula, caudalímetro, cifrado de sus mensajes y averías simuladas. |
| `WM_FO/WM_FO.py` | Aplicación del operario: solicitudes manuales o desde fichero. |
| `WM_W/` | Weather Control Office: cliente de OpenWeather, ciudades en caliente y ciclo de alertas. |
| `WM_Registry/` | WM_Registry (Node.js + Express): alta y baja de estaciones por HTTPS. |
| `WM_Front/` | Front web (Node.js + Express): dashboard de solo consulta sobre API_Central. |
| `common/` | Código compartido: protocolo, Kafka, SQLite, seguridad (TLS, credenciales, AES-256-GCM) y auditoría. |
| `scripts/` | Arranque por módulo y por PC, certificados, gestión de la BD, comprobación de AWS. |
| `tests/` | Pruebas automáticas de Python (`python -m unittest`). |
| `deploy/`, `Dockerfile`, `docker-compose.yml` | Contenedores y despliegue en AWS. |
| `docs/` | Diseño, protocolos, API, seguridad, despliegue y evidencias. |
| `anexo-sockets/` | Ejercicio inicial de sockets (protocolo distinto, solo referencia). |

## Requisitos

- **Python 3.9 o posterior** y `pip install -r requirements.txt` (kafka-python
  y cryptography). WM_W solo usa la biblioteca estándar.
- **Node.js 22.13 o posterior** para WM_Registry y el Front (`npm ci` en cada
  carpeta), o Docker.
- **Docker** (opcional en local, necesario en AWS): `docker compose` levanta
  toda la parte cloud.

Los programas se lanzan desde la raíz del repositorio. Todos los parámetros
(IP, puertos, IDs) se pasan por argumentos o variables de entorno; `--help`
muestra las opciones de cada uno. Los secretos (tokens, API key, certificados)
nunca van en Git: `.env` (ver `.env.example`), `data/` y `certs/`.

## Puesta en marcha

**Parte cloud.** En AWS: `bash scripts/central.sh IP_AWS` en la instancia
([guía de despliegue](docs/release2/DESPLIEGUE_R2.md)). En local, con Docker:

```bash
python scripts/generar_certificados.py localhost     # crea certs/ (CA y servidor)
docker compose up -d --build                         # CENTRAL, Kafka, Registry y Front
python scripts/comprobar_aws.py localhost            # comprueba los cinco puertos
```

**PCs del laboratorio** ([guía](docs/release2/LABORATORIO_R2.md)), con
`certs/ca.pem` copiado de la parte cloud:

```bash
scripts/pc2_estaciones.sh IP_AWS      # PC2: Monitor y Engine de cada estación
scripts/pc1_oficina.sh IP_AWS         # PC1: operarios y WM_W
```

(En Windows, los mismos scripts con `.bat`.) En cada Monitor, la opción 1 del
menú da de alta la estación en el Registry; después se autentica sola en
CENTRAL. El Front está en `http://IP_AWS:8000` y el panel de CENTRAL en
`http://IP_AWS:8080`.

**Módulo a módulo**, cada uno en su terminal (`KAFKA` es `ip:9092`):

```bash
python WM_WS/WM_WS_M.py CENTRAL 9999 WS-04 "River Park" --puerto-engine 9100
python WM_WS/WM_WS_E.py KAFKA localhost 9100
python WM_FO/WM_FO.py KAFKA FO1 --fichero WM_FO/peticiones_ejemplo.txt
python WM_W/WM_W.py --api http://CENTRAL:8080
python scripts/gestionar_bd.py estacion WS-04 "River Park"   # altas en la BD de CENTRAL
python scripts/gestionar_bd.py auditoria --accion AUTH_KO     # consultar la auditoría
```

## Pruebas

```bash
python -m unittest -v                  # Python: CENTRAL, WS, FO, WM_W, seguridad, auditoría
cd WM_Registry && npm ci && npm test   # WM_Registry
cd WM_Front && npm ci && npm test      # Front
```

GitHub Actions ejecuta las pruebas de Python (3.9 y 3.12) y de Node.js (22 y
24) en cada push a `main` y en cada pull request; la imagen de Docker Hub solo
se publica si pasan. `python scripts/buscar_secretos.py` comprueba que no haya
secretos en los ficheros versionados.

## Documentación

**Release 2**

- [Referencia de las API REST](docs/release2/API.md): API_Central, WM_Registry y Front.
- [Arquitectura y decisiones técnicas](docs/release2/ARCHITECTURE.md): contratos de sockets, Kafka cifrado y API; algoritmo de cifrado (AES-256-GCM), auditoría, secretos.
- [Sockets seguros (TLS)](docs/release2/SOCKETS_SEGUROS.md).
- [Despliegue en AWS](docs/release2/DESPLIEGUE_R2.md) y [PCs del laboratorio](docs/release2/LABORATORIO_R2.md).
- [Plan de pruebas](docs/release2/TEST_PLAN.md) y [evidencias de seguridad](docs/release2/evidencias/seguridad/README.md).
- [Requisitos y trazabilidad](docs/release2/REQUIREMENTS.md), [plan de implementación](docs/release2/IMPLEMENTATION_PLAN.md) y [dependencias](docs/release2/DEPENDENCIES.md).
- [Adaptación del tutorial de API REST con Node.js](docs/release2/TUTORIAL_API_REST.md).
- [Uso de IA y prompts](docs/release2/AI_USAGE.md).

**Release 1** (sigue vigente en lo que no cambia la Release 2)

- [Diseño](docs/DISENO.md): estados, mensajes, ciclo de riego y resiliencia.
- [Comunicaciones](docs/COMUNICACIONES.md): protocolo de sockets CENTRAL–Monitor.
- [Persistencia](docs/PERSISTENCIA.md): esquema SQLite y administración.
- [Despliegue en AWS de la Release 1](docs/DESPLIEGUE_AWS.md): crear y preparar la instancia.
- [Pruebas de SQLite y Kafka](docs/PRUEBAS_SQLITE_KAFKA.md).

**Seguimiento en GitHub:**
[Issues de Release 2](https://github.com/aggg15/Sistemas-Distribuidos/issues?q=label%3Arelease-2),
[épicas](https://github.com/aggg15/Sistemas-Distribuidos/issues?q=label%3Aepic) y
[milestones](https://github.com/aggg15/Sistemas-Distribuidos/milestones).
