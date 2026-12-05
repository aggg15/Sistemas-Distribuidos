"""API_Central v1: consultas REST (Issue #12), rutas de WM_W (#17) y
operaciones de control con token (#16)."""

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from api_central import ApiCentral
from WM_Central import CentralTCP, SesionMonitor
from panel_web import RegistroEventos, crear_panel

TOKEN = "token-de-wm-w-para-pruebas"
TOKEN_API = "token-de-operacion-para-pruebas"

try:
    from tests.test_autenticacion import CREDENCIAL, dar_de_alta
    HAY_CRYPTOGRAPHY = True
except ImportError:
    HAY_CRYPTOGRAPHY = False


class BaseApiCentral(unittest.TestCase):
    """CENTRAL con BD temporal y el servidor HTTP del panel en un puerto libre."""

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
                                    puerto=0, origen_cors="http://front.local",
                                    token_wm_w=TOKEN, token_api=TOKEN_API)
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()
        self.addCleanup(self.servidor.server_close)
        self.addCleanup(self.servidor.shutdown)
        self.base = f"http://127.0.0.1:{self.servidor.server_address[1]}"

    def pedir(self, ruta, metodo="GET", cuerpo=None, token=None):
        cabeceras = {}
        if cuerpo is not None:
            cuerpo = cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo).encode()
            cabeceras["Content-Type"] = "application/json"
        if token is not None:
            cabeceras["Authorization"] = f"Bearer {token}"
        peticion = urllib.request.Request(self.base + ruta, data=cuerpo, method=metodo,
                                          headers=cabeceras)
        try:
            with urllib.request.urlopen(peticion, timeout=2) as respuesta:
                texto = respuesta.read()
                return respuesta.status, json.loads(texto) if texto else None, respuesta.headers
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.loads(error.read()), error.headers

    def wm_w(self, metodo, ruta, cuerpo=None, token=None):
        return self.pedir(ruta, metodo, cuerpo, TOKEN if token is None else token)[:2]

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

    def ordenes(self, tipo):
        return [m for m in self.publicados if m.get("tipo") == tipo]


