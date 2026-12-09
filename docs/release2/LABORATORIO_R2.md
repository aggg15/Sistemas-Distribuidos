# Release 2 · PCs del laboratorio

Cómo preparar y arrancar los dos PCs del laboratorio (Issue [#29](https://github.com/aggg15/Sistemas-Distribuidos/issues/29);
enunciado, p. 9, «Guía mínima de despliegue»). La parte cloud debe estar ya en
marcha ([`DESPLIEGUE_R2.md`](DESPLIEGUE_R2.md)).

| PC | Qué corre | Script (Windows / Linux) |
|---|---|---|
| **PC1** | Operarios (WM_FO) y WM_W | `scripts\pc1_oficina.bat IP_AWS` / `scripts/pc1_oficina.sh IP_AWS` |
| **PC2** | Estaciones (WM_WS_M + WM_WS_E) | `scripts\pc2_estaciones.bat IP_AWS` / `scripts/pc2_estaciones.sh IP_AWS` |

Cada script abre una ventana por programa. En Windows,
`scripts\parar_local.bat` las cierra todas (y sus contenedores).

## 1. Preparación común (los dos PCs, unos 5 minutos)

1. **Código:** `git clone https://github.com/aggg15/Sistemas-Distribuidos.git`
   (o descargar el ZIP de `main` desde GitHub) y entrar en la carpeta.
2. **Cómo se ejecutan los módulos.** Los scripts eligen solos:
   - Con **Docker** en marcha (Docker Desktop en Windows), Monitor, Engine y
     operarios corren en contenedores con la imagen que publica GitHub
     Actions (`antoniogg03/practica-aws:latest`, o la de `WM_IMAGEN`). No hay
     que instalar nada más.
   - Sin Docker, con **Python 3.12** del PC: hace falta una vez
     `python -m pip install --user -r requirements.txt` (kafka-python y
     cryptography).
   - **WM_W** también corre en Docker (con la carpeta `data/` del PC montada,
     para los secretos y las ciudades); sin Docker, con Python y solo la
     biblioteca estándar.
3. **CA del proyecto** (obligatoria en el PC2; en el PC1 solo para comprobar):
   en la terminal de la instancia de AWS, `cat certs/ca.pem`; copiar todo el
   texto (de `-----BEGIN CERTIFICATE-----` a `-----END CERTIFICATE-----`
   incluidos) a un fichero `certs/ca.pem` dentro de la carpeta del
   repositorio. Es pública: solo sirve para comprobar que CENTRAL y WM_Registry
   son los auténticos.
4. **Comprobar la parte cloud:** `python scripts/comprobar_aws.py IP_AWS`.
   Todo debe salir `[OK]` (ver `DESPLIEGUE_R2.md` §8).

## 2. PC2: estaciones

```
scripts\pc2_estaciones.bat IP_AWS
```

Abre el Monitor y el Engine de cada estación de
`scripts/estaciones_caso_base.txt` (WS-04, WS-05, WS-07 y WS-11, las que
`scripts/central.sh` da de alta en CENTRAL), con los Engines en los puertos
9100, 9101, 9102 y 9103. Antes ejecuta `comprobar_aws.py`.

Otras estaciones: un fichero con una por línea (`ID;Ubicación`) como segundo
argumento: `scripts\pc2_estaciones.bat IP_AWS mis_estaciones.txt`.

**En cada ventana de Monitor, la primera vez:**

1. Opción **1. Alta en WM_Registry**: la estación se registra por HTTPS y
   recibe su credencial, que se guarda en `data/ws_<ID>.cred` (en Docker, en
   el volumen `wm-monitor`, así que no hay que repetirlo al relanzar).
2. El Monitor se autentica solo en CENTRAL por TLS y entrega al Engine la
   clave AES-256 que le devuelve CENTRAL. En el Front, la estación aparece
   conectada y con el token vigente.

Las demás opciones del menú: 2 baja, 3 autenticarse de nuevo (por ejemplo,
tras revocar la clave desde CENTRAL), 4 ver el estado.

## 3. PC1: operarios y WM_W

**Secretos de WM_W** (carpeta `data/`, que no se sube a Git):

| Fichero | Contenido | De dónde sale |
|---|---|---|
| `data/wm_w.token` | El valor de `WM_W_TOKEN` | En la instancia: `grep WM_W_TOKEN .env` (lo que va detrás del `=`) |
| `data/openweather.key` | La API key de OpenWeather | La propia cuenta gratuita en openweathermap.org (puede tardar un rato en activarse) |

También valen las variables de entorno `WM_W_TOKEN` y `OPENWEATHER_API_KEY`.

```
scripts\pc1_oficina.bat IP_AWS          (FO1 y FO2)
scripts\pc1_oficina.bat IP_AWS 4        (FO1 a FO4)
```

Avisa si falta alguno de los dos secretos. Los operarios deben estar dados de
alta en CENTRAL (`scripts/central.sh` da de alta FO1 a FO4).

**Ciudades de las estaciones** (menú de WM_W, opción 2, o editando
`data/localizaciones.json` con WM_W en marcha). Para la demostración conviene
una ciudad con buen tiempo y otra con helada o lluvia en ese momento (por
ejemplo, `Alicante,ES` y una ciudad bajo cero como `Yakutsk,RU`; comprobarlo
antes, porque el clima es el real). En menos de 8 s CENTRAL deja la estación
FUERA_SERVICIO por CLIMA y el Front lo muestra; al volver a una ciudad
favorable se restaura.

## 4. Orden de arranque y parada

1. AWS: `bash scripts/central.sh IP_AWS` (una vez por sesión de laboratorio).
2. PC2: `pc2_estaciones` y alta de cada estación (solo la primera vez).
3. PC1: `pc1_oficina` y ciudades de WM_W.
4. Navegador: `http://IP_AWS:8000` (Front) y `http://IP_AWS:8080` (panel de CENTRAL).

Para parar en Windows: `scripts\parar_local.bat`. En Linux, cerrar las
ventanas y `docker rm -f $(docker ps -q --filter name=wm-)`.

## 5. Problemas habituales

| Síntoma | Causa probable |
|---|---|
| `Falta certs/ca.pem` | No se ha copiado la CA de la instancia (apartado 1.3) |
| Monitor: `certificate verify failed` | El `ca.pem` no es el de la instancia actual, o el certificado se emitió para otra IP: volver a copiarlo tras ejecutar `central.sh` |
| Monitor: «WM_Registry no responde» | Falta la regla del puerto 8443 o el contenedor `registry` está parado |
| Monitor: rechazo `WS_NO_REGISTRADA` al autenticar | Falta el alta (opción 1) |
| Monitor: rechazo `CREDENCIAL_CADUCADA` | La credencial tiene más de 24 h: baja y alta (opciones 2 y 1) |
| Engine: «Mensajes con WM_Central no comprensibles» | La clave del Engine no es la de CENTRAL (clave revocada o simulación de clave errónea): opción 3 del Monitor |
| WM_W: «API_Central respondió 401» | `data/wm_w.token` no coincide con el `WM_W_TOKEN` de la instancia |
| WM_W: «Sin datos de …: … (401)» | La API key de OpenWeather no es válida o aún no está activada |
| Docker no descarga la imagen | Sin Internet o la imagen no existe: se puede ejecutar sin Docker (apartado 1.2) |
