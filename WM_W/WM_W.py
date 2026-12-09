"""WM_W · Weather Control Office (Release 2).

Cada 4 segundos consulta en OpenWeather el clima de la ciudad de cada
estación y avisa a CENTRAL por API_Central (enunciado, p. 5):

- Temperatura bajo 0 °C, lluvia, llovizna, tormenta o nieve: alerta
  (PUT /api/v1/alertas/{ws_id}). CENTRAL deja la estación fuera de servicio
  cuando termina el riego en curso.
- Clima favorable de nuevo: cancelación (DELETE /api/v1/alertas/{ws_id}).
- Cada lectura se envía también como información para el Front
  (PUT /api/v1/clima/{ws_id}).

Las ciudades se cambian desde el menú o editando el fichero, sin reiniciar
nada (#20): el siguiente ciclo ya usa la nueva.

Variables de entorno (o ficheros en data/, que no se suben a Git):
  WM_API_CENTRAL_URL    URL de API_Central (http://localhost:8080)
  WM_W_LOCALIZACIONES   fichero de ciudades (data/localizaciones.json)
  OPENWEATHER_API_KEY   API key de OpenWeather   (o data/openweather.key)
  WM_W_TOKEN            token de WM_W en CENTRAL (o data/wm_w.token)
  WM_W_INTERVALO        segundos entre consultas (4)
"""

import argparse
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import consola  # noqa: E402
from common.configuracion import positivo  # noqa: E402
from localizaciones import Localizaciones  # noqa: E402
from openweather import (CiudadNoEncontrada, ClienteOpenWeather, ErrorOpenWeather,  # noqa: E402
                         cargar_api_key)

LOG = logging.getLogger("WM_W")

INTERVALO_S = 4.0
# Cada cuántos segundos se repite una alerta ya notificada (PUT idempotente):
# si CENTRAL se reinicia o perdió el aviso, lo recupera en ese plazo.
REENVIO_S = 60.0
LIMITE_PLAN_POR_MIN = 60   # plan gratuito de OpenWeather (enunciado, p. 6)
CONDICIONES_LLUVIA = {"Rain", "Drizzle", "Thunderstorm"}


def motivo_alerta(lectura):
    """HELADA, LLUVIA, NIEVE o None si se puede regar."""
    if lectura.temperatura_c < 0:
        return "HELADA"
    if lectura.condicion == "Snow":
        return "NIEVE"
    if lectura.condicion in CONDICIONES_LLUVIA:
        return "LLUVIA"
    return None


class ApiCentralNoResponde(Exception):
    """No se pudo hablar con API_Central (CENTRAL caída, red, URL o token)."""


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

    def enviar_clima(self, ws_id, datos):
        self._pedir("PUT", f"/clima/{urllib.parse.quote(ws_id)}", datos)

    def activar_alerta(self, ws_id, datos):
        self._pedir("PUT", f"/alertas/{urllib.parse.quote(ws_id)}", datos)

    def cancelar_alerta(self, ws_id):
        self._pedir("DELETE", f"/alertas/{urllib.parse.quote(ws_id)}")


