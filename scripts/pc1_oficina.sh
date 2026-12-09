#!/usr/bin/env bash
# PC de laboratorio 1: abre una ventana por cada operario (WM_FO) y otra para
# WM_W (Weather Control Office).
#
#   scripts/pc1_oficina.sh IP_AWS [NUMERO_DE_OPERARIOS]
#
#   scripts/pc1_oficina.sh 13.49.77.131         FO1 y FO2
#   scripts/pc1_oficina.sh 13.49.77.131 4       FO1 a FO4
#
# Los operarios deben estar dados de alta en CENTRAL (scripts/central.sh da de
# alta FO1 a FO4). WM_W necesita su token y la API key de OpenWeather
# (variables o ficheros en data/, ver docs/release2/LABORATORIO_R2.md).
set -euo pipefail

if [ $# -lt 1 ]; then
    echo "Uso: scripts/pc1_oficina.sh IP_AWS [NUMERO_DE_OPERARIOS]" >&2
    exit 1
fi
IP=$1
OPERARIOS=${2:-2}
cd "$(dirname "$0")/.."

if [ -z "${WM_W_TOKEN:-}" ] && [ ! -f data/wm_w.token ]; then
    echo "AVISO: falta el token de WM_W (data/wm_w.token): CENTRAL rechazará sus alertas."
fi
if [ -z "${OPENWEATHER_API_KEY:-}" ] && [ ! -f data/openweather.key ]; then
    echo "AVISO: falta la API key de OpenWeather (data/openweather.key): WM_W no consultará el clima."
fi

. scripts/ventanas.sh
for n in $(seq 1 "$OPERARIOS"); do
    abrir "WM FO$n" scripts/operario.sh "$IP" "FO$n"
done
abrir "WM_W" scripts/wm_w.sh "$IP"

echo
echo "Listo: $OPERARIOS operario(s) y WM_W."
