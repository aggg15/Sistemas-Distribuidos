"""Busca secretos en el repositorio (caso SEC-12 del plan de pruebas, Issue #25).

    python scripts/buscar_secretos.py              ficheros versionados (HEAD)
    python scripts/buscar_secretos.py --historial  además, todo el historial de Git

Busca dos cosas:

- Ficheros que nunca deben subirse: certificados y claves (.pem, .key),
  credenciales de las WS (.cred), tokens (.token), .env y bases de datos.
- Contenido con forma de secreto: claves privadas PEM, la API key de
  OpenWeather en una URL, tokens con valor en variables de entorno
  (WM_W_TOKEN=..., WM_API_TOKEN=...) y tokens de GitHub, Docker Hub o AWS.

Termina con código 1 si encuentra algo (sirve en CI). No imprime el secreto
completo: solo dónde está y sus primeros caracteres.
"""

import argparse
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

RAIZ = Path(__file__).resolve().parent.parent

# Ficheros que nunca deben estar en Git (.gitignore ya los excluye).
NOMBRES_PROHIBIDOS = re.compile(r"(?:^|/)(?:\.env|[^/]+\.(?:pem|key|cred|token|db|sqlite))$")
PERMITIDOS = {".env.example"}

VARIABLES_SECRETAS = ("OPENWEATHER_API_KEY", "WM_W_TOKEN", "WM_API_TOKEN", "DOCKER_PASSWORD")
PATRONES = {
    "clave privada PEM": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "API key de OpenWeather": re.compile(r"appid=[0-9a-f]{32}\b", re.IGNORECASE),
    # Variable con un valor literal largo (no ${...}, ni vacía, ni un ejemplo corto).
    "token en variable de entorno": re.compile(
        r"\b(?:" + "|".join(VARIABLES_SECRETAS) + r")\b\s*[=:]\s*[\"']?(?!\$)[A-Za-z0-9_\-]{16,}"),
    "token de GitHub": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    "token de Docker Hub": re.compile(r"\bdckr_pat_[A-Za-z0-9_\-]{20,}"),
    "clave de acceso de AWS": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
}


def buscar_en_texto(texto):
    """[(tipo, fragmento)] de lo que parece un secreto en un texto."""
    hallazgos = []
    for tipo, patron in PATRONES.items():
        for coincidencia in patron.finditer(texto):
            hallazgos.append((tipo, coincidencia.group(0)))
    return hallazgos


def nombre_prohibido(ruta):
    ruta = str(PurePosixPath(ruta))
    return PurePosixPath(ruta).name not in PERMITIDOS and NOMBRES_PROHIBIDOS.search(ruta)


def _git(*argumentos):
    return subprocess.run(["git", *argumentos], cwd=RAIZ, capture_output=True, check=True,
                          ).stdout.decode("utf-8", errors="replace")


def revisar_arbol():
    """Hallazgos en los ficheros versionados: [(ruta, tipo, fragmento)]."""
    hallazgos = []
    for ruta in _git("ls-files", "-z").split("\0"):
        if not ruta:
            continue
        if nombre_prohibido(ruta):
            hallazgos.append((ruta, "fichero que no debe estar en Git", ruta))
        fichero = RAIZ / ruta
        if not fichero.is_file():
            continue
        contenido = fichero.read_bytes()
        if b"\0" in contenido[:8000]:
            continue  # binario
        for tipo, fragmento in buscar_en_texto(contenido.decode("utf-8", errors="replace")):
            hallazgos.append((ruta, tipo, fragmento))
    return hallazgos


def revisar_historial():
    """Hallazgos en todo el historial (también en ficheros ya borrados)."""
    hallazgos = []
    for ruta in sorted(set(_git("log", "--all", "--format=", "--name-only").splitlines())):
        if ruta and nombre_prohibido(ruta):
            hallazgos.append((ruta, "fichero que estuvo en Git", ruta))
    commit = None
    for linea in _git("log", "--all", "-p", "--format=commit %H", "--no-color").splitlines():
        if linea.startswith("commit "):
            commit = linea.split()[1][:10]
        elif linea.startswith("+") and not linea.startswith("+++"):
            for tipo, fragmento in buscar_en_texto(linea[1:]):
                hallazgos.append((f"commit {commit}", tipo, fragmento))
    return hallazgos


def ocultar(fragmento):
    return fragmento if len(fragmento) <= 12 else fragmento[:12] + "…"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--historial", action="store_true",
                        help="revisar también todo el historial de Git")
    args = parser.parse_args(argv)
    hallazgos = revisar_arbol()
    if args.historial:
        hallazgos += revisar_historial()
    for donde, tipo, fragmento in hallazgos:
        print(f"{donde}: {tipo}: {ocultar(fragmento)}")
    alcance = "ficheros versionados e historial" if args.historial else "ficheros versionados"
    print(f"{len(hallazgos)} posibles secretos en {alcance}.")
    return 1 if hallazgos else 0


if __name__ == "__main__":
    sys.exit(main())
