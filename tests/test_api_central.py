"""API_Central v1: consultas REST de estaciones, operarios y riegos (Issue #12)."""

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from WM_Central import CentralTCP, SesionMonitor
from panel_web import RegistroEventos, crear_panel

try:
    from tests.test_autenticacion import CREDENCIAL, dar_de_alta
    HAY_CRYPTOGRAPHY = True
except ImportError:
    HAY_CRYPTOGRAPHY = False


class PruebasApiCentral(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.central = CentralTCP(timeout=1, ruta_bd=f"{temporal.name}/wm.db")
        self.bd = self.central.bd
        self.bd.guardar_operario("FO1", "Ana")
        self.bd.guardar_operario("FO2", "Luis")
        self.bd.registrar_estacion("WS-01", "Parque")
        self.bd.registrar_estacion("WS-02", "Jardín")
        self.central.registro.registrar("WS-01", "Parque", sesion=object())
        self.publicados = []
        self.central.gestor.publicar = (
            lambda topic, mensaje, clave: self.publicados.append(mensaje) or True)
        self.servidor = crear_panel(self.central, RegistroEventos(), host="127.0.0.1",
                                    puerto=0, origen_cors="http://front.local")
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()
        self.addCleanup(self.servidor.server_close)
        self.addCleanup(self.servidor.shutdown)
        self.base = f"http://127.0.0.1:{self.servidor.server_address[1]}"

    def pedir(self, ruta, metodo="GET"):
        peticion = urllib.request.Request(self.base + ruta, method=metodo)
        try:
            with urllib.request.urlopen(peticion, timeout=2) as respuesta:
                return respuesta.status, json.loads(respuesta.read()), respuesta.headers
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.loads(error.read()), error.headers

    def get(self, ruta):
        codigo, datos, _ = self.pedir(ruta)
        self.assertEqual(codigo, 200, datos)
        return datos

    def regar(self, ws_id="WS-01", fo_id="FO1"):
        """Riego en curso con telemetría, como si el Engine contestara."""
        riego_id = self.central.gestor.iniciar(ws_id, 30, "FO", fo_id, "P1")
        self.central.gestor.procesar_evento({"tipo": "RIEGO_INICIADO", "ws_id": ws_id,
                                             "riego_id": riego_id})
        self.central.gestor.procesar_evento({"tipo": "TELEMETRIA", "ws_id": ws_id,
                                             "riego_id": riego_id, "caudal_lpm": 12.5,
                                             "volumen_l": 0.4, "segundos": 2})
        return riego_id

    def test_resumen(self):
        datos = self.get("/api/v1/estado")
        self.assertEqual(datos["total_estaciones"], 2)
        self.assertEqual(datos["estaciones"]["DISPONIBLE"], 1)
        self.assertEqual(datos["estaciones"]["DESCONECTADA"], 1)
        self.assertEqual(datos["kafka"]["conectado"], False)

    def test_estaciones_incluye_las_que_nunca_se_han_conectado(self):
        estaciones = {e["ws_id"]: e for e in self.get("/api/v1/estaciones")["estaciones"]}
        self.assertEqual(set(estaciones), {"WS-01", "WS-02"})
        self.assertEqual(estaciones["WS-02"]["estado"], "DESCONECTADA")
        self.assertEqual(estaciones["WS-01"]["registro"]["estado"], "ALTA")
        self.assertEqual(self.get("/api/v1/estaciones/WS-01")["estado"], "DISPONIBLE")

    def test_motivo_de_fuera_de_servicio_y_alerta(self):
        self.central.gestor.alerta_clima("WS-01", True, {"motivo": "HELADA"})
        estacion = self.get("/api/v1/estaciones/WS-01")
        self.assertEqual((estacion["estado"], estacion["motivo_fuera_servicio"]),
                         ("FUERA_SERVICIO", "CLIMA"))
        self.assertEqual(estacion["alerta_clima"], {"activa": True, "detalle": {"motivo": "HELADA"}})
        self.assertEqual(self.get("/api/v1/estado")["alertas_activas"], 1)

    def test_riegos_en_curso_operarios_e_historial(self):
        riego_id = self.regar()
        activos = self.get("/api/v1/riegos?activos=1")["riegos"]
        self.assertEqual(len(activos), 1)
        self.assertEqual((activos[0]["riego_id"], activos[0]["en_curso"], activos[0]["caudal_lpm"]),
                         (riego_id, True, 12.5))
        operarios = {o["fo_id"]: o for o in self.get("/api/v1/operarios")["operarios"]}
        self.assertEqual(operarios["FO1"]["riegos_en_curso"], [{"riego_id": riego_id,
                                                                "ws_id": "WS-01"}])
        self.assertIsNotNone(operarios["FO1"]["ultima_actividad"])
        self.assertEqual((operarios["FO2"]["ultima_actividad"], operarios["FO2"]["riegos_en_curso"]),
                         (None, []))

        self.central.gestor.procesar_evento({"tipo": "RIEGO_FINALIZADO", "ws_id": "WS-01",
                                             "riego_id": riego_id, "motivo": "TIEMPO",
                                             "volumen_l": 6.0, "duracion_s": 30})
        self.assertEqual(self.get("/api/v1/riegos?activos=1")["riegos"], [])
        riego = self.get(f"/api/v1/riegos/{riego_id}")
        self.assertEqual((riego["en_curso"], riego["motivo_fin"], riego["volumen_l"]),
                         (False, "TIEMPO", 6.0))
        self.assertEqual([r["riego_id"] for r in self.get("/api/v1/riegos")["riegos"]], [riego_id])
        self.assertEqual(self.get("/api/v1/estaciones/WS-01")["volumen_total_l"], 6.0)

    def test_errores_en_json(self):
        casos = [
            ("/api/v1/estaciones/WS-99", "GET", 404),
            ("/api/v1/riegos/999", "GET", 404),
            ("/api/v1/riegos/abc", "GET", 400),
            ("/api/v1/riegos?activos=2", "GET", 400),
            ("/api/v1/riegos?limite=0", "GET", 400),
            ("/api/v1/no-existe", "GET", 404),
            ("/api/v1/estaciones", "DELETE", 405),
            ("/api/v1/estaciones/WS-01", "PUT", 405),
        ]
        for ruta, metodo, esperado in casos:
            with self.subTest(ruta=ruta, metodo=metodo):
                codigo, datos, cabeceras = self.pedir(ruta, metodo)
                self.assertEqual(codigo, esperado)
                self.assertIn("error", datos)
                self.assertIn("application/json", cabeceras["Content-Type"])

    def test_cabeceras_cors_y_sin_cache(self):
        _, _, cabeceras = self.pedir("/api/v1/estado")
        self.assertEqual(cabeceras["Access-Control-Allow-Origin"], "http://front.local")
        self.assertEqual(cabeceras["Cache-Control"], "no-store")
        peticion = urllib.request.Request(self.base + "/api/v1/estado", method="OPTIONS")
        with urllib.request.urlopen(peticion, timeout=2) as respuesta:
            self.assertEqual(respuesta.status, 204)
            self.assertIn("GET", respuesta.headers["Access-Control-Allow-Methods"])

    def test_el_panel_de_release_1_sigue_igual(self):
        estado = self.get("/api/estado")
        self.assertEqual({e["ws_id"] for e in estado["estaciones"]}, {"WS-01"})

    @unittest.skipUnless(HAY_CRYPTOGRAPHY, "Hace falta cryptography (requirements.txt)")
    def test_nunca_devuelve_credenciales_ni_claves(self):
        dar_de_alta(self.bd, "WS-03")
        sesion = SesionMonitor(self.central.registro, exigir_autenticacion=True)
        clave = sesion.procesar(f"AUTENTICAR#WS-03#{CREDENCIAL}").split("#")[2]
        hash_guardado = self.bd.obtener_estacion("WS-03", secretos=True)["credencial_hash"]
        estacion = self.get("/api/v1/estaciones/WS-03")
        self.assertEqual(estacion["clave"]["vigente"], True)
        self.assertIsNotNone(estacion["clave"]["emitida"])
        for ruta in ("/api/v1/estaciones", "/api/v1/estaciones/WS-03", "/api/v1/estado"):
            with self.subTest(ruta=ruta):
                _, datos, _ = self.pedir(ruta)
                texto = json.dumps(datos)
                for secreto in (clave, CREDENCIAL, hash_guardado):
                    self.assertNotIn(secreto, texto)


if __name__ == "__main__":
    unittest.main()
