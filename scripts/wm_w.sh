#!/usr/bin/env bash
# Lanza WM_W (Weather Control Office) en este PC.
#
#   scripts/wm_w.sh IP_CENTRAL [PUERTO_API]
#
#   scripts/wm_w.sh 13.49.77.131          API_Central en http://13.49.77.131:8080
#
# Con Docker se ejecuta en un contenedor con la imagen del proyecto (WM_IMAGEN
# la cambia), como pide la guía de corrección; si no, con Python (solo usa la
# biblioteca estándar).
#
# Secretos (nunca en Git): variables OPENWEATHER_API_KEY y WM_W_TOKEN, o los
# ficheros data/openweather.key y data/wm_w.token. Las ciudades se guardan en
# data/localizaciones.json y se pueden editar con WM_W en marcha: la carpeta
# data/ del PC se monta en el contenedor.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ $# -lt 1 ]; then
    echo "Uso: scripts/wm_w.sh IP_CENTRAL [PUERTO_API]" >&2
    exit 1
fi
API="http://$1:${2:-8080}"
mkdir -p data

. scripts/lanzar.sh
if usa_docker; then
    # -e NOMBRE pasa la variable del PC solo si está definida (sin escribir su valor).
    exec docker run --rm -it --network host --name wm-w -v "$PWD/data:/app/data" \
        -e WM_W_TOKEN -e OPENWEATHER_API_KEY "$IMAGEN" python WM_W/WM_W.py --api "$API"
fi
echo "Docker no disponible: se ejecuta con Python" >&2
PYTHON=python3
command -v python3 >/dev/null 2>&1 || PYTHON=python
exec "$PYTHON" WM_W/WM_W.py --api "$API"
