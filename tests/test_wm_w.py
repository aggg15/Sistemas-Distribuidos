"""Ciclo de WM_W: consulta del clima, regla de alerta y avisos a CENTRAL (Issue #21)."""

from pathlib import Path
import tempfile
import threading
import unittest

from localizaciones import Localizaciones
from openweather import Lectura, LimiteSuperado
from panel_web import RegistroEventos, crear_panel
from WM_Central import CentralTCP
from WM_W import (REENVIO_S, ApiCentralNoResponde, ClienteApiCentral, OficinaClima,
                  motivo_alerta)

TOKEN = "token-de-wm-w-para-pruebas"


class OpenWeatherDePrueba:
    """Clima fijado por la prueba para cada ciudad; apunta las consultas."""

    def __init__(self):
        self.clima = {}
        self.consultas = []

    def consultar(self, ciudad):
        self.consultas.append(ciudad)
        valor = self.clima[ciudad]
        if isinstance(valor, Exception):
            raise valor
        temperatura, condicion = valor
        return Lectura(ciudad, temperatura, condicion, 800)


class ApiDePrueba:
    """Apunta las llamadas a API_Central; con caida=True todas fallan."""

    def __init__(self):
        self.llamadas = []
        self.caida = False

    def _apuntar(self, *llamada):
        if self.caida:
            raise ApiCentralNoResponde("API_Central no responde (prueba)")
        self.llamadas.append(llamada)

    def enviar_clima(self, ws_id, datos):
        self._apuntar("CLIMA", ws_id)

    def activar_alerta(self, ws_id, datos):
        self._apuntar("ALERTA", ws_id, datos["motivo"])

    def cancelar_alerta(self, ws_id):
        self._apuntar("CANCELAR", ws_id)

    def alertas(self):
        return [llamada for llamada in self.llamadas if llamada[0] != "CLIMA"]


class PruebasRegla(unittest.TestCase):
    def test_motivo_alerta(self):
        casos = [((-0.5, "Clear"), "HELADA"), ((0.0, "Clear"), None), ((12, "Rain"), "LLUVIA"),
                 ((12, "Drizzle"), "LLUVIA"), ((12, "Thunderstorm"), "LLUVIA"),
                 ((1, "Snow"), "NIEVE"), ((-3, "Snow"), "HELADA"), ((25, "Clouds"), None)]
        for (temperatura, condicion), esperado in casos:
            with self.subTest(temperatura=temperatura, condicion=condicion):
                self.assertEqual(motivo_alerta(Lectura("X", temperatura, condicion, 0)), esperado)


