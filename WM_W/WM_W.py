"""WM_W · Weather Control Office (Release 2).

Asigna a cada estación la ciudad cuyo clima decide si puede regar
(enunciado, p. 5). Las ciudades se cambian en cualquier momento desde este
menú o editando el fichero de localizaciones, sin reiniciar nada (#20).

Variables de entorno:
  WM_API_CENTRAL_URL    URL de API_Central (http://localhost:8080)
  WM_W_LOCALIZACIONES   fichero de ciudades (data/localizaciones.json)
  OPENWEATHER_API_KEY   API key de OpenWeather (para comprobar las ciudades)
"""

import argparse
import json
import logging
import os
from pathlib import Path
import signal
import sys
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import consola  # noqa: E402
from localizaciones import Localizaciones  # noqa: E402
from openweather import (CiudadNoEncontrada, ClienteOpenWeather, ErrorOpenWeather,  # noqa: E402
                         cargar_api_key)

LOG = logging.getLogger("WM_W")


class ApiCentralNoResponde(Exception):
    """No se pudo hablar con API_Central (CENTRAL caída, red o URL mal puesta)."""


class ClienteApiCentral:
    def __init__(self, url, token=None, timeout=5.0):
        self.url = url.rstrip("/")
        self._token = token
        self.timeout = timeout

    def _pedir(self, metodo, ruta, cuerpo=None):
        cabeceras = {"Accept": "application/json"}
        datos = None
        if cuerpo is not None:
            datos = json.dumps(cuerpo).encode("utf-8")
            cabeceras["Content-Type"] = "application/json"
        if self._token:
            cabeceras["Authorization"] = f"Bearer {self._token}"
        peticion = urllib.request.Request(f"{self.url}/api/v1{ruta}", data=datos,
                                          headers=cabeceras, method=metodo)
        try:
            with urllib.request.urlopen(peticion, timeout=self.timeout) as respuesta:
                texto = respuesta.read()
                return json.loads(texto) if texto else None
        except urllib.error.HTTPError as error:
            with error:
                try:
                    motivo = json.loads(error.read()).get("error", error.reason)
                except ValueError:
                    motivo = error.reason
            raise ApiCentralNoResponde(f"API_Central respondió {error.code}: {motivo}") from None
        except (urllib.error.URLError, OSError, ValueError) as error:
            motivo = getattr(error, "reason", error)
            raise ApiCentralNoResponde(f"API_Central no responde ({motivo})") from None

    def estaciones(self):
        """[{ws_id, ubicacion, estado, ...}] de GET /api/v1/estaciones."""
        datos = self._pedir("GET", "/estaciones")
        return datos.get("estaciones", []) if isinstance(datos, dict) else []


class OficinaClima:
    """Estado de WM_W compartido entre el menú y (en #21) el ciclo de consultas."""

    def __init__(self, localizaciones, api, openweather=None):
        self.localizaciones = localizaciones
        self.api = api
        self.openweather = openweather  # None si no hay API key

    def asignar(self, ws_id, ciudad):
        """Comprueba la ciudad en OpenWeather y la guarda. Devuelve un aviso o None.

        Lanza CiudadNoEncontrada si OpenWeather no la conoce (no se guarda).
        Si OpenWeather no está disponible se guarda igualmente con un aviso.
        """
        aviso = None
        if self.openweather is None:
            aviso = "Sin API key de OpenWeather: la ciudad no se ha podido comprobar"
        else:
            try:
                lectura = self.openweather.consultar(ciudad)
                aviso = (f"Comprobada: {lectura.ciudad}, {lectura.temperatura_c:.1f} °C, "
                         f"{lectura.condicion}")
            except CiudadNoEncontrada:
                raise
            except ErrorOpenWeather as error:
                aviso = f"No se ha podido comprobar la ciudad ({error})"
        self.localizaciones.asignar(ws_id, ciudad)
        LOG.info("Ciudad de %s: %s", ws_id, ciudad, extra={"color": "verde"})
        return aviso

    def tabla(self):
        """Filas (ws_id, ubicación, estado, ciudad) y un aviso si API_Central falla."""
        ciudades = self.localizaciones.actuales()
        aviso = None
        try:
            estaciones = {e["ws_id"]: e for e in self.api.estaciones()}
        except ApiCentralNoResponde as error:
            estaciones = {}
            aviso = f"{error}: solo se muestran las ciudades guardadas"
        filas = []
        for ws_id in sorted(set(estaciones) | set(ciudades)):
            estacion = estaciones.get(ws_id, {})
            filas.append((ws_id, estacion.get("ubicacion", "?"),
                          estacion.get("estado", "?" if aviso else "NO EXISTE EN CENTRAL"),
                          ciudades.get(ws_id, "sin localización")))
        return filas, aviso


