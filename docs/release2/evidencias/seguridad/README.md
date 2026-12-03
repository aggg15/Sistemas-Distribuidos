# Evidencias de las pruebas de seguridad manuales (M1–M5)

Procedimientos de `docs/release2/TEST_PLAN.md` §4.2 (Issue #25), ejecutados el
**3/12/2026** sobre el commit `47f98d3` de la rama `test/r2-seguridad`.

## Entorno

- macOS, Python 3.14 (`.venv`), Node.js 26, Docker 29.
- Parte cloud con `docker compose up -d --build`: CENTRAL (sockets TLS 9999,
  panel y API 8080), WM_Registry (HTTPS 8443), Front (8000) y Kafka (9092).
- Certificados de `python scripts/generar_certificados.py 127.0.0.1 localhost`.
- Una estación, **WS-07 «Huerto Norte»**: Monitor y Engine en el Mac.
  ```
  python WM_WS/WM_WS_M.py 127.0.0.1 9999 WS-07 "Huerto Norte" --puerto-engine 9107
  python WM_WS/WM_WS_E.py localhost:9092 localhost 9107
  ```
- Las horas de los logs de CENTRAL van en UTC (11:20 = 12:20 en España). La
  IP `172.19.0.1` que registra la auditoría es la puerta de enlace de la red
  de Docker: por ella entra todo lo que llega desde el Mac a los contenedores.
- Ningún fichero contiene la credencial ni la clave de la estación. En el
  alta de M5 se sustituye por `<oculta>`.

Las imágenes `.png` de M1–M4 reproducen la salida de los `.txt` que las
acompañan. M5 sí es una captura del navegador.

## M1 · Captura de tráfico (SEC-03): PASA

`tcpdump` dentro de la red de los contenedores de CENTRAL (puerto 9999) y
WM_Registry (puerto 8443), mientras WS-07 se daba de alta (opción 1 del menú)
y se autenticaba en CENTRAL. En el Mac, `tcpdump` necesita `sudo`, así que se
capturó desde un contenedor que comparte la red de cada servicio:

```
docker run --rm --net container:sistemas-distribuidos-central-1 -v "$PWD":/cap alpine:3.20 \
  sh -c 'apk add tcpdump && tcpdump -i any -U -w /cap/m1_central.pcap tcp port 9999'
```

| Fichero | Qué muestra |
|---|---|
| `m1_monitor.txt` | Alta en WM_Registry, autenticación en CENTRAL y entrega de la clave al Engine |
| `m1_central.pcap`, `m1_registry.pcap` | Capturas originales (se abren con Wireshark) |
| `m1_tshark.txt`, `m1_tshark.png` | Tras el `Client Hello`, todo es TLS 1.3 `Application Data` |
| `m1_busqueda.txt`, `m1_busqueda.png` | 0 apariciones en las capturas de `WS-07`, `Huerto Norte`, `REGISTRO#`, `AUTENTICAR#`, la ruta del Registry, el campo `credencial` y la credencial real |

## M2 · CA distinta (SEC-02): PASA

Otra CA generada en una carpeta temporal (`generar_certificados.py 127.0.0.1
--carpeta otra`). Con ella como `WM_CA_CERT`:

| Fichero | Qué muestra |
|---|---|
| `m2_clientes.txt`, `m2_clientes.png` | El alta de WS-08 falla (`CERTIFICATE_VERIFY_FAILED`); `curl --cacert otra/ca.pem` también (código 60); WS-07, ya dada de alta, no llega a autenticarse: «El certificado de WM_Central no es de confianza…» |
| `m2_auditoria.txt`, `m2_auditoria.png` | Tres `AUTH_KO` con motivo `HANDSHAKE_TLS`, uno por intento: dos en WM_Registry (`ERR_SSL_TLSV1_ALERT_UNKNOWN_CA`) y uno en CENTRAL (`TLSV1_ALERT_UNKNOWN_CA`) |

## M3 · Kafka (SEC-07, SEC-08): PASA

| Fichero | Qué muestra |
|---|---|
| `m3_consumidor.txt`, `m3_consumidor.png` | `kafka-console-consumer` de `wm.ordenes` (1 mensaje) y `wm.eventos_ws` (10): todos son `{"ws_id": "WS-07", "cifrado": "gAAAA…"}`; ninguno lleva en claro `tipo`, `riego_id` ni `caudal` |
| `m3_inyeccion_ordenes.txt`, `m3_inyeccion_ordenes.png` | `INICIAR_RIEGO` en claro inyectado en `wm.ordenes`: el Engine lo descarta («Mensajes con WM_Central no comprensibles») y la válvula solo se abrió para el riego 1, la orden legítima enviada desde el panel |
| `m3_inyeccion_eventos.txt`, `m3_inyeccion_eventos.png` | `RIEGO_FINALIZADO` en claro inyectado en `wm.eventos_ws`: CENTRAL lo rechaza y audita `MENSAJE_RECHAZADO` con motivo `EN_CLARO` |

## M4 · Secretos en el historial (SEC-12): PASA

`m4_historial.txt`, `m4_historial.png`: `python scripts/buscar_secretos.py
--historial` con estas evidencias ya añadidas: 0 posibles secretos.

## M5 · Inyección de HTML en el Front (SEC-13): PASA

| Fichero | Qué muestra |
|---|---|
| `m5_alta.txt` | Alta de WS-66 en WM_Registry con la ubicación `<img src=x onerror=alert(1)>` y cómo la devuelve la API (credencial oculta) |
| `m5_front.png` | El Front muestra la ubicación como texto, tal cual. En la misma captura aparecen los rechazos de M2 y M3 en «Errores y avisos» y en «Auditoría reciente» |
| `m5_navegador.json` | Comprobación en Chrome por DevTools (`herramientas/m5_cdp.mjs`): la celda contiene `&lt;img …&gt;`, no hay ningún `<img>` en la página y no salta ningún `alert` |

## Herramientas

- `herramientas/buscar_en_pcap.py CARPETA FICHERO_CRED`: busca los textos
  sensibles en los bytes de las capturas sin imprimir la credencial.
- `herramientas/m5_cdp.mjs PUERTO URL`: abre el Front en un Chrome lanzado con
  `--remote-debugging-port=PUERTO` y comprueba la celda, los `<img>` y los
  diálogos `alert`.
