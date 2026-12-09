"""Ciudades de las estaciones en WM_W: fichero en caliente y menú (Issue #20)."""

import json
import os
from pathlib import Path
import tempfile
import unittest

from localizaciones import Localizaciones, validar
from openweather import CiudadNoEncontrada, Lectura, OpenWeatherNoResponde
from WM_W import ApiCentralNoResponde, OficinaClima


def escribir_a_mano(ruta, datos, adelantar_s=2):
    """Como un editor: reescribe el fichero. Se adelanta la fecha de modificación
    por si el sistema de ficheros tiene poca resolución."""
    texto = datos if isinstance(datos, str) else json.dumps(datos)
    Path(ruta).write_text(texto, encoding="utf-8")
    estado = os.stat(ruta)
    os.utime(ruta, ns=(estado.st_atime_ns, estado.st_mtime_ns + adelantar_s * 10**9))


class PruebasLocalizaciones(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.ruta = Path(temporal.name) / "data" / "localizaciones.json"

    def test_sin_fichero_no_hay_ciudades(self):
        self.assertEqual(Localizaciones(self.ruta).actuales(), {})

    def test_asignar_y_quitar_se_guardan_en_el_fichero(self):
        localizaciones = Localizaciones(self.ruta)
        localizaciones.asignar("WS-04", "Alicante,ES")
        localizaciones.asignar("WS-05", " Madrid,ES ")
        self.assertEqual(json.loads(self.ruta.read_text(encoding="utf-8")),
                         {"WS-04": "Alicante,ES", "WS-05": "Madrid,ES"})
        self.assertTrue(localizaciones.quitar("WS-04"))
        self.assertFalse(localizaciones.quitar("WS-04"))
        self.assertEqual(Localizaciones(self.ruta).actuales(), {"WS-05": "Madrid,ES"})
        self.assertFalse(self.ruta.with_suffix(".json.tmp").exists(), "sin temporales sueltos")
        with self.assertRaises(ValueError):
            localizaciones.asignar("WS-04", "")

    def test_un_cambio_a_mano_se_ve_sin_reiniciar(self):
        localizaciones = Localizaciones(self.ruta)
        localizaciones.asignar("WS-04", "Alicante,ES")
        with self.assertLogs("WM_W", "INFO"):
            escribir_a_mano(self.ruta, {"WS-04": "Oslo,NO"})
            self.assertEqual(localizaciones.actuales(), {"WS-04": "Oslo,NO"})

    def test_un_fichero_roto_mantiene_las_ciudades_anteriores(self):
        localizaciones = Localizaciones(self.ruta)
        localizaciones.asignar("WS-04", "Alicante,ES")
        with self.assertLogs("WM_W", "WARNING") as avisos:
            escribir_a_mano(self.ruta, '{"WS-04": "Oslo,NO"')  # falta la llave
            self.assertEqual(localizaciones.actuales(), {"WS-04": "Alicante,ES"})
            self.assertEqual(localizaciones.actuales(), {"WS-04": "Alicante,ES"})
        self.assertEqual(len(avisos.records), 1, "se avisa una vez, no cada 4 s")
        escribir_a_mano(self.ruta, {"WS-04": "Oslo,NO"}, adelantar_s=4)
        self.assertEqual(localizaciones.actuales(), {"WS-04": "Oslo,NO"})

    def test_asignar_no_pisa_un_cambio_hecho_a_mano(self):
        localizaciones = Localizaciones(self.ruta)
        localizaciones.asignar("WS-04", "Alicante,ES")
        escribir_a_mano(self.ruta, {"WS-04": "Alicante,ES", "WS-07": "Murcia,ES"})
        localizaciones.asignar("WS-05", "Madrid,ES")
        self.assertEqual(set(json.loads(self.ruta.read_text(encoding="utf-8"))),
                         {"WS-04", "WS-05", "WS-07"})

    def test_fichero_guardado_con_bom(self):
        # El Bloc de notas y PowerShell de Windows guardan a veces UTF-8 con BOM.
        self.ruta.parent.mkdir(parents=True)
        self.ruta.write_bytes(b"\xef\xbb\xbf" + json.dumps({"WS-04": "Oslo,NO"}).encode())
        self.assertEqual(Localizaciones(self.ruta).actuales(), {"WS-04": "Oslo,NO"})

    def test_validar_descarta_entradas_raras(self):
        buenas, malas = validar({"WS-04": "Alicante,ES", "WS-05": "", "WS-06": 3, "": "X"})
        self.assertEqual(buenas, {"WS-04": "Alicante,ES"})
        self.assertEqual(sorted(malas), ["", "WS-05", "WS-06"])
        with self.assertRaises(ValueError):
            validar(["WS-04"])


class OpenWeatherDePrueba:
    def __init__(self, fallo=None):
        self.fallo = fallo

    def consultar(self, ciudad):
        if ciudad == "Inventada":
            raise CiudadNoEncontrada("OpenWeather no conoce la ciudad «Inventada»")
        if self.fallo:
            raise self.fallo
        return Lectura(ciudad, 12.0, "Clouds", 803)


class ApiDePrueba:
    def __init__(self, estaciones=None):
        self._estaciones = estaciones

    def estaciones(self):
        if self._estaciones is None:
            raise ApiCentralNoResponde("API_Central no responde (prueba)")
        return self._estaciones


class PruebasOficina(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.localizaciones = Localizaciones(Path(temporal.name) / "localizaciones.json")
        self.api = ApiDePrueba([{"ws_id": "WS-04", "ubicacion": "River Park",
                                 "estado": "DISPONIBLE"},
                                {"ws_id": "WS-05", "ubicacion": "Central Park",
                                 "estado": "DESCONECTADA"}])

    def oficina(self, openweather=OpenWeatherDePrueba()):
        return OficinaClima(self.localizaciones, self.api, openweather)

    def test_la_ciudad_se_comprueba_antes_de_guardar(self):
        with self.assertLogs("WM_W", "INFO"):
            aviso = self.oficina().asignar("WS-04", "Alicante,ES")
        self.assertIn("12.0 °C", aviso)
        with self.assertRaises(CiudadNoEncontrada):
            self.oficina().asignar("WS-05", "Inventada")
        self.assertEqual(self.localizaciones.actuales(), {"WS-04": "Alicante,ES"})

    def test_sin_openweather_se_guarda_con_aviso(self):
        for openweather in (None, OpenWeatherDePrueba(OpenWeatherNoResponde("caído"))):
            with self.subTest(openweather=openweather), self.assertLogs("WM_W", "INFO"):
                aviso = self.oficina(openweather).asignar("WS-04", "Alicante,ES")
                self.assertTrue(aviso.startswith(("Sin", "No")))
        self.assertEqual(self.localizaciones.actuales(), {"WS-04": "Alicante,ES"})

    def test_tabla_con_estaciones_de_central_y_sin_localizacion(self):
        self.localizaciones.asignar("WS-04", "Alicante,ES")
        self.localizaciones.asignar("WS-99", "Oslo,NO")
        filas, aviso = self.oficina().tabla()
        self.assertIsNone(aviso)
        self.assertEqual(filas, [
            ("WS-04", "River Park", "DISPONIBLE", "Alicante,ES"),
            ("WS-05", "Central Park", "DESCONECTADA", "sin localización"),
            ("WS-99", "?", "NO EXISTE EN CENTRAL", "Oslo,NO"),
        ])

    def test_tabla_con_api_central_caida(self):
        self.localizaciones.asignar("WS-04", "Alicante,ES")
        self.api = ApiDePrueba(None)
        filas, aviso = self.oficina().tabla()
        self.assertIn("no responde", aviso)
        self.assertEqual(filas, [("WS-04", "?", "?", "Alicante,ES")])


if __name__ == "__main__":
    unittest.main()
