"""Cliente de OpenWeather contra un servidor HTTP falso (Issue #19)."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import tempfile
import threading
import unittest
from unittest import mock
import urllib.parse

from openweather import (ApiKeyNoValida, CiudadNoEncontrada, ClienteOpenWeather,
                         LimiteSuperado, OpenWeatherNoResponde, RespuestaNoValida,
                         cargar_api_key, kelvin_a_celsius, leer_respuesta)

API_KEY = "clave-secreta-de-prueba-0123456789"

# Respuesta de ejemplo del enunciado (p. 8), recortada a lo que se usa.
RESPUESTA_ALICANTE = {
    "coord": {"lon": -0.4815, "lat": 38.3452},
    "weather": [{"id": 800, "main": "Clear", "description": "clear sky", "icon": "01d"}],
    "main": {"temp": 291.15, "feels_like": 290.6, "humidity": 60},
    "sys": {"country": "ES"},
    "name": "Alicante",
    "cod": 200,
}


class OpenWeatherFalso(BaseHTTPRequestHandler):
    """Responde según la ciudad pedida; apunta las consultas recibidas."""

    consultas = []

    def do_GET(self):
        consulta = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        OpenWeatherFalso.consultas.append(consulta)
        if consulta.get("appid") != [API_KEY]:
            self._json(401, {"cod": 401, "message": "Invalid API key."})
            return
        ciudad = consulta.get("q", [""])[0]
        if ciudad == "Alicante,ES":
            self._json(200, RESPUESTA_ALICANTE)
        elif ciudad == "Helada":
            self._json(200, {**RESPUESTA_ALICANTE, "name": "Helada", "sys": {},
                             "main": {"temp": 268.15},
                             "weather": [{"id": 601, "main": "Snow", "description": "snow"}]})
        elif ciudad == "Limite":
            self._json(429, {"cod": 429, "message": "Too many requests"})
        elif ciudad == "Rota":
            self._responder(200, b"<html>no es json</html>")
        elif ciudad == "Caida":
            self._json(503, {"cod": 503})
        else:
            self._json(404, {"cod": "404", "message": "city not found"})

    def _json(self, codigo, datos):
        self._responder(codigo, json.dumps(datos).encode())

    def _responder(self, codigo, cuerpo):
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def log_message(self, *_):
        pass


class PruebasClienteOpenWeather(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servidor = ThreadingHTTPServer(("127.0.0.1", 0), OpenWeatherFalso)
        threading.Thread(target=cls.servidor.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.servidor.server_address[1]}/data/2.5/weather"

    @classmethod
    def tearDownClass(cls):
        cls.servidor.shutdown()
        cls.servidor.server_close()

    def setUp(self):
        OpenWeatherFalso.consultas.clear()
        self.cliente = ClienteOpenWeather(API_KEY, url=self.url, timeout=2)

    def test_temperatura_en_celsius_desde_kelvin(self):
        lectura = self.cliente.consultar("Alicante,ES")
        self.assertEqual((lectura.ciudad, lectura.temperatura_c, lectura.condicion, lectura.codigo),
                         ("Alicante,ES", 18.0, "Clear", 800))
        # Sin units=metric: se convierte desde Kelvin como dice el enunciado (p. 8).
        self.assertNotIn("units", OpenWeatherFalso.consultas[-1])
        self.assertEqual(OpenWeatherFalso.consultas[-1]["q"], ["Alicante,ES"])

    def test_condiciones_adversas(self):
        lectura = self.cliente.consultar("Helada")
        self.assertEqual((lectura.ciudad, lectura.temperatura_c, lectura.condicion),
                         ("Helada", -5.0, "Snow"))

    def test_errores_tipados_sin_la_api_key(self):
        casos = [
            (ClienteOpenWeather("otra-key", url=self.url), "Alicante,ES", ApiKeyNoValida),
            (self.cliente, "Ciudad Inventada", CiudadNoEncontrada),
            (self.cliente, "Limite", LimiteSuperado),
            (self.cliente, "Rota", RespuestaNoValida),
            (self.cliente, "Caida", OpenWeatherNoResponde),
            (self.cliente, "", CiudadNoEncontrada),
            (self.cliente, "x" * 101, CiudadNoEncontrada),
        ]
        for cliente, ciudad, excepcion in casos:
            with self.subTest(ciudad=ciudad[:20], excepcion=excepcion.__name__):
                with self.assertRaises(excepcion) as contexto:
                    cliente.consultar(ciudad)
                self.assertNotIn(API_KEY, str(contexto.exception))
                self.assertIsNone(contexto.exception.__cause__)
        self.assertNotIn(API_KEY, repr(self.cliente))

    def test_servidor_que_no_responde(self):
        cliente = ClienteOpenWeather(API_KEY, url="http://127.0.0.1:9/weather", timeout=0.5)
        with self.assertRaises(OpenWeatherNoResponde) as contexto:
            cliente.consultar("Alicante,ES")
        self.assertNotIn(API_KEY, str(contexto.exception))

    def test_sin_api_key(self):
        with self.assertRaises(ApiKeyNoValida):
            ClienteOpenWeather(None)


class PruebasUtilidades(unittest.TestCase):
    def test_kelvin_a_celsius(self):
        self.assertEqual(kelvin_a_celsius(273.15), 0.0)
        self.assertEqual(kelvin_a_celsius(272.15), -1.0)

    def test_respuesta_incompleta(self):
        for datos in ({}, {"main": {"temp": "frío"}, "weather": [{"id": 1, "main": "X"}]},
                      {"main": {"temp": 280}, "weather": []}, []):
            with self.subTest(datos=datos), self.assertRaises(RespuestaNoValida):
                leer_respuesta(datos, "X")

    def test_api_key_en_un_fichero_con_bom(self):
        # Guardado con el Bloc de notas: el BOM no debe acabar pegado a la key.
        with tempfile.TemporaryDirectory() as carpeta:
            fichero = os.path.join(carpeta, "openweather.key")
            with open(fichero, "wb") as salida:
                salida.write(b"\xef\xbb\xbf" + API_KEY.encode() + b"\r\n")
            with mock.patch.dict(os.environ, {"OPENWEATHER_API_KEY": ""}):
                self.assertEqual(cargar_api_key(fichero), API_KEY)

    def test_api_key_de_variable_o_de_fichero(self):
        with tempfile.TemporaryDirectory() as carpeta:
            fichero = os.path.join(carpeta, "openweather.key")
            with open(fichero, "w", encoding="utf-8") as salida:
                salida.write(f"{API_KEY}\n")
            with mock.patch.dict(os.environ, {"OPENWEATHER_API_KEY": ""}):
                self.assertEqual(cargar_api_key(fichero), API_KEY)
                self.assertIsNone(cargar_api_key(os.path.join(carpeta, "no-existe.key")))
            with mock.patch.dict(os.environ, {"OPENWEATHER_API_KEY": "de-la-variable"}):
                self.assertEqual(cargar_api_key(fichero), "de-la-variable")


if __name__ == "__main__":
    unittest.main()
