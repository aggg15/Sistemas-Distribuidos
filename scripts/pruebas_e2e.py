"""Pruebas de punta a punta de la Release 2 contra la parte cloud en Docker (Issue #26).

    python scripts/pruebas_e2e.py              pila nueva, pruebas y limpieza
    python scripts/pruebas_e2e.py --mantener   deja los contenedores para mirarlos después

1. Comprueba que Docker está en marcha y que no hay otra pila usando los puertos
   (si la hay: docker compose down).
2. Crea certs/ para localhost si no existen (scripts/generar_certificados.py).
3. Levanta una pila aparte, «wm-e2e», con la BD vacía y tokens de prueba
   aleatorios (no se usan ni se tocan los del .env).
4. Espera a que los cinco puertos respondan (scripts/comprobar_aws.py).
5. Ejecuta tests/test_e2e.py (escenarios INT y REG de docs/release2/TEST_PLAN.md).
6. Borra la pila y sus datos (salvo con --mantener).

Sale con el código de las pruebas: 0 si todo pasa.
"""

import argparse
from datetime import datetime
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time

RAIZ = Path(__file__).resolve().parent.parent
PROYECTO = "wm-e2e"
# Docker Desktop en Windows no siempre añade su carpeta al PATH de la terminal.
CARPETAS_DOCKER = [Path(os.getenv("LOCALAPPDATA", "")) / "Programs/DockerDesktop/resources/bin",
                   Path(os.getenv("ProgramFiles", "")) / "Docker/Docker/resources/bin"]


def ejecutar(orden, entorno=None, mostrar=False):
    resultado = subprocess.run(orden, cwd=RAIZ, env=entorno, text=True,
                               capture_output=not mostrar, timeout=900)
    return resultado


def preparar_docker(entorno):
    if shutil.which("docker", path=entorno["PATH"]) is None:
        for carpeta in CARPETAS_DOCKER:
            if (carpeta / "docker.exe").exists() or (carpeta / "docker").exists():
                entorno["PATH"] += os.pathsep + str(carpeta)
                break
    if ejecutar(["docker", "info", "--format", "{{.ServerVersion}}"], entorno).returncode != 0:
        sys.exit("Docker no responde: arranca Docker Desktop y vuelve a intentarlo.")
    kafka = ejecutar(["docker", "ps", "-a", "--filter", "name=^wm-kafka$", "--format",
                      '{{.Label "com.docker.compose.project"}}'], entorno).stdout.strip()
    if kafka and kafka != PROYECTO:
        sys.exit(f"Ya hay una pila «{kafka}» con el contenedor wm-kafka (mismos puertos).\n"
                 "Párala antes:  docker compose down")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mantener", action="store_true",
                        help="No borrar los contenedores al terminar")
    args = parser.parse_args(argv)

    entorno = dict(os.environ)
    preparar_docker(entorno)
    if not (RAIZ / "certs" / "ca.pem").exists():
        print("Creando certificados de prueba para localhost en certs/ ...")
        ejecutar([sys.executable, "scripts/generar_certificados.py", "localhost"], entorno)
    # Tokens de esta ejecución: tienen prioridad sobre el .env al levantar la pila.
    entorno.update(WM_W_TOKEN=secrets.token_urlsafe(32), WM_API_TOKEN=secrets.token_urlsafe(32),
                   WM_E2E="1", WM_E2E_PROYECTO=PROYECTO, KAFKA_HOST="localhost",
                   WM_SIN_SEGURIDAD="", WM_SIN_TLS="")
    compose = ["docker", "compose", "-p", PROYECTO]

    print("Levantando la pila de pruebas (CENTRAL, Kafka, Registry y Front)...")
    ejecutar(compose + ["down", "-v"], entorno)
    if ejecutar(compose + ["up", "-d", "--build"], entorno, mostrar=True).returncode != 0:
        sys.exit("No se pudo levantar la pila de pruebas")
    codigo = 1
    try:
        limite = time.monotonic() + 180
        while ejecutar([sys.executable, "scripts/comprobar_aws.py", "localhost"],
                       entorno).returncode != 0:
            if time.monotonic() > limite:
                print(ejecutar([sys.executable, "scripts/comprobar_aws.py", "localhost"],
                               entorno).stdout)
                sys.exit("La pila no responde tras 3 minutos")
            time.sleep(3)
        print("Pila lista. Ejecutando tests/test_e2e.py ...\n")
        inicio = time.monotonic()
        codigo = ejecutar([sys.executable, "-m", "unittest", "-v", "tests.test_e2e"], entorno,
                          mostrar=True).returncode
        commit = ejecutar(["git", "rev-parse", "--short", "HEAD"], entorno).stdout.strip()
        print(f"\n{datetime.now():%d/%m/%Y %H:%M} · commit {commit} · "
              f"{'TODO OK' if codigo == 0 else 'CON FALLOS'} · {time.monotonic() - inicio:.0f} s")
    finally:
        if args.mantener:
            print(f"Pila «{PROYECTO}» en marcha. Para borrarla: docker compose -p {PROYECTO} down -v")
        else:
            ejecutar(compose + ["down", "-v"], entorno)
    return codigo


if __name__ == "__main__":
    sys.exit(main())
