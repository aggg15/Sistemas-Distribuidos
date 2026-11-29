#!/usr/bin/env bash
# Lanza WM_W (Weather Control Office) en este PC con Python: solo usa la
# biblioteca estándar, no necesita Docker ni Kafka.
#
#   scripts/wm_w.sh IP_CENTRAL [PUERTO_API]
#
#   scripts/wm_w.sh 13.49.77.131          API_Central en http://13.49.77.131:8080
#
# Secretos (nunca en Git): variables OPENWEATHER_API_KEY y WM_W_TOKEN, o los
# ficheros data/openweather.key y data/wm_w.token. Las ciudades se guardan en
# data/localizaciones.json y se pueden editar con WM_W en marcha.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ $# -lt 1 ]; then
    echo "Uso: scripts/wm_w.sh IP_CENTRAL [PUERTO_API]" >&2
    exit 1
fi
PYTHON=python3
command -v python3 >/dev/null 2>&1 || PYTHON=python
exec "$PYTHON" WM_W/WM_W.py --api "http://$1:${2:-8080}"
