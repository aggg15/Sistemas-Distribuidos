# Abre programas en ventanas de terminal nuevas (se carga con ".").
# Lo usan pc1_oficina.sh y pc2_estaciones.sh.
#
#   abrir "TÍTULO" scripts/monitor.sh 13.49.77.131 WS-04 "River Park" 9100
#
# Prueba los terminales habituales de Linux. Si no hay ninguno (por ejemplo,
# por SSH), muestra el comando para lanzarlo a mano en otra terminal.

abrir() {
    local titulo=$1
    shift
    local orden
    orden=$(printf '%q ' "$@")
    # La ventana sigue abierta al terminar, para poder leer el último mensaje.
    local mantener="$orden; echo; read -r -p 'Pulsa Intro para cerrar...' _"
    if command -v gnome-terminal >/dev/null 2>&1; then
        gnome-terminal --title="$titulo" -- bash -c "$mantener"
    elif command -v konsole >/dev/null 2>&1; then
        konsole -p tabtitle="$titulo" -e bash -c "$mantener" &
    elif command -v xfce4-terminal >/dev/null 2>&1; then
        xfce4-terminal --title="$titulo" -x bash -c "$mantener" &
    elif command -v xterm >/dev/null 2>&1; then
        xterm -T "$titulo" -e bash -c "$mantener" &
    elif command -v x-terminal-emulator >/dev/null 2>&1; then
        x-terminal-emulator -e bash -c "$mantener" &
    else
        echo "No hay terminal gráfico: lanza en otra terminal ($titulo):"
        echo "  $orden"
    fi
}