class OficinaClima:
    """Estado de WM_W compartido entre el menú y el ciclo de consultas."""

    def __init__(self, localizaciones, api, openweather=None, reloj=time.monotonic):
        self.localizaciones = localizaciones
        self.api = api
        self.openweather = openweather  # None si no hay API key
        self.reloj = reloj
        self._lock = threading.Lock()
        # Última situación de cada estación, para el menú:
        # {ws_id: {ciudad, lectura, motivo, error, hora}}
        self.situacion = {}
        # Lo que CENTRAL sabe de cada estación: {ws_id: (motivo o None, cuándo se envió)}
        self._notificado = {}
        self._fallos = set()  # avisos de error ya mostrados (se repiten solo al cambiar)
        self._aviso_limite = False

    # --- Menú (#20) ---------------------------------------------------------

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

    def lecturas(self):
        with self._lock:
            return {ws_id: dict(datos) for ws_id, datos in sorted(self.situacion.items())}

    # --- Ciclo de consultas (#21) -------------------------------------------

    def _avisar_fallo(self, clave, texto):
        """Un error que se repite cada 4 s se avisa solo la primera vez."""
        if clave not in self._fallos:
            self._fallos.add(clave)
            LOG.warning(texto)

    def _resuelto(self, clave, texto=None):
        if clave in self._fallos:
            self._fallos.discard(clave)
            if texto:
                LOG.info(texto, extra={"color": "verde"})

    def ciclo(self, intervalo_s=INTERVALO_S):
        """Una vuelta: consulta cada ciudad una vez y notifica a CENTRAL lo que cambie."""
        ciudades = self.localizaciones.actuales()
        por_ciudad = {}
        for ws_id, ciudad in ciudades.items():
            por_ciudad.setdefault(ciudad.casefold(), (ciudad, []))[1].append(ws_id)
        self._comprobar_limite(len(por_ciudad), intervalo_s)

        for ciudad, estaciones in por_ciudad.values():
            try:
                lectura = self.openweather.consultar(ciudad)
            except ErrorOpenWeather as error:
                # Se mantiene el último estado conocido: sin datos no se decide nada.
                self._avisar_fallo(("ow", ciudad), f"Sin datos de {ciudad}: {error}")
                for ws_id in estaciones:
                    self._anotar(ws_id, ciudad, None, error=str(error))
                    # CENTRAL y el Front también deben saberlo («Imposible acceder al clima»).
                    try:
                        self.api.enviar_clima(ws_id, {"ciudad": ciudad, "error": str(error)[:100]})
                    except ApiCentralNoResponde as fallo:
                        self._avisar_fallo(("api", ws_id),
                                           f"No se pudo informar a CENTRAL ({ws_id}): {fallo}")
                continue
            self._resuelto(("ow", ciudad), f"OpenWeather vuelve a dar datos de {ciudad}")
            motivo = motivo_alerta(lectura)
            for ws_id in estaciones:
                self._anotar(ws_id, ciudad, lectura, motivo=motivo)
                self._notificar(ws_id, ciudad, lectura, motivo)

        # Estación a la que se le quitó la ciudad: no debe quedarse con una alerta.
        for ws_id in set(self._notificado) - set(ciudades):
            if self._notificado[ws_id][0] is not None:
                self._cancelar(ws_id, "ya no tiene ciudad")
            else:
                del self._notificado[ws_id]
        with self._lock:
            for ws_id in set(self.situacion) - set(ciudades):
                del self.situacion[ws_id]

    def _comprobar_limite(self, numero_ciudades, intervalo_s):
        por_minuto = numero_ciudades * 60 / intervalo_s
        if por_minuto > LIMITE_PLAN_POR_MIN and not self._aviso_limite:
            LOG.warning("%d ciudades cada %.0f s son %.0f consultas por minuto: el plan "
                        "gratuito admite %d", numero_ciudades, intervalo_s, por_minuto,
                        LIMITE_PLAN_POR_MIN)
        self._aviso_limite = por_minuto > LIMITE_PLAN_POR_MIN

    def _anotar(self, ws_id, ciudad, lectura, motivo=None, error=None):
        with self._lock:
            anterior = self.situacion.get(ws_id, {})
            if lectura is None:
                # Se conserva la última lectura buena para el menú.
                self.situacion[ws_id] = {**anterior, "ciudad": ciudad, "error": error}
            else:
                self.situacion[ws_id] = {"ciudad": ciudad, "lectura": lectura, "motivo": motivo,
                                         "error": None,
                                         "hora": datetime.now().strftime("%H:%M:%S")}

    def _notificar(self, ws_id, ciudad, lectura, motivo):
        datos = {"ciudad": lectura.ciudad, "temperatura_c": lectura.temperatura_c,
                 "condicion": lectura.condicion}
        try:
            self.api.enviar_clima(ws_id, datos)
        except ApiCentralNoResponde as error:
            self._avisar_fallo(("api", ws_id), f"No se pudo enviar el clima de {ws_id}: {error}")
            return  # sin CENTRAL tampoco llegará la alerta: se reintenta en el próximo ciclo
        anterior = self._notificado.get(ws_id)
        repetir = anterior is not None and self.reloj() - anterior[1] >= REENVIO_S
        if anterior is not None and anterior[0] == motivo and not repetir:
            self._resuelto(("api", ws_id), f"API_Central vuelve a responder ({ws_id})")
            return
        try:
            if motivo is None:
                self.api.cancelar_alerta(ws_id)
            else:
                self.api.activar_alerta(ws_id, {**datos, "motivo": motivo})
        except ApiCentralNoResponde as error:
            self._avisar_fallo(("api", ws_id), f"No se pudo notificar a CENTRAL ({ws_id}): {error}")
            return
        self._resuelto(("api", ws_id), f"API_Central vuelve a responder ({ws_id})")
        self._notificado[ws_id] = (motivo, self.reloj())
        cambio = anterior is None or anterior[0] != motivo
        if cambio and motivo is not None:
            LOG.warning("ALERTA %s en %s (%s: %.1f °C, %s): notificada a CENTRAL", motivo, ws_id,
                        lectura.ciudad, lectura.temperatura_c, lectura.condicion,
                        extra={"color": "rojo"})
        elif cambio and anterior is not None:
            LOG.info("Clima favorable en %s (%s: %.1f °C, %s): alerta cancelada", ws_id,
                     lectura.ciudad, lectura.temperatura_c, lectura.condicion,
                     extra={"color": "verde"})
        elif cambio:
            # Primera lectura de la estación: CENTRAL queda sin alerta.
            LOG.info("%s (%s): %.1f °C, %s, se puede regar", ws_id, lectura.ciudad,
                     lectura.temperatura_c, lectura.condicion)

    def _cancelar(self, ws_id, por_que):
        try:
            self.api.cancelar_alerta(ws_id)
        except ApiCentralNoResponde as error:
            self._avisar_fallo(("api", ws_id), f"No se pudo cancelar la alerta de {ws_id}: {error}")
            return
        del self._notificado[ws_id]
        LOG.info("Alerta de %s cancelada: %s", ws_id, por_que, extra={"color": "verde"})

    def ejecutar(self, parada, intervalo_s=INTERVALO_S):
        """Hilo del ciclo: una vuelta cada intervalo_s, cuente lo que cuente cada una."""
        siguiente = time.monotonic()
        while not parada.is_set():
            try:
                self.ciclo(intervalo_s)
            except Exception:  # noqa: BLE001
                # El hilo nunca debe morir: sin él WM_W deja de vigilar el clima.
                LOG.exception("Error inesperado en el ciclo de WM_W")
            siguiente += intervalo_s
            espera = siguiente - time.monotonic()
            if espera < 0:  # la vuelta tardó más que el intervalo: no acumular retraso
                siguiente, espera = time.monotonic(), 0
            parada.wait(espera)