class PruebasApiCentral(BaseApiCentral):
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

    # --- WM_W: alertas y clima (Issue #17) -----------------------------------

    def test_alerta_sin_token_o_con_token_erroneo(self):
        alerta = {"motivo": "HELADA"}
        for token in ("", "otro-token"):
            with self.subTest(token=token), self.assertLogs("WM_Central", "WARNING"):
                codigo, datos = self.wm_w("PUT", "/api/v1/alertas/WS-01", alerta, token=token)
                self.assertEqual(codigo, 401)
                self.assertNotIn(TOKEN, json.dumps(datos))
        sin_cabecera = self.pedir("/api/v1/alertas/WS-01", "PUT", alerta)[0]
        self.assertEqual(sin_cabecera, 401)
        self.assertEqual(self.get("/api/v1/estaciones/WS-01")["estado"], "DISPONIBLE")
        rechazos = self.bd.listar_auditoria(accion="AUTH_KO")
        self.assertEqual({(r["origen_tipo"], r["ip"]) for r in rechazos}, {("WM_W", "127.0.0.1")})

    def test_alerta_y_cancelacion_idempotentes(self):
        alerta = {"motivo": "HELADA", "ciudad": "Alicante", "temperatura_c": -1.5,
                  "condicion": "Clear"}
        for _ in range(3):  # WM_W la repite en cada lectura
            codigo, estacion = self.wm_w("PUT", "/api/v1/alertas/WS-01", alerta)
            self.assertEqual(codigo, 200)
        self.assertEqual((estacion["estado"], estacion["motivo_fuera_servicio"]),
                         ("FUERA_SERVICIO", "CLIMA"))
        self.assertEqual(estacion["alerta_clima"]["detalle"], alerta)
        self.assertEqual(len(self.ordenes("PARADA_CLIMA")), 1)
        auditoria = self.bd.listar_auditoria(accion="ALERTA_CLIMA")
        self.assertEqual([(a["origen_tipo"], a["ip"]) for a in auditoria], [("WM_W", "127.0.0.1")])
        self.assertEqual([a["ws_id"] for a in self.get("/api/v1/alertas")["alertas"]], ["WS-01"])

        for _ in range(2):
            self.assertEqual(self.wm_w("DELETE", "/api/v1/alertas/WS-01"), (204, None))
        self.assertEqual(self.get("/api/v1/estaciones/WS-01")["estado"], "DISPONIBLE")
        self.assertEqual(len(self.ordenes("REANUDAR_CLIMA")), 1)
        self.assertEqual(len(self.bd.listar_auditoria(accion="ALERTA_CANCELADA")), 1)
        self.assertEqual(self.get("/api/v1/alertas")["alertas"], [])

    def test_cancelar_sin_alerta_no_tiene_efectos(self):
        self.assertEqual(self.wm_w("DELETE", "/api/v1/alertas/WS-01"), (204, None))
        self.assertEqual(self.ordenes("REANUDAR_CLIMA"), [])
        self.assertEqual(self.bd.listar_auditoria(accion="ALERTA_CANCELADA"), [])

    def test_alerta_de_una_estacion_no_conectada_se_guarda(self):
        codigo, estacion = self.wm_w("PUT", "/api/v1/alertas/WS-02", {"motivo": "LLUVIA"})
        self.assertEqual((codigo, estacion["estado"]), (200, "DESCONECTADA"))
        self.assertTrue(estacion["alerta_clima"]["activa"])
        self.assertEqual(self.ordenes("PARADA_CLIMA"), [], "no hay Engine al que avisar")
        self.central.registro.registrar("WS-02", "Jardín", sesion=object())
        self.assertEqual(self.get("/api/v1/estaciones/WS-02")["motivo_fuera_servicio"], "CLIMA")

    def test_peticiones_de_wm_w_no_validas(self):
        casos = [
            ("PUT", "/api/v1/alertas/WS-01", {}, 400),                          # falta motivo
            ("PUT", "/api/v1/alertas/WS-01", {"motivo": ""}, 400),
            ("PUT", "/api/v1/alertas/WS-01", {"motivo": "X" * 101}, 400),
            ("PUT", "/api/v1/alertas/WS-01", {"motivo": "HELADA", "temperatura_c": "frío"}, 400),
            ("PUT", "/api/v1/alertas/WS-01", [1, 2], 400),
            ("PUT", "/api/v1/alertas/WS-01", b"{no es json", 400),
            ("PUT", "/api/v1/alertas/WS-99", {"motivo": "HELADA"}, 404),
            ("DELETE", "/api/v1/alertas/WS-99", None, 404),
            ("PUT", "/api/v1/clima/WS-99", {"ciudad": "Alicante"}, 404),
            ("POST", "/api/v1/alertas/WS-01", {"motivo": "HELADA"}, 405),
        ]
        for metodo, ruta, cuerpo, esperado in casos:
            with self.subTest(metodo=metodo, ruta=ruta, cuerpo=cuerpo):
                self.assertEqual(self.wm_w(metodo, ruta, cuerpo)[0], esperado)
        self.assertEqual(self.ordenes("PARADA_CLIMA"), [])

    def test_sin_datos_de_openweather_se_avisa_en_central(self):
        # Mensaje de la guía de corrección, visible en CENTRAL y en el Front.
        self.wm_w("PUT", "/api/v1/clima/WS-01", {"ciudad": "Oslo,NO", "temperatura_c": -3.0,
                                                  "condicion": "Snow"})
        fallo = {"ciudad": "Oslo,NO", "error": "OpenWeather respondió 503"}
        with self.assertLogs("WM_Central", "WARNING") as avisos:
            for _ in range(2):  # WM_W lo repite en cada ciclo
                self.assertEqual(self.wm_w("PUT", "/api/v1/clima/WS-01", fallo)[0], 200)
        self.assertEqual(len(avisos.records), 1, "se avisa al empezar, no en cada ciclo")
        self.assertIn("Imposible acceder al clima de WS-01. Conexión con OpenWeather no disponible",
                      avisos.output[0])
        lectura = self.get("/api/v1/clima")["clima"][0]
        self.assertEqual((lectura["temperatura_c"], lectura["error"]),
                         (-3.0, "OpenWeather respondió 503"), "se conserva la última lectura buena")
        with self.assertLogs("WM_Central", "INFO") as avisos:
            self.wm_w("PUT", "/api/v1/clima/WS-01", {"ciudad": "Oslo,NO", "temperatura_c": -2.0,
                                                      "condicion": "Snow"})
        self.assertIn("disponible de nuevo", avisos.output[0])
        self.assertNotIn("error", self.get("/api/v1/clima")["clima"][0])
        self.assertEqual(self.wm_w("PUT", "/api/v1/clima/WS-01",
                                   {"ciudad": "Oslo,NO", "error": "x" * 101})[0], 400)

    def test_lecturas_de_clima(self):
        lectura = {"ciudad": "Alicante", "temperatura_c": 18.4, "condicion": "Clouds"}
        codigo, guardada = self.wm_w("PUT", "/api/v1/clima/WS-01", lectura)
        self.assertEqual(codigo, 200)
        self.assertIn("recibida", guardada)
        clima = self.get("/api/v1/clima")["clima"]
        self.assertEqual(len(clima), 1)
        self.assertEqual({k: clima[0][k] for k in lectura}, lectura)
        self.assertEqual(self.get("/api/v1/estaciones/WS-01")["estado"], "DISPONIBLE",
                         "una lectura sin alerta no cambia el estado")

    def test_sin_token_configurado_las_rutas_de_wm_w_estan_desactivadas(self):
        api = ApiCentral(self.central)
        codigo, datos = api.resolver("PUT", "/api/v1/alertas/WS-01", {"motivo": "HELADA"},
                                     f"Bearer {TOKEN}")
        self.assertEqual(codigo, 503)
        self.assertIn("WM_W_TOKEN", datos["error"])
        self.assertEqual(api.resolver("GET", "/api/v1/alertas")[0], 200, "las consultas siguen")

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


