"""Cliente de OpenWeather «Current weather data» para WM_W (Issue #19).

Una consulta por ciudad (enunciado, p. 7):
  GET https://api.openweathermap.org/data/2.5/weather?q={ciudad}&appid={API key}

No se pide units=metric: OpenWeather devuelve la temperatura en Kelvin
(p. 8, main.temp) y aquí se pasa a grados Celsius.

La API key nunca aparece en mensajes, excepciones ni logs: solo viaja en la
URL de la petición HTTPS. Se lee de OPENWEATHER_API_KEY o de un fichero
(*.key está en .gitignore).

Prueba manual con la key real:
  set OPENWEATHER_API_KEY=...        (PowerShell: $env:OPENWEATHER_API_KEY="...")
  python WM_W/openweather.py "Alicante,ES"
"""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.parse
import urllib.request

URL_OPENWEATHER = "https://api.openweathermap.org/data/2.5/weather"
CERO_ABSOLUTO_C = -273.15
MAX_CIUDAD = 100


@dataclass(frozen=True)
class Lectura:
    ciudad: str           # la que devuelve OpenWeather, p. ej. «Alicante,ES»
    temperatura_c: float
    condicion: str        # weather[0].main: Clear, Clouds, Rain, Snow...
    codigo: int           # weather[0].id (2xx tormenta, 5xx lluvia, 6xx nieve...)
    descripcion: str = ""


class ErrorOpenWeather(Exception):
    """Base de los errores del cliente. El texto nunca incluye la API key."""


class ApiKeyNoValida(ErrorOpenWeather):
    pass


class CiudadNoEncontrada(ErrorOpenWeather):
    pass


class LimiteSuperado(ErrorOpenWeather):
    pass


class OpenWeatherNoResponde(ErrorOpenWeather):
    pass


class RespuestaNoValida(ErrorOpenWeather):
    pass


def kelvin_a_celsius(kelvin):
    return round(kelvin + CERO_ABSOLUTO_C, 2)


def cargar_api_key(fichero=None):
    """OPENWEATHER_API_KEY o, si no, la primera línea del fichero indicado."""
    clave = os.getenv("OPENWEATHER_API_KEY", "").strip()
    if not clave and fichero:
        try:
            clave = Path(fichero).read_text(encoding="utf-8-sig").strip()
        except OSError:
            clave = ""
    return clave or None


def leer_respuesta(datos, ciudad_pedida):
    """Convierte el JSON de OpenWeather (p. 8) en una Lectura."""
    try:
        kelvin = datos["main"]["temp"]
        tiempo = datos["weather"][0]
        if isinstance(kelvin, bool) or not isinstance(kelvin, (int, float)):
            raise TypeError("main.temp no es un número")
        nombre = datos.get("name") or ciudad_pedida
        pais = (datos.get("sys") or {}).get("country")
        return Lectura(ciudad=f"{nombre},{pais}" if pais else nombre,
                       temperatura_c=kelvin_a_celsius(kelvin),
                       condicion=str(tiempo["main"]), codigo=int(tiempo["id"]),
                       descripcion=str(tiempo.get("description", "")))
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as error:
        raise RespuestaNoValida(f"Respuesta de OpenWeather sin los datos esperados ({error})") from None


class ClienteOpenWeather:
    def __init__(self, api_key, url=URL_OPENWEATHER, timeout=5.0):
        if not api_key:
            raise ApiKeyNoValida("Falta la API key de OpenWeather (OPENWEATHER_API_KEY)")
        self._api_key = api_key
        self.url = url
        self.timeout = timeout

    def __repr__(self):
        return f"ClienteOpenWeather(url={self.url!r})"  # sin la key

    def consultar(self, ciudad):
        """Clima actual de «Ciudad» o «Ciudad,PAÍS». Lanza un ErrorOpenWeather."""
        ciudad = (ciudad or "").strip()
        if not 0 < len(ciudad) <= MAX_CIUDAD:
            raise CiudadNoEncontrada("Indica una ciudad (por ejemplo, Alicante,ES)")
        consulta = urllib.parse.urlencode({"q": ciudad, "appid": self._api_key})
        peticion = urllib.request.Request(f"{self.url}?{consulta}",
                                          headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(peticion, timeout=self.timeout) as respuesta:
                cuerpo = respuesta.read()
        except urllib.error.HTTPError as error:
            error.close()
            # Mensajes propios: ni el cuerpo ni la URL de error (llevan la key).
            if error.code == 401:
                raise ApiKeyNoValida("OpenWeather rechaza la API key (401)") from None
            if error.code == 404:
                raise CiudadNoEncontrada(f"OpenWeather no conoce la ciudad «{ciudad}»") from None
            if error.code == 429:
                raise LimiteSuperado("Límite de llamadas del plan gratuito superado (429)") from None
            raise OpenWeatherNoResponde(f"OpenWeather respondió {error.code}") from None
        except (urllib.error.URLError, OSError) as error:
            # Incluye timeouts y fallos de DNS o TLS.
            motivo = getattr(error, "reason", None) or type(error).__name__
            raise OpenWeatherNoResponde(f"OpenWeather no responde ({motivo})") from None
        try:
            datos = json.loads(cuerpo)
        except ValueError:
            raise RespuestaNoValida("OpenWeather no ha devuelto JSON") from None
        return leer_respuesta(datos, ciudad)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    ciudad = argv[0] if argv else "Alicante,ES"
    try:
        lectura = ClienteOpenWeather(cargar_api_key()).consultar(ciudad)
    except ErrorOpenWeather as error:
        print(f"Error: {error}")
        return 1
    print(f"{lectura.ciudad}: {lectura.temperatura_c:.1f} °C, {lectura.condicion} "
          f"({lectura.descripcion}, código {lectura.codigo})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