MENU = """1. Ver estaciones y sus ciudades
2. Asignar o cambiar la ciudad de una estación
3. Quitar la ciudad de una estación
4. Ver últimas lecturas y alertas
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


def mostrar_lecturas(oficina):
    lecturas = oficina.lecturas()
    if not lecturas:
        consola.escribir("Aún no hay lecturas (¿hay ciudades asignadas y API key?)", "amarillo")
        return
    consola.escribir(f"{'Estación':<10} {'Ciudad':<20} {'Temp.':>7}  {'Tiempo':<13} "
                     f"{'Hora':<9} Situación", "negrita")
    for ws_id, datos in lecturas.items():
        lectura = datos.get("lectura")
        temperatura = f"{lectura.temperatura_c:.1f} °C" if lectura else "–"
        condicion = lectura.condicion if lectura else "–"
        if datos.get("error"):
            situacion, color = f"sin datos ({datos['error']})", "amarillo"
        elif datos.get("motivo"):
            situacion, color = f"ALERTA {datos['motivo']}", "rojo"
        else:
            situacion, color = "se puede regar", "verde"
        consola.escribir(f"{ws_id:<10} {datos['ciudad'][:20]:<20} {temperatura:>7}  "
                         f"{condicion:<13} {datos.get('hora', '–'):<9} {situacion}", color)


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
            except (CiudadNoEncontrada, ValueError, OSError) as error:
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
        elif opcion == "4":
            mostrar_lecturas(oficina)
        elif opcion == "0":
            return
        elif opcion:
            consola.escribir("Opción no válida", "amarillo")


def leer_secreto(variable, fichero):
    """Variable de entorno o, si no está, la primera línea del fichero."""
    valor = os.getenv(variable, "").strip()
    if not valor and fichero:
        try:
            valor = Path(fichero).read_text(encoding="utf-8-sig").strip()
        except OSError:
            valor = ""
    return valor or None


def interrumpir(*_):
    raise KeyboardInterrupt  # SIGTERM (docker stop) igual que Ctrl+C


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default=os.getenv("WM_API_CENTRAL_URL", "http://localhost:8080"),
                        help="URL de API_Central (http://IP_CENTRAL:8080)")
    parser.add_argument("--fichero", default=os.getenv("WM_W_LOCALIZACIONES",
                                                       "data/localizaciones.json"),
                        help="Fichero de ciudades de las estaciones")
    parser.add_argument("--intervalo", type=positivo,
                        default=os.getenv("WM_W_INTERVALO", str(INTERVALO_S)),
                        help="Segundos entre consultas a OpenWeather (4)")
    parser.add_argument("--api-key-fichero",
                        default=os.getenv("OPENWEATHER_API_KEY_FILE", "data/openweather.key"))
    parser.add_argument("--token-fichero", default=os.getenv("WM_W_TOKEN_FILE", "data/wm_w.token"))
    args = parser.parse_args(argv)
    consola.configurar()

    api_key = cargar_api_key(args.api_key_fichero)
    token = leer_secreto("WM_W_TOKEN", args.token_fichero)
    openweather = ClienteOpenWeather(api_key) if api_key else None
    oficina = OficinaClima(Localizaciones(args.fichero), ClienteApiCentral(args.api, token),
                           openweather)
    consola.escribir(f"WM_W · Weather Control Office (API_Central en {args.api}, "
                     f"consulta cada {args.intervalo:g} s)", "negrita")
    if not token:
        LOG.warning("Sin WM_W_TOKEN (ni %s): CENTRAL rechazará las alertas", args.token_fichero)

    parada = threading.Event()
    if openweather is None:
        LOG.error("Sin API key de OpenWeather (OPENWEATHER_API_KEY o %s): no se consulta el "
                  "clima. El menú sigue disponible para preparar las ciudades",
                  args.api_key_fichero)
    else:
        threading.Thread(target=oficina.ejecutar, args=(parada, args.intervalo),
                         daemon=True).start()
    signal.signal(signal.SIGTERM, interrumpir)
    try:
        try:
            menu(oficina)
        except EOFError:
            # Sin teclado (Docker sin -it): se sigue vigilando el clima sin menú.
            LOG.info("Sin entrada estándar: WM_W funciona sin menú")
            while not parada.wait(1):
                pass
    except KeyboardInterrupt:
        pass
    finally:
        parada.set()
        LOG.info("WM_W detenido")


if __name__ == "__main__":
    main()