class PruebasOperacionesApi(BaseApiCentral):
    """Operaciones de control de API_Central (Issue #16)."""

    def operar(self, metodo, ruta, cuerpo=None, token=TOKEN_API):
        return self.pedir(ruta, metodo, cuerpo, token)[:2]

    def auditoria(self, accion):
        return self.central.auditoria.consultar(accion=accion)

    def test_sin_token_o_con_token_erroneo_responde_401_y_no_hace_nada(self):
        operaciones = [
            ("PUT", "/api/v1/estaciones/WS-01/estado", {"accion": "BLOQUEAR"}),
            ("PUT", "/api/v1/estaciones/estado", {"accion": "BLOQUEAR"}),
            ("POST", "/api/v1/riegos", {"ws_id": "WS-01", "duracion_s": 30}),
            ("DELETE", "/api/v1/estaciones/WS-01/clave", None),
        ]
        # El token de WM_W no sirve para operar: cada cliente tiene el suyo.
        with self.assertLogs("WM_Central", "WARNING") as avisos:
            for token in (None, "", "otro-token", TOKEN):
                for metodo, ruta, cuerpo in operaciones:
                    with self.subTest(token=token, metodo=metodo, ruta=ruta):
                        self.assertEqual(self.operar(metodo, ruta, cuerpo, token)[0], 401)
        self.assertNotIn(TOKEN_API, "\n".join(avisos.output))
        self.assertEqual(self.publicados, [])
        self.assertEqual(self.get("/api/v1/estaciones/WS-01")["estado"], "DISPONIBLE")
        rechazos = self.auditoria("AUTH_KO")
        self.assertEqual(len(rechazos), 16)
        self.assertEqual({(r["origen_tipo"], r["ip"]) for r in rechazos}, {("API", "127.0.0.1")})
        self.assertNotIn(TOKEN_API, json.dumps(rechazos))
        self.assertEqual(self.auditoria("API_OPERACION"), [])

    def test_bloquear_y_activar_una_estacion(self):
        codigo, estacion = self.operar("PUT", "/api/v1/estaciones/WS-01/estado",
                                       {"accion": "BLOQUEAR"})
        self.assertEqual((codigo, estacion["estado"], estacion["motivo_fuera_servicio"]),
                         (200, "FUERA_SERVICIO", "BLOQUEO"))
        self.assertEqual(self.ordenes("BLOQUEAR"), [{"tipo": "BLOQUEAR", "ws_id": "WS-01"}])
        operacion = self.auditoria("API_OPERACION")[0]
        self.assertEqual((operacion["origen_tipo"], operacion["origen_id"], operacion["ip"],
                          operacion["resultado"]), ("API", "WS-01", "127.0.0.1", "OK"))
        self.assertEqual(operacion["detalle"]["operacion"], "BLOQUEAR")
        self.assertEqual(len(self.auditoria("WS_BLOQUEADA")), 1, "mismo efecto que el panel")

        codigo, estacion = self.operar("PUT", "/api/v1/estaciones/WS-01/estado",
                                       {"accion": "ACTIVAR"})
        self.assertEqual((codigo, estacion["estado"]), (200, "DISPONIBLE"))
        self.assertEqual(len(self.ordenes("ACTIVAR")), 1)

    def test_bloquear_todas(self):
        self.central.registro.registrar("WS-02", "Jardín", sesion=object())
        codigo, datos = self.operar("PUT", "/api/v1/estaciones/estado", {"accion": "BLOQUEAR"})
        self.assertEqual((codigo, datos), (200, {"accion": "BLOQUEAR",
                                                 "estaciones": ["WS-01", "WS-02"]}))
        self.assertEqual({e["estado"] for e in self.get("/api/v1/estaciones")["estaciones"]},
                         {"FUERA_SERVICIO"})
        self.assertEqual(len(self.ordenes("BLOQUEAR")), 2)

    def test_iniciar_riego(self):
        codigo, riego = self.operar("POST", "/api/v1/riegos", {"ws_id": "WS-01", "duracion_s": 30})
        self.assertEqual(codigo, 202)
        self.assertEqual((riego["ws_id"], riego["duracion_s"], riego["estado"]),
                         ("WS-01", 30, "SOLICITADO"))
        orden = self.ordenes("INICIAR_RIEGO")
        self.assertEqual(len(orden), 1)
        self.assertEqual((orden[0]["riego_id"], orden[0]["duracion_s"]), (riego["riego_id"], 30))
        self.assertEqual(len(self.auditoria("RIEGO_SOLICITADO")), 1)
        # El Engine aún no ha confirmado, pero la estación ya está reservada.
        codigo, datos = self.operar("POST", "/api/v1/riegos", {"ws_id": "WS-01", "duracion_s": 30})
        self.assertEqual(codigo, 409, datos)
        self.assertEqual(len(self.ordenes("INICIAR_RIEGO")), 1)

    def test_no_se_riega_una_estacion_fuera_de_servicio(self):
        self.central.gestor.alerta_clima("WS-01", True, {"motivo": "HELADA"})
        codigo, datos = self.operar("POST", "/api/v1/riegos", {"ws_id": "WS-01", "duracion_s": 30})
        self.assertEqual(codigo, 409)
        self.assertIn("FUERA_SERVICIO", datos["error"])
        self.assertEqual(self.ordenes("INICIAR_RIEGO"), [])
        self.assertEqual(self.auditoria("API_OPERACION")[0]["resultado"], "KO")

    def test_peticiones_de_control_no_validas(self):
        casos = [
            ("PUT", "/api/v1/estaciones/WS-01/estado", {}, 400),
            ("PUT", "/api/v1/estaciones/WS-01/estado", {"accion": "INICIAR"}, 400),
            ("PUT", "/api/v1/estaciones/WS-01/estado", {"accion": "REVOCAR"}, 400),
            ("PUT", "/api/v1/estaciones/WS-01/estado", [1], 400),
            ("PUT", "/api/v1/estaciones/WS-01/estado", b"{no es json", 400),
            ("PUT", "/api/v1/estaciones/estado", {"accion": "borrar"}, 400),
            ("PUT", "/api/v1/estaciones/WS-99/estado", {"accion": "BLOQUEAR"}, 404),
            ("PUT", "/api/v1/estaciones/WS-02/estado", {"accion": "BLOQUEAR"}, 409),
            ("POST", "/api/v1/riegos", {"duracion_s": 30}, 400),
            ("POST", "/api/v1/riegos", {"ws_id": 1, "duracion_s": 30}, 400),
            ("POST", "/api/v1/riegos", {"ws_id": "WS-01"}, 400),
            ("POST", "/api/v1/riegos", {"ws_id": "WS-01", "duracion_s": 0}, 400),
            ("POST", "/api/v1/riegos", {"ws_id": "WS-01", "duracion_s": 3601}, 400),
            ("POST", "/api/v1/riegos", {"ws_id": "WS-01", "duracion_s": True}, 400),
            ("POST", "/api/v1/riegos", {"ws_id": "WS-01", "duracion_s": "30"}, 400),
            ("POST", "/api/v1/riegos", {"ws_id": "WS-99", "duracion_s": 30}, 404),
            ("POST", "/api/v1/riegos", {"ws_id": "WS-02", "duracion_s": 30}, 409),
            ("DELETE", "/api/v1/estaciones/WS-99/clave", None, 404),
            ("DELETE", "/api/v1/estaciones/WS-01/clave", None, 409),   # no tiene clave
            ("POST", "/api/v1/estaciones/WS-01/estado", {"accion": "BLOQUEAR"}, 405),
            ("DELETE", "/api/v1/riegos", None, 405),
        ]
        for metodo, ruta, cuerpo, esperado in casos:
            with self.subTest(metodo=metodo, ruta=ruta, cuerpo=cuerpo):
                codigo, datos = self.operar(metodo, ruta, cuerpo)
                self.assertEqual(codigo, esperado, datos)
                self.assertIn("error", datos)
        self.assertEqual(self.publicados, [])
        self.assertEqual(self.get("/api/v1/estaciones/WS-01")["estado"], "DISPONIBLE")

    def test_revocar_sin_clave_no_corta_el_riego(self):
        riego_id = self.regar()
        self.assertEqual(self.operar("DELETE", "/api/v1/estaciones/WS-01/clave")[0], 409)
        self.assertEqual(self.ordenes("PARAR"), [])
        self.assertEqual(self.get(f"/api/v1/riegos/{riego_id}")["en_curso"], True)

    def test_sin_token_configurado_las_operaciones_estan_desactivadas(self):
        api = ApiCentral(self.central, token_wm_w=TOKEN)
        codigo, datos = api.resolver("PUT", "/api/v1/estaciones/WS-01/estado",
                                     {"accion": "BLOQUEAR"}, f"Bearer {TOKEN_API}")
        self.assertEqual(codigo, 503)
        self.assertIn("WM_API_TOKEN", datos["error"])
        self.assertEqual(api.resolver("GET", "/api/v1/estaciones")[0], 200, "las consultas siguen")

    def test_el_panel_de_release_1_sigue_sin_token(self):
        peticion = urllib.request.Request(
            self.base + "/api/orden", method="POST", headers={"Content-Type": "application/json"},
            data=json.dumps({"accion": "BLOQUEAR", "ws_id": "WS-01"}).encode())
        with urllib.request.urlopen(peticion, timeout=2) as respuesta:
            self.assertEqual(respuesta.status, 200)
        self.assertEqual(self.get("/api/v1/estaciones/WS-01")["estado"], "FUERA_SERVICIO")

    @unittest.skipUnless(HAY_CRYPTOGRAPHY, "Hace falta cryptography (requirements.txt)")
    def test_revocar_clave_deja_la_estacion_fuera_de_servicio(self):
        dar_de_alta(self.bd, "WS-03")
        sesion = SesionMonitor(self.central.registro, exigir_autenticacion=True)
        sesion.procesar(f"AUTENTICAR#WS-03#{CREDENCIAL}")
        self.assertEqual(self.get("/api/v1/estaciones/WS-03")["clave"]["vigente"], True)
        with self.assertLogs("WM_Central", "WARNING"):
            codigo, estacion = self.operar("DELETE", "/api/v1/estaciones/WS-03/clave")
        self.assertEqual(codigo, 200)
        self.assertEqual((estacion["estado"], estacion["motivo_fuera_servicio"]),
                         ("FUERA_SERVICIO", "CLAVE_REVOCADA"))
        self.assertEqual((estacion["clave"]["vigente"], estacion["clave"]["revocada"]),
                         (False, True))
        self.assertIsNone(self.central.registro.clave_de("WS-03"))
        self.assertEqual(len(self.auditoria("CLAVE_REVOCADA")), 1)
        self.assertEqual(self.auditoria("API_OPERACION")[0]["detalle"]["operacion"], "REVOCAR")
        # Revocar otra vez: ya no hay clave.
        self.assertEqual(self.operar("DELETE", "/api/v1/estaciones/WS-03/clave")[0], 409)
        self.assertEqual(len(self.auditoria("CLAVE_REVOCADA")), 1)


if __name__ == "__main__":
    unittest.main()
