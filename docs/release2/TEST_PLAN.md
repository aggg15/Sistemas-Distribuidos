# Release 2 · Plan de pruebas

## 1. Punto de partida

- Batería de R1: `python -m unittest` → **134 pruebas OK** (17/11/2026, `main` en `07a4dbd`, con `kafka-python` instalado; sin él se omiten 61).
- Guía manual de R1: `docs/PRUEBAS_SQLITE_KAFKA.md` (P01–P16) y escenarios de caída de `docs/DISENO.md` §10, verificados el 29/10/2026 con Kafka 3.9.1.
- CI: actualmente no ejecuta pruebas; lo corrige [#24](https://github.com/aggg15/Sistemas-Distribuidos/issues/24).

## 2. Niveles y herramientas

| Nivel | Herramienta | Entorno | Cuándo |
|---|---|---|---|
| Unitarias | `unittest` (como en R1) y `node --test` (Registry y Front) | Sin red externa: servidores en hilo y puerto 0, BD temporal, OpenWeather simulado | Cada PR (CI) |
| Seguridad | `unittest` + pruebas manuales (`tcpdump`/Wireshark, `kafka-console-consumer`, `curl`) | Local | Al cerrar [#9](https://github.com/aggg15/Sistemas-Distribuidos/issues/9), [#10](https://github.com/aggg15/Sistemas-Distribuidos/issues/10) y antes del despliegue |
| Integración | `docker compose` + scripts | Local, todos los módulos | Fase 5 y antes de cada despliegue |
| Regresión R1 | Batería completa + escenarios de caída | Local y AWS | Cada fase |
| Despliegue | Checklist ([IMPLEMENTATION_PLAN.md §10](IMPLEMENTATION_PLAN.md#10-checklist-final-de-evaluación)) | Cloud + PC1 + PC2 | [#30](https://github.com/aggg15/Sistemas-Distribuidos/issues/30) |

Reglas: ninguna prueba usa la API key real de OpenWeather ni secretos reales;
los certificados de prueba se generan en directorios temporales; las pruebas
que necesitan Kafka real se omiten (como en R1) si no está disponible.

## 3. Pruebas unitarias por tarea

| Tarea | Fichero previsto | Casos mínimos |
|---|---|---|
| [#1](https://github.com/aggg15/Sistemas-Distribuidos/issues/1) | `tests/test_base_datos_r2.py` | Migración desde esquema R1; alta, baja, re-alta; claves; alerta |
| [#2](https://github.com/aggg15/Sistemas-Distribuidos/issues/2) | `tests/test_seguridad.py` | Hash/verificación; AES-256-GCM ida y vuelta; cabecera autenticada; manipulación; clave errónea; TTL; handshake TLS |
| [#3](https://github.com/aggg15/Sistemas-Distribuidos/issues/3) | `WM_Registry/test/*.test.js` (`npm test`) y `tests/test_registry.py` | PUT/GET/DELETE/POST; 400/401/404/409/413; altas simultáneas; auditoría; hash verificable desde Python y viceversa; HTTPS real con la CA del proyecto, otra CA y HTTP plano rechazados; espera a que CENTRAL cree la BD. Manual: colección de Postman |
| [#4](https://github.com/aggg15/Sistemas-Distribuidos/issues/4), [#8](https://github.com/aggg15/Sistemas-Distribuidos/issues/8) | `tests/test_monitor.py` | Cliente Registry; fichero de credencial; AUTENTICAR; CLAVE/REVOCADA al Engine |
| [#6](https://github.com/aggg15/Sistemas-Distribuidos/issues/6), [#7](https://github.com/aggg15/Sistemas-Distribuidos/issues/7) | `tests/test_comunicaciones.py` | Canal sobre TLS; motivos de KO; claves distintas por WS |
| [#9](https://github.com/aggg15/Sistemas-Distribuidos/issues/9) | `tests/test_riegos.py`, `tests/test_engine.py` | Sobres cifrados en ambos sentidos; descarte de mensajes inválidos |
| [#10](https://github.com/aggg15/Sistemas-Distribuidos/issues/10) | `tests/test_revocacion.py` | Revocar → FUERA_SERVICIO → reautenticar con clave nueva |
| [#14](https://github.com/aggg15/Sistemas-Distribuidos/issues/14), [#18](https://github.com/aggg15/Sistemas-Distribuidos/issues/18) | `tests/test_auditoria.py` | Campos, filtro de secretos, consulta, tolerancia a fallos |
| [#15](https://github.com/aggg15/Sistemas-Distribuidos/issues/15) | `tests/test_riegos.py`, `tests/test_engine.py` | Alerta con y sin riego; cancelación; combinación con bloqueo |
| [#12](https://github.com/aggg15/Sistemas-Distribuidos/issues/12), [#16](https://github.com/aggg15/Sistemas-Distribuidos/issues/16), [#17](https://github.com/aggg15/Sistemas-Distribuidos/issues/17) | `tests/test_api_central.py` | Cada endpoint; tokens; CORS; compatibilidad con `/api/estado` |
| [#19](https://github.com/aggg15/Sistemas-Distribuidos/issues/19), [#20](https://github.com/aggg15/Sistemas-Distribuidos/issues/20), [#21](https://github.com/aggg15/Sistemas-Distribuidos/issues/21) | `tests/test_wm_w.py` | JSON de la p. 8; unidades; errores 401/404/429; recarga de fichero; detección de cambios |
| [#22](https://github.com/aggg15/Sistemas-Distribuidos/issues/22) | `WM_Front/test/front.test.js` (`npm test`) | Proxy de GET; 405 en POST/PUT/DELETE; 502 con API_Central caída; cabeceras de seguridad; sin `innerHTML` |

## 4. Casos de seguridad (SEC) — [#25](https://github.com/aggg15/Sistemas-Distribuidos/issues/25)

| ID | Caso | Resultado esperado | Req. |
|---|---|---|---|
| SEC-01 | Alta en el Registry por HTTP plano | Conexión rechazada | R2-010 |
| SEC-02 | Monitor con CA distinta contra Registry y CENTRAL | Handshake fallido, error claro, evento auditado en servidor | R2-010, R2-031 |
| SEC-03 | Captura de tráfico durante alta y autenticación | Ningún ID, credencial ni clave en claro | R2-031 |
| SEC-04 | `AUTENTICAR` con credencial errónea (×5) | `KO#CREDENCIAL_INVALIDA` y 5 eventos `AUTH_KO` con IP | R2-014, R2-026 |
| SEC-05 | WS sin alta / dada de baja | `KO#WS_NO_REGISTRADA` / `KO#WS_DADA_DE_BAJA` | R2-008 |
| SEC-06 | Dos WS autenticadas | Claves distintas | R2-015 |
| SEC-07 | Leer `wm.ordenes` y `wm.eventos_ws` con `kafka-console-consumer` | Solo sobres con tokens ilegibles | R2-016, R2-021 |
| SEC-08 | Inyectar en Kafka un `INICIAR_RIEGO` en claro o cifrado con otra clave | Ignorado y auditado como `MENSAJE_RECHAZADO` | R2-021 |
| SEC-09 | Modificar un byte de un token | Rechazado | R2-021 |
| SEC-10 | Revocar y reutilizar la clave antigua | Mensajes rechazados; WS FUERA_SERVICIO hasta reautenticar | R2-017, R2-018 |
| SEC-11 | Operación de control en API_Central sin token o con token erróneo | 401 y auditoría | R2-028 |
| SEC-12 | Buscar secretos en el repositorio (`git grep` de patrones de claves, `.pem`, `.cred`, API key) | Sin resultados | R2-D01 |
| SEC-13 | Inyección de HTML en ubicación o ciudad mostrada en el Front | Se muestra como texto | R2-040 |

### 4.1 Cobertura automática

Todas se ejecutan con `python -m unittest` y `npm test` (CI en cada PR).

| ID | Pruebas | Manual |
|---|---|---|
| SEC-01 | `test_registry.py`: `test_http_sin_tls_no_es_atendido`, `test_http_plano_queda_auditado` | — |
| SEC-02 | `test_registry.py`: `test_cliente_con_otra_ca_no_conecta`; `test_tls_sockets.py`: `test_monitor_con_otra_ca_no_se_conecta`, `test_certificado_para_otra_ip_es_rechazado`, `test_tls_anterior_a_1_2_es_rechazado`, `test_monitor_sin_tls_es_rechazado_y_auditado` | Captura del error (M2) |
| SEC-03 | `test_tls_sockets.py`: `test_quien_escucha_la_red_no_ve_ids_ni_mensajes` (sockets CENTRAL ↔ Monitor) | Captura de tráfico (M1) |
| SEC-04 | `test_autenticacion.py`: `test_cinco_credenciales_erroneas`, `test_auditoria_con_ip_y_sin_secretos` | — |
| SEC-05 | `test_autenticacion.py`: `test_rechazos`; `registry.test.js`: baja lógica | — |
| SEC-06 | `test_autenticacion.py`: `test_la_clave_es_unica_por_estacion_y_se_mantiene_al_reconectar`; `test_seguridad.py`: `test_claves_distintas_por_estacion` | — |
| SEC-07 | `test_cifrado_kafka.py`: `test_las_ordenes_viajan_cifradas_con_la_clave_de_la_estacion`, `test_publica_cifrado_con_su_clave` | `kafka-console-consumer` (M3) |
| SEC-08 | `test_cifrado_kafka.py`: `test_abrir_sobre`, `test_el_problema_se_avisa_y_audita_una_vez_y_se_avisa_al_resolverse` (CENTRAL), `test_un_iniciar_riego_inyectado_en_kafka_no_abre_la_valvula` (Engine) | Inyección con `kafka-console-producer` (M3) |
| SEC-09 | `test_seguridad.py`: `test_cualquier_byte_manipulado_se_detecta`; `test_cifrado_kafka.py`: `test_un_byte_modificado_se_rechaza_y_se_audita`, `test_un_iniciar_riego_inyectado_en_kafka_no_abre_la_valvula` | — |
| SEC-10 | `test_cifrado_kafka.py`: `test_revocar_deja_la_estacion_fuera_de_servicio_hasta_reautenticarse`; `test_autenticacion.py`: `test_revocacion_desde_central_y_nueva_clave_desde_el_menu`; `test_api_central.py`: `test_revocar_clave_deja_la_estacion_fuera_de_servicio` | — |
| SEC-11 | `test_api_central.py`: `test_sin_token_o_con_token_erroneo_responde_401_y_no_hace_nada`, `test_alerta_sin_token_o_con_token_erroneo` | — |
| SEC-12 | `test_seguridad_repositorio.py` (ficheros versionados); `test_seguridad.py`: `test_git_ignora_certificados_y_credenciales` | `scripts/buscar_secretos.py --historial` (M4) |
| SEC-13 | `front.test.js`: `el dashboard escribe los datos como texto, nunca como HTML` (sin `innerHTML`) | Captura con HTML en la ubicación (M5) |

WM_Registry y CENTRAL auditan los handshakes TLS fallidos como `AUTH_KO`
con motivo `HANDSHAKE_TLS` y la IP del cliente (HTTP plano, CA que no confía
en el servidor, TLS < 1.2).

### 4.2 Procedimientos manuales (evidencias para la memoria)

Ejecutados el 3/12/2026: los cinco pasan. Evidencias (capturas, salidas y
ficheros `.pcap`) en [`evidencias/seguridad/`](evidencias/seguridad/README.md).

Con la parte cloud en local (`docker compose up -d`, certificados de
`python scripts/generar_certificados.py 127.0.0.1`) y una WS (Monitor y Engine)
dada de alta y autenticada. Las auditorías se consultan con
`python scripts/gestionar_bd.py auditoria --accion AUTH_KO` o en
`GET /api/v1/auditoria`.

- **M1 · Captura de tráfico (SEC-03).** `sudo tcpdump -i lo0 -A 'port 9999 or port 8443'`
  (`-i any` en Linux) o Wireshark con el filtro `tcp.port in {9999 8443}`
  durante el alta (opción 1 del menú del Monitor) y la autenticación.
  Evidencia: captura en la que solo aparecen registros TLS (`Application
  Data`) y no se leen el ID de la WS, la credencial ni la clave.
- **M2 · CA distinta (SEC-02).** Generar otra CA en una carpeta temporal
  (`python scripts/generar_certificados.py 127.0.0.1 --carpeta /tmp/otra`) y
  arrancar el Monitor con `WM_CA_CERT=/tmp/otra/ca.pem`. Evidencia: el error
  del Monitor («El certificado de WM_Central no es de confianza…») y las filas
  `AUTH_KO`/`HANDSHAKE_TLS` de la auditoría.
- **M3 · Kafka (SEC-07, SEC-08).** Leer los topics:
  `docker exec wm-kafka /opt/kafka/bin/kafka-console-consumer.sh --bootstrap-server localhost:9092 --topic wm.ordenes --from-beginning`
  (y `wm.eventos_ws`). Evidencia: solo `{"ws_id": …, "cifrado": "gAAAA…"}`.
  Inyectar una orden en claro:
  `echo '{"tipo":"INICIAR_RIEGO","ws_id":"WS-04","riego_id":999,"duracion_s":30}' | docker exec -i wm-kafka /opt/kafka/bin/kafka-console-producer.sh --bootstrap-server localhost:9092 --topic wm.ordenes`.
  Evidencia: el Engine no riega y avisa de mensajes no comprensibles; lo mismo
  en `wm.eventos_ws` hace que CENTRAL audite `MENSAJE_RECHAZADO`.
- **M4 · Secretos en el historial (SEC-12).** `python scripts/buscar_secretos.py --historial`.
  Evidencia: la salida con «0 posibles secretos».
- **M5 · Inyección de HTML en el Front (SEC-13).** Dar de alta una estación
  con ubicación `<img src=x onerror=alert(1)>` (o ponerla como ciudad en WM_W).
  Evidencia: captura del Front mostrando el texto tal cual, sin ejecutar nada.

## 5. Escenarios de integración (INT) — [#26](https://github.com/aggg15/Sistemas-Distribuidos/issues/26)

| ID | Escenario | Resultado esperado |
|---|---|---|
| INT-01 | Alta → autenticación → solicitud desde la WS → riego completo | Igual que R1, con mensajes cifrados |
| INT-02 | Solicitud desde el FO a una WS autenticada | AUTORIZADO, telemetría y RESUMEN en el FO |
| INT-03 | Baja durante una sesión activa | La sesión se cierra o se rechaza en la siguiente autenticación; riego cerrado |
| INT-04 | Revocación durante un riego y reautenticación | Riego cortado (BLOQUEO), FUERA_SERVICIO, clave nueva, vuelve a DISPONIBLE |
| INT-05 | WM_W: ciudad bajo 0 °C (simulada) sin riego | WS FUERA_SERVICIO en ≤ 8 s; FO ve el estado; solicitudes denegadas |
| INT-06 | WM_W: alerta durante un riego | El riego termina por TIEMPO; después FUERA_SERVICIO |
| INT-07 | Cancelación de la alerta | WS DISPONIBLE sin reiniciar nada |
| INT-08 | Cambio de ciudad por menú y por fichero en caliente | Efecto en el siguiente ciclo |
| INT-09 | Alerta + bloqueo manual; cancelar alerta | Sigue bloqueada |
| INT-10 | Front: todos los datos de la p. 5 visibles (solo consulta, D7) | Capturas |
| INT-11 | Auditoría tras INT-01…INT-10 | Todas las acciones del catálogo aparecen con fecha, origen e IP |
| INT-12 | OpenWeather no disponible / 429 | WM_W conserva el último estado y lo informa; sin cancelaciones falsas |

**Automatizados** en [`tests/test_e2e.py`](../../tests/test_e2e.py) (INT-01…INT-12 y
REG-02…REG-07; REG-01 es la batería normal). Se ejecutan con

```bash
python scripts/pruebas_e2e.py
```

que levanta una pila aparte (`docker compose -p wm-e2e`: CENTRAL con TLS,
Kafka, WM_Registry y Front) con la BD vacía y tokens de prueba aleatorios, y
contra ella pone en marcha en el PC estaciones reales (Monitor + Engine),
operarios y WM_W. OpenWeather se simula (el clima real no se controla). Al
terminar borra la pila (`--mantener` la deja para mirarla). Sin `WM_E2E=1` el
módulo se omite: no afecta a `python -m unittest` ni a GitHub Actions.

Además de lo de la tabla, comprueba que una clave errónea en el Engine produce
`MENSAJE_RECHAZADO` (INT-04b) y que **todo** lo que las estaciones de la
prueba intercambian por `wm.ordenes` y `wm.eventos_ws` va cifrado (INT-11).
INT-10 comprueba las secciones y rutas del Front; las capturas son del #30.

## 6. Regresión de Release 1 (REG) — [#26](https://github.com/aggg15/Sistemas-Distribuidos/issues/26)

| ID | Escenario (docs/DISENO.md §10 y guía de R1) | Resultado esperado |
|---|---|---|
| REG-01 | Batería `python -m unittest` | Todo en verde |
| REG-02 | Caída del Monitor durante un riego | DESCONECTADA, riego cortado; vuelve tras reautenticar |
| REG-03 | Caída del Engine durante un riego | FUGA, cierre con última telemetría; al volver, `RIEGO_FINALIZADO` recuperado (cifrado) |
| REG-04 | Caída del FO | El riego sigue; al volver recibe su resumen |
| REG-05 | Caída de CENTRAL | Riegos en curso terminan; al volver recupera estaciones (con sus claves) y riegos abiertos |
| REG-06 | Bloquear/activar desde el panel R1 y desde la API | Igual que en R1 |
| REG-07 | Fichero de peticiones del FO (`WM_FO/peticiones_5_riegos.txt`) | Igual que en R1 (en la prueba, un fichero con el mismo formato y las estaciones de la prueba) |

REG-05 se prueba con `docker compose restart central`, que es como se para
CENTRAL al actualizarla en AWS. La primera ejecución destapó que una parada
ordenada de CENTRAL cortaba los riegos en curso (`DESCONEXION`), en contra de
DISENO.md §10; corregido en `SesionMonitor.cerrar` (prueba
`PruebasCentralQueSeApaga` en `tests/test_riegos.py`).

## 7. Registro de resultados

| Fecha | Commit / versión | Entorno | Casos | Resultado | Responsable | Evidencia |
|---|---|---|---|---|---|---|
| 17/11/2026 | `07a4dbd` | Local (macOS, Python 3.14, kafka-python 3.0.11) | REG-01 | 134 OK | Planificación (IA, revisión pendiente) | Salida de `python -m unittest` |
| 27/11/2026 | rama `feat/r2-registry-front-node` | Local (macOS, Python 3.9.6 y 3.14, Node.js 26) y Docker Compose | REG-01, #3, #22, SEC-01 | Python y Node en verde; Registry + Front + CENTRAL en Docker | IA, revisión pendiente | Salida de `python -m unittest` y `npm test`; PR en GitHub |
| 30/11/2026 | rama `test/r2-seguridad` | Local (macOS, Python 3.14, Node.js) | SEC-01…SEC-13 (automáticos), SEC-12 con `--historial` (60 commits) | 305 pruebas Python y `npm test` en verde; 0 posibles secretos | IA, revisión pendiente | Salida de `python -m unittest`, `npm test` y `scripts/buscar_secretos.py --historial` |
| 03/12/2026 | `47f98d3` | Local (macOS, Python 3.14, Node.js 26) y Docker Compose (CENTRAL, Kafka, Registry, Front) | SEC-02, SEC-03, SEC-07, SEC-08, SEC-12, SEC-13 (manuales M1–M5) | Los cinco pasan: solo TLS 1.3 en la red, 3 `AUTH_KO`/`HANDSHAKE_TLS` con otra CA, Kafka solo con `cifrado`, inyecciones rechazadas, 0 secretos, HTML mostrado como texto | IA, revisión pendiente | [`evidencias/seguridad/`](evidencias/seguridad/README.md) |
| 05/12/2026 | `d218861` (rama `feat/r2-despliegue`) | Local (Windows 10, Python 3.14, Docker Desktop 29.10.1) | INT-01…INT-12, REG-02…REG-07 (`scripts/pruebas_e2e.py`) | 13 de 14: REG-05 falla, una parada ordenada de CENTRAL corta los riegos en curso (`DESCONEXION`) | IA, revisión pendiente | Salida de `scripts/pruebas_e2e.py` |
| 05/12/2026 | `d218861` + corrección de `SesionMonitor.cerrar` | Igual | REG-01; INT-01…INT-12, REG-02…REG-07 | 324 pruebas Python OK (17 omitidas: 3 de POSIX y las 14 E2E); E2E: **14 de 14 OK** en 117 s. INT-05: alerta en 4,1 s; INT-11: 21 acciones auditadas, 106 mensajes de Kafka de las estaciones, todos cifrados | IA, revisión pendiente | Salida de `python -m unittest` y `scripts/pruebas_e2e.py` |
