#!/usr/bin/env bash
# Arranca o actualiza la parte cloud en la instancia EC2: CENTRAL (+ API_Central),
# Kafka, WM_Registry y el Front.
#
#   bash deploy/arrancar_aws.sh            usa la IP pública de la instancia
#   bash deploy/arrancar_aws.sh 3.80.1.2   usa la IP indicada (por ejemplo, una Elastic IP)
#
# Si el fichero .env define WM_CENTRAL_IMAGE (usuario/practica-aws:latest), se
# descarga la imagen que GitHub Actions ha subido a Docker Hub. Si no, se
# construye aquí a partir del código.
#
# Kafka necesita saber su dirección PÚBLICA para comunicársela a los clientes
# de los laboratorios (advertised listeners). Si se anunciara la IP privada,
# los FO y Engine conectarían al principio pero luego no podrían seguir.
set -euo pipefail

cd "$(dirname "$0")/.."

# .env (secretos de esta máquina, nunca en Git): la primera vez se crea a partir
# de .env.example, y los tokens que estén vacíos se generan al azar (256 bits).
# Sus valores no se muestran: se consultan con  grep TOKEN .env
if [ ! -f .env ]; then
    cp .env.example .env
    echo "Creado .env a partir de .env.example"
fi
generar_token() {
    head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n'
}
for variable in WM_W_TOKEN WM_API_TOKEN; do
    if ! grep -q "^${variable}=." .env; then
        valor=$(generar_token)
        if grep -q "^${variable}=" .env; then
            sed -i "s|^${variable}=.*|${variable}=${valor}|" .env
        else
            echo "${variable}=${valor}" >> .env
        fi
        echo "Generado ${variable} en .env (para verlo: grep ${variable} .env)"
    fi
done
chmod 600 .env  # solo lo lee el usuario de la instancia

set -a
. ./.env
set +a

if [ $# -ge 1 ]; then
    IP_PUBLICA="$1"
else
    # Servicio de metadatos de EC2 (IMDSv2): primero un token y luego la consulta.
    TOKEN=$(curl -sf -X PUT "http://169.254.169.254/latest/api/token" \
        -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
    IP_PUBLICA=$(curl -sf -H "X-aws-ec2-metadata-token: $TOKEN" \
        "http://169.254.169.254/latest/meta-data/public-ipv4")
fi

if [ -z "$IP_PUBLICA" ]; then
    echo "No se pudo averiguar la IP pública. Pásala como argumento." >&2
    exit 1
fi

echo "Actualizando docker-compose.yml y scripts desde GitHub..."
git pull --ff-only

# Si el usuario no está en el grupo docker, se usa sudo. sudo no hereda las
# variables de entorno: KAFKA_HOST se le pasa explícitamente.
compose() {
    if docker info >/dev/null 2>&1; then
        KAFKA_HOST="$IP_PUBLICA" docker compose "$@"
    else
        sudo KAFKA_HOST="$IP_PUBLICA" docker compose "$@"
    fi
}

# Certificado TLS de los sockets de CENTRAL para la IP actual. La CA de
# certs/ se reutiliza: los laboratorios no tienen que volver a copiar ca.pem
# aunque cambie la IP. Se genera con la propia imagen (no hace falta Python aquí).
certificados() {
    mkdir -p certs
    local imagen=${WM_CENTRAL_IMAGE:-wm-central:local}
    local orden=(docker run --rm -v "$PWD/certs:/app/certs" "$imagen"
                 python scripts/generar_certificados.py "$IP_PUBLICA" --carpeta /app/certs)
    if docker info >/dev/null 2>&1; then "${orden[@]}"; else sudo "${orden[@]}"; fi
}

if [ -n "${WM_CENTRAL_IMAGE:-}" ]; then
    echo "Descargando $WM_CENTRAL_IMAGE de Docker Hub..."
    compose pull central
else
    echo "WM_CENTRAL_IMAGE no definida: se construye la imagen en esta máquina..."
    compose build central
fi
# WM_Registry y el Front (Node.js) se construyen siempre aquí: Docker Hub solo
# tiene la imagen de CENTRAL que publica GitHub Actions.
echo "Construyendo WM_Registry y el Front..."
compose build registry front
certificados
compose up -d --no-build kafka
# Se recrean para que carguen el certificado recién emitido (CENTRAL y el
# Registry comparten certs/servidor.pem) y la configuración del .env.
compose up -d --no-build --no-deps --force-recreate central registry front

compose ps
echo
echo "Listo. Desde los laboratorios:"
echo "  CENTRAL (sockets TLS): $IP_PUBLICA:9999"
echo "  CA para Monitores:     $PWD/certs/ca.pem  (cópiala a certs/ca.pem en cada PC)"
echo "  Kafka:                 $IP_PUBLICA:9092"
echo "  Panel y API_Central:   http://$IP_PUBLICA:8080"
echo "  WM_Registry (HTTPS):   https://$IP_PUBLICA:8443/registry/v1"
echo "  Front:                 http://$IP_PUBLICA:8000"
if [ -z "${WM_W_TOKEN:-}" ]; then
    echo
    echo "AVISO: el .env no define WM_W_TOKEN: API_Central rechazará a WM_W (503)."
fi
if [ -z "${WM_API_TOKEN:-}" ]; then
    echo
    echo "AVISO: el .env no define WM_API_TOKEN: las operaciones de control de API_Central responderán 503."
fi
