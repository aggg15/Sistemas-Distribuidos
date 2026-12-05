#!/usr/bin/env bash
# PC de laboratorio 2: abre una ventana por cada Monitor y cada Engine de las
# estaciones del fichero (una por línea: ID;Ubicación).
#
#   scripts/pc2_estaciones.sh IP_AWS [FICHERO]
#
#   scripts/pc2_estaciones.sh 13.49.77.131
#   scripts/pc2_estaciones.sh 13.49.77.131 mis_estaciones.txt
#
# Por defecto, las cuatro estaciones del caso base (scripts/estaciones_caso_base.txt),
# las mismas que da de alta scripts/central.sh. Los Engines usan los puertos
# 9100, 9101... en el mismo orden. Cada Monitor se da de alta en WM_Registry
# desde su menú (opción 1) la primera vez.
set -euo pipefail

if [ $# -lt 1 ]; then
    echo "Uso: scripts/pc2_estaciones.sh IP_AWS [FICHERO]" >&2
    exit 1
fi
IP=$1
FICHERO=$(realpath "${2:-$(dirname "$0")/estaciones_caso_base.txt}")
cd "$(dirname "$0")/.."

if [ ! -f "$FICHERO" ]; then
    echo "No existe el fichero de estaciones: $FICHERO" >&2
    exit 1
fi
if [ ! -f certs/ca.pem ]; then
    echo "Falta certs/ca.pem: cópiala desde la instancia de AWS (docs/release2/LABORATORIO_R2.md)" >&2
    exit 1
fi

# Comprobación previa de la parte cloud (si hay Python).
if command -v python3 >/dev/null 2>&1 && ! python3 scripts/comprobar_aws.py "$IP"; then
    echo
    read -r -p "Algún servicio de AWS no responde. ¿Seguir igualmente? [s/N] " respuesta
    [ "$respuesta" = "s" ] || exit 1
fi

. scripts/ventanas.sh
puerto=9100
while IFS=';' read -r ws_id ubicacion; do
    [ -n "$ws_id" ] || continue
    echo "$ws_id | $ubicacion | Engine en el puerto $puerto"
    abrir "WM $ws_id Monitor" scripts/monitor.sh "$IP" "$ws_id" "$ubicacion" "$puerto"
    # El Engine se conecta a su Monitor: se le da un momento para abrir su puerto.
    sleep 2
    abrir "WM Engine $puerto" scripts/engine.sh "$IP" "$puerto"
    puerto=$((puerto + 1))
done < "$FICHERO"

echo
echo "Listo. En cada ventana de Monitor: opción 1 para darse de alta en WM_Registry"
echo "(solo la primera vez). Para parar los contenedores: docker rm -f \$(docker ps -q --filter name=wm-)"
