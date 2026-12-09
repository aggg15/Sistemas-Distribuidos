# Release 2 · Despliegue en AWS Academy

Guía paso a paso de la parte cloud de la Release 2 (Issue [#28](https://github.com/aggg15/Sistemas-Distribuidos/issues/28)).
Amplía la de la Release 1 ([`docs/DESPLIEGUE_AWS.md`](../DESPLIEGUE_AWS.md)),
que sigue valiendo para crear la instancia y preparar Docker. Lo que cambia:
dos servicios más (WM_Registry y el Front), dos puertos más, certificados TLS,
tokens en el `.env` y una IP fija recomendada.

## 1. Qué se despliega

Todo corre en una instancia EC2 con `docker compose` (`docker-compose.yml`):

| Servicio | Puerto | Protocolo | Quién lo usa |
|---|---|---|---|
| `central` (WM_Central) | 9999 | Sockets **TLS** | Monitores de las WS (PC2) |
| `central` (API_Central y panel) | 8080 | HTTP REST | WM_W (PC1), el Front (dentro de Docker), panel de CENTRAL |
| `kafka` | 9092 | Kafka | Engines (PC2) y operarios (PC1) |
| `registry` (WM_Registry) | 8443 | **HTTPS** | Monitores: alta y baja (PC2) |
| `front` (Front) | 8000 | HTTP | Cualquier navegador |

CENTRAL y el Registry comparten la BD SQLite (volumen `wm-datos`) y el
certificado de `certs/`. El Front llama a API_Central por la red interna de
Docker (`http://central:8080`).

## 2. Instancia

Igual que en la Release 1 (§3 de la guía anterior), con estos valores:

| Campo | Valor |
|---|---|
| AMI | Ubuntu 24.04 LTS |
| Tipo | **`t3.medium`** (4 GB). Con `t3.small` (2 GB) Kafka, CENTRAL y los dos servicios de Node.js van muy justos |
| Almacenamiento | 16 GiB |
| Grupo de seguridad | `default`, con las reglas del apartado 3 |

## 3. Reglas del grupo de seguridad

**EC2 → Grupos de seguridad → default → Editar reglas de entrada**. Las tres
últimas son nuevas en la Release 2:

| Tipo | Puerto | Origen | Para qué |
|---|---|---|---|
| SSH | 22 | 0.0.0.0/0 | EC2 Instance Connect (terminal en el navegador) |
| TCP personalizado | 9999 | 0.0.0.0/0 | Sockets TLS de los Monitores |
| TCP personalizado | 9092 | 0.0.0.0/0 | Kafka |
| TCP personalizado | 8080 | 0.0.0.0/0 | API_Central y panel de CENTRAL |
| **TCP personalizado** | **8443** | 0.0.0.0/0 | **WM_Registry (HTTPS)** |
| **TCP personalizado** | **8000** | 0.0.0.0/0 | **Front** |

> **Restringir:** si se conoce la IP pública del laboratorio, conviene ponerla
> como origen de 9999, 9092, 8080 y 8443 en lugar de `0.0.0.0/0`. El 8080 solo
> lo necesitan WM_W y quien use el panel: el Front llega a API_Central por la
> red interna de Docker. El 8000 (Front) es el único pensado para cualquiera.

## 4. IP fija (Elastic IP): muy recomendable

En la Release 2 la IP pública aparece en tres sitios:

1. **El certificado TLS** de CENTRAL y del Registry (la incluye en el SAN): los
   Monitores comprueban que el servidor al que se conectan es el de esa IP.
2. **Kafka**, que anuncia su dirección pública a los Engines y operarios.
3. **Los comandos de los PCs** del laboratorio.

Sin Elastic IP, cada vez que el laboratorio se para y se vuelve a arrancar
cambia la IP y hay que repetir el apartado 6 y corregir los PCs. Con ella:

1. **EC2 → Direcciones IP elásticas → Asignar dirección IP elástica → Asignar.**
2. Seleccionarla → **Acciones → Asociar dirección IP elástica** → instancia `wm-central` → **Asociar**.

En el resto de la guía, `IP_AWS` es esa dirección.

## 5. Preparar la instancia (una vez)

Como en el §4 de la guía de la Release 1 (instalar `docker.io`,
`docker-compose-v2` y `git`, añadir el usuario al grupo `docker` y clonar el
repositorio). El `.env` ya no hace falta crearlo a mano: lo crea el script del
apartado 6. Si se quiere usar la imagen de CENTRAL de Docker Hub, después de la
primera ejecución se añade en el `.env`:

```bash
sed -i 's|^WM_CENTRAL_IMAGE=.*|WM_CENTRAL_IMAGE=USUARIO_DOCKERHUB/practica-aws:latest|' .env
```

Sin esa línea, la imagen de CENTRAL se construye en la propia instancia (tarda
unos minutos más la primera vez).

## 6. Arrancar o actualizar

```bash
cd Sistemas-Distribuidos
bash scripts/central.sh IP_AWS
```

`scripts/central.sh` llama a `deploy/arrancar_aws.sh` y después da de alta las
estaciones y operarios del caso base. El script de despliegue:

1. **Crea el `.env`** a partir de `.env.example` si no existe y **genera al azar**
   (256 bits) `WM_W_TOKEN` y `WM_API_TOKEN` si están vacíos. Deja el `.env` con
   permisos 600 y nunca muestra los tokens.
2. Hace `git pull` para tener `docker-compose.yml` y los scripts al día.
3. Descarga (o construye) la imagen de CENTRAL y construye las del Registry y
   el Front.
4. **Genera el certificado TLS para `IP_AWS`** firmado por la CA del proyecto.
   La CA (`certs/ca.pem` y `certs/ca.key`) se crea la primera vez y se
   reutiliza: aunque cambie la IP, los PCs no tienen que volver a copiar la CA.
5. Arranca Kafka y recrea CENTRAL, Registry y Front con el certificado nuevo.
6. Muestra las URLs de cada servicio y avisa si falta algún token.

Se vuelve a ejecutar después de cada `git push` (cuando GitHub Actions esté en
verde) o si cambia la IP. Los contenedores tienen `restart: unless-stopped`:
al volver a arrancar el laboratorio se levantan solos.

## 7. Secretos: qué hay que copiar y a dónde

| Secreto | Dónde está | A dónde se copia |
|---|---|---|
| `certs/ca.pem` | Instancia | A `certs/ca.pem` de **cada PC del laboratorio**. Es pública: solo sirve para comprobar certificados |
| `certs/*.key` | Instancia | **A ninguna parte.** Claves privadas de la CA y del servidor |
| `WM_W_TOKEN` | `.env` de la instancia | A `data/wm_w.token` del **PC1** (WM_W) |
| `WM_API_TOKEN` | `.env` de la instancia | A nadie, salvo a quien vaya a usar las operaciones de control de API_Central. **Nunca** al Front |

Para verlos en la terminal de la instancia y copiarlos:

```bash
cat certs/ca.pem
grep WM_W_TOKEN .env
```

En el PC1, el valor (lo que va después de `WM_W_TOKEN=`) se guarda solo en
`data/wm_w.token`; `data/` está en `.gitignore`.

## 8. Comprobar desde un PC del laboratorio

Con `certs/ca.pem` ya copiado:

```bash
python scripts/comprobar_aws.py IP_AWS
```

Salida esperada:

```
[OK] Kafka           9092  acepta conexiones
[OK] CENTRAL (TLS)   9999  TLSv1.3, certificado válido para IP_AWS
[OK] API_Central     8080  4 estaciones, CENTRAL con Kafka
[OK] WM_Registry     8443  servicio WM_Registry por HTTPS
[OK] Front           8000  WM_Front responde

Todo responde.
```

El script solo consulta (no da de alta nada ni envía mensajes del protocolo).
Cada `[KO]` indica qué revisar. Después, el Front en el navegador:
`http://IP_AWS:8000`. Para arrancar los módulos de los dos PCs del
laboratorio, ver [`LABORATORIO_R2.md`](LABORATORIO_R2.md).

## 9. Mantenimiento

```bash
docker compose ps                  # qué está en marcha
docker compose logs -f central     # mensajes de CENTRAL (también registry, front, kafka)
docker compose exec central python scripts/gestionar_bd.py auditoria --limite 20
docker compose exec central tail -n 20 /app/data/auditoria.jsonl   # la misma auditoría en JSON Lines
docker compose down                # parar (los datos siguen en el volumen wm-datos)
```

## 10. Pasar una instancia de la Release 1 a la Release 2

1. Añadir las reglas 8443 y 8000 (apartado 3) y, si no la tiene, la Elastic IP.
2. `bash scripts/central.sh IP_AWS`: crea los tokens, el certificado y los
   servicios nuevos sin tocar los datos.
3. Desde ese momento CENTRAL exige TLS y la credencial del Registry: los
   Monitores de la Release 1 dejan de poder conectarse. Para una demostración
   puntual del modo antiguo, `WM_SIN_SEGURIDAD=1` y `WM_SIN_TLS=1` en el
   `.env` y volver a ejecutar el script (solo pruebas).

## 11. Problemas habituales

| Síntoma | Causa probable |
|---|---|
| `comprobar_aws.py`: `[KO] … certificado no válido` | El `ca.pem` del PC no es el de la instancia, o el certificado se generó para otra IP: volver a ejecutar `scripts/central.sh IP_AWS` y copiar de nuevo `certs/ca.pem` |
| `[KO] … timed out` | Falta la regla del puerto en el grupo de seguridad |
| `[KO] … connection refused` | El contenedor no está en marcha: `docker compose ps` y `docker compose logs SERVICIO` |
| El Front muestra «Sin conexión con API_Central» | El contenedor `central` está parado o reiniciándose |
| WM_W: «API_Central respondió 401» | `data/wm_w.token` del PC1 no coincide con `WM_W_TOKEN` del `.env` |
| WM_W: «API_Central respondió 503» | El `.env` de la instancia no tiene `WM_W_TOKEN`: volver a ejecutar el script |
| Kafka se reinicia continuamente | Poca memoria: usar `t3.medium` |
| Tras arrancar el laboratorio, los PCs no conectan | Sin Elastic IP la IP ha cambiado: repetir el apartado 6 y usar la nueva |