MENU = """1. Ver estaciones y sus ciudades
2. Asignar o cambiar la ciudad de una estación
3. Quitar la ciudad de una estación
0. Salir"""


def mostrar_tabla(oficina):
    filas, aviso = oficina.tabla()
    if aviso:
        consola.escribir(aviso, "amarillo")
    if not filas:
        consola.escribir("No hay estaciones en CENTRAL ni ciudades guardadas", "amarillo")
        return
    consola.escribir(f"{'Estación':<10} {'Ubicación':<22} {'Estado':<16} Ciudad", "negrita")
    for ws_id, ubicacion, estado, ciudad in filas:
        consola.escribir(f"{ws_id:<10} {ubicacion[:22]:<22} {estado:<16} {ciudad}",
                         "gris" if ciudad == "sin localización" else None)


def menu(oficina):
    while True:
        consola.escribir(f"\n--- WM_W | ciudades en {oficina.localizaciones.ruta} ---", "negrita")
        consola.escribir(MENU)
        opcion = consola.preguntar("Opción: ").strip()
        if opcion == "1":
            mostrar_tabla(oficina)
        elif opcion == "2":
            ws_id = consola.preguntar("Estación (p. ej. WS-04): ").strip()
            ciudad = consola.preguntar("Ciudad (p. ej. Alicante,ES): ").strip()
            try:
                aviso = oficina.asignar(ws_id, ciudad)
            except CiudadNoEncontrada as error:
                consola.escribir(f"No se guarda: {error}", "rojo")
            except (ValueError, OSError) as error:
                consola.escribir(f"No se guarda: {error}", "rojo")
            else:
                # La confirmación ya sale en el log («Ciudad de WS-04: ...»).
                if aviso:
                    consola.escribir(aviso, "amarillo" if aviso.startswith(("Sin", "No")) else None)
        elif opcion == "3":
            ws_id = consola.preguntar("Estación: ").strip()
            try:
                quitada = oficina.localizaciones.quitar(ws_id)
            except OSError as error:
                consola.escribir(f"No se ha podido guardar: {error}", "rojo")
            else:
                consola.escribir(f"{ws_id} ya no tiene ciudad" if quitada
                                 else f"{ws_id} no tenía ciudad", "verde" if quitada else "amarillo")
        elif opcion == "0":
            return
        elif opcion:
            consola.escribir("Opción no válida", "amarillo")


def interrumpir(*_):
    raise KeyboardInterrupt  # SIGTERM (docker stop) igual que Ctrl+C


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default=os.getenv("WM_API_CENTRAL_URL", "http://localhost:8080"),
                        help="URL de API_Central")
    parser.add_argument("--fichero", default=os.getenv("WM_W_LOCALIZACIONES",
                                                       "data/localizaciones.json"),
                        help="Fichero de ciudades de las estaciones")
    parser.add_argument("--api-key-fichero", default=os.getenv("OPENWEATHER_API_KEY_FILE"),
                        help="Fichero con la API key de OpenWeather (si no hay variable)")
    args = parser.parse_args(argv)
    consola.configurar()

    api_key = cargar_api_key(args.api_key_fichero)
    openweather = ClienteOpenWeather(api_key) if api_key else None
    if openweather is None:
        LOG.warning("Sin API key de OpenWeather (OPENWEATHER_API_KEY): no se comprobarán las ciudades")
    oficina = OficinaClima(Localizaciones(args.fichero),
                           ClienteApiCentral(args.api, os.getenv("WM_W_TOKEN")), openweather)
    consola.escribir(f"WM_W · Weather Control Office (API_Central en {args.api})", "negrita")
    signal.signal(signal.SIGTERM, interrumpir)
    try:
        menu(oficina)
    except (KeyboardInterrupt, EOFError):
        pass
    LOG.info("WM_W detenido")


if __name__ == "__main__":
    main()