class PruebasCiclo(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.localizaciones = Localizaciones(Path(temporal.name) / "localizaciones.json")
        self.openweather = OpenWeatherDePrueba()
        self.api = ApiDePrueba()
        self.ahora = 0.0
        self.oficina = OficinaClima(self.localizaciones, self.api, self.openweather,
                                    reloj=lambda: self.ahora)

    def ciclo(self, segundos=4):
        self.oficina.ciclo()
        self.ahora += segundos

    def test_una_consulta_por_ciudad(self):
        self.localizaciones.asignar("WS-04", "Alicante,ES")
        self.localizaciones.asignar("WS-05", "alicante,es")
        self.localizaciones.asignar("WS-07", "Madrid,ES")
        self.openweather.clima = {"Alicante,ES": (18, "Clear"), "alicante,es": (18, "Clear"),
                                  "Madrid,ES": (10, "Clouds")}
        with self.assertLogs("WM_W", "INFO"):
            self.ciclo()
        self.assertEqual(sorted(self.openweather.consultas), ["Alicante,ES", "Madrid,ES"])
        self.assertEqual(len([l for l in self.api.llamadas if l[0] == "CLIMA"]), 3)

    def test_helada_alerta_una_vez_y_se_cancela_al_mejorar(self):
        self.localizaciones.asignar("WS-04", "Oslo,NO")
        self.openweather.clima["Oslo,NO"] = (-4.0, "Clear")
        with self.assertLogs("WM_W", "WARNING") as avisos:
            self.ciclo()
        self.assertIn("ALERTA HELADA en WS-04", avisos.output[0])
        for _ in range(3):
            self.ciclo()
        self.assertEqual(self.api.alertas(), [("ALERTA", "WS-04", "HELADA")],
                         "no se repite en cada ciclo")
        self.assertEqual(len(self.api.llamadas), 1 + 4, "el clima sí se envía en cada ciclo")
        self.assertEqual(self.oficina.lecturas()["WS-04"]["motivo"], "HELADA")

        self.openweather.clima["Oslo,NO"] = (3.0, "Clear")
        with self.assertLogs("WM_W", "INFO") as avisos:
            self.ciclo()
        self.assertIn("alerta cancelada", avisos.output[0])
        self.assertEqual(self.api.alertas()[-1], ("CANCELAR", "WS-04"))
        self.assertIsNone(self.oficina.lecturas()["WS-04"]["motivo"])

    def test_cambiar_la_ciudad_surte_efecto_en_el_siguiente_ciclo(self):
        self.localizaciones.asignar("WS-04", "Alicante,ES")
        self.openweather.clima = {"Alicante,ES": (18, "Clear"), "Oslo,NO": (-4, "Snow")}
        with self.assertLogs("WM_W", "INFO"):
            self.ciclo()
        self.assertEqual(self.api.alertas(), [("CANCELAR", "WS-04")],
                         "la primera lectura deja a CENTRAL sin alerta")
        self.localizaciones.asignar("WS-04", "Oslo,NO")
        with self.assertLogs("WM_W", "WARNING"):
            self.ciclo()
        self.assertEqual(self.api.alertas()[-1], ("ALERTA", "WS-04", "HELADA"))

    def test_la_alerta_se_repite_cada_cierto_tiempo(self):
        # Por si CENTRAL se reinició y perdió el aviso (PUT idempotente).
        self.localizaciones.asignar("WS-04", "Oslo,NO")
        self.openweather.clima["Oslo,NO"] = (-4.0, "Clear")
        with self.assertLogs("WM_W", "WARNING"):
            self.ciclo(segundos=REENVIO_S)
        self.ciclo()
        self.assertEqual(self.api.alertas(), [("ALERTA", "WS-04", "HELADA")] * 2)

    def test_sin_datos_de_openweather_se_mantiene_el_estado(self):
        self.localizaciones.asignar("WS-04", "Oslo,NO")
        self.openweather.clima["Oslo,NO"] = (-4.0, "Clear")
        with self.assertLogs("WM_W", "WARNING"):
            self.ciclo()
        self.openweather.clima["Oslo,NO"] = LimiteSuperado("Límite superado (429)")
        with self.assertLogs("WM_W", "WARNING") as avisos:
            self.ciclo()
            self.ciclo()
        self.assertEqual(len(avisos.records), 1, "el fallo se avisa una vez")
        self.assertEqual(self.api.alertas(), [("ALERTA", "WS-04", "HELADA")], "no se cancela")
        situacion = self.oficina.lecturas()["WS-04"]
        self.assertIn("429", situacion["error"])
        self.assertEqual(situacion["lectura"].temperatura_c, -4.0, "se conserva la última")

    def test_si_central_falla_se_reintenta_en_el_siguiente_ciclo(self):
        self.localizaciones.asignar("WS-04", "Oslo,NO")
        self.openweather.clima["Oslo,NO"] = (-4.0, "Clear")
        self.api.caida = True
        with self.assertLogs("WM_W", "WARNING") as avisos:
            self.ciclo()
            self.ciclo()
        self.assertEqual(len(avisos.records), 1)
        self.api.caida = False
        with self.assertLogs("WM_W", "INFO"):
            self.ciclo()
        self.assertEqual(self.api.alertas(), [("ALERTA", "WS-04", "HELADA")])

    def test_quitar_la_ciudad_cancela_la_alerta(self):
        self.localizaciones.asignar("WS-04", "Oslo,NO")
        self.openweather.clima["Oslo,NO"] = (-4.0, "Clear")
        with self.assertLogs("WM_W", "WARNING"):
            self.ciclo()
        self.localizaciones.quitar("WS-04")
        with self.assertLogs("WM_W", "INFO"):
            self.ciclo()
        self.assertEqual(self.api.alertas()[-1], ("CANCELAR", "WS-04"))
        self.assertNotIn("WS-04", self.oficina.lecturas())

    def test_aviso_si_se_supera_el_plan_gratuito(self):
        for numero in range(17):  # 17 ciudades cada 4 s = 255 consultas por minuto
            ciudad = f"Ciudad{numero}"
            self.localizaciones.asignar(f"WS-{numero}", ciudad)
            self.openweather.clima[ciudad] = (10, "Clear")
        with self.assertLogs("WM_W", "WARNING") as avisos:
            self.ciclo()
        self.assertTrue(any("plan" in linea for linea in avisos.output))


class PruebasConApiCentralReal(unittest.TestCase):
    """WM_W con su cliente HTTP real contra el servidor de API_Central de CENTRAL."""

    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.central = CentralTCP(timeout=1, ruta_bd=f"{temporal.name}/wm.db")
        self.central.bd.registrar_estacion("WS-04", "River Park")
        self.central.registro.registrar("WS-04", "River Park", sesion=object())
        self.central.gestor.publicar = lambda *_: True
        servidor = crear_panel(self.central, RegistroEventos(), host="127.0.0.1", puerto=0,
                               token_wm_w=TOKEN)
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        self.addCleanup(servidor.server_close)
        self.addCleanup(servidor.shutdown)
        self.url = f"http://127.0.0.1:{servidor.server_address[1]}"
        self.localizaciones = Localizaciones(Path(temporal.name) / "localizaciones.json")
        self.localizaciones.asignar("WS-04", "Oslo,NO")
        self.openweather = OpenWeatherDePrueba()

    def estado(self):
        return self.central.registro.estado()["WS-04"]

    def test_helada_deja_la_estacion_fuera_de_servicio_y_se_restaura(self):
        oficina = OficinaClima(self.localizaciones, ClienteApiCentral(self.url, TOKEN),
                               self.openweather)
        self.openweather.clima["Oslo,NO"] = (-4.0, "Snow")
        with self.assertLogs("WM_W", "WARNING"), self.assertLogs("WM_Central", "WARNING"):
            oficina.ciclo()
        self.assertEqual((self.estado()["estado"], self.estado()["motivo_fuera_servicio"]),
                         ("FUERA_SERVICIO", "CLIMA"))
        self.assertEqual(self.estado()["alerta_detalle"]["motivo"], "HELADA")
        self.openweather.clima["Oslo,NO"] = (6.0, "Clear")
        with self.assertLogs("WM_W", "INFO"):
            oficina.ciclo()
        self.assertEqual(self.estado()["estado"], "DISPONIBLE")
        self.assertEqual(len(self.central.bd.listar_auditoria(accion="ALERTA_CLIMA")), 1)

    def test_con_un_token_erroneo_central_no_cambia(self):
        oficina = OficinaClima(self.localizaciones, ClienteApiCentral(self.url, "otro"),
                               self.openweather)
        self.openweather.clima["Oslo,NO"] = (-4.0, "Clear")
        with self.assertLogs("WM_W", "WARNING") as avisos, self.assertLogs("WM_Central", "WARNING"):
            oficina.ciclo()
        self.assertIn("401", avisos.output[0])
        self.assertEqual(self.estado()["estado"], "DISPONIBLE")


if __name__ == "__main__":
    unittest.main()
