"""Pruebas de integración de punta a punta de la Release 2 (Issue #26).

Escenarios INT-01…INT-12 y REG-02…REG-07 de docs/release2/TEST_PLAN.md con
los componentes reales: CENTRAL (TLS + API_Central), Kafka, WM_Registry y el
Front en contenedores, y en este PC estaciones (Monitor + Engine), operarios y
WM_W conectados a ellos por la red. OpenWeather se simula con un servidor
HTTP local (el clima real no se puede controlar).

No se ejecutan con «python -m unittest» normal (ni en GitHub Actions): hacen
falta los contenedores. Se lanzan con

    python scripts/pruebas_e2e.py

que levanta una pila aparte (docker compose -p wm-e2e) con tokens de prueba y
la BD vacía, ejecuta este módulo con WM_E2E=1 y la borra al terminar.

Cada escenario usa sus propias estaciones (WS-E1…WS-E6) para no interferir.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

E2E = os.getenv("WM_E2E") == "1"
RAIZ = Path(__file__).resolve().parent.parent
CA = RAIZ / "certs" / "ca.pem"
API = os.getenv("WM_E2E_API", "http://localhost:8080")
FRONT = os.getenv("WM_E2E_FRONT", "http://localhost:8000")
REGISTRY = os.getenv("WM_E2E_REGISTRY", "https://localhost:8443")
KAFKA = os.getenv("WM_E2E_KAFKA", "localhost:9092")
CENTRAL = ("localhost", 9999)
PROYECTO = os.getenv("WM_E2E_PROYECTO", "wm-e2e")
TOKEN_API = os.getenv("WM_API_TOKEN", "")
TOKEN_W = os.getenv("WM_W_TOKEN", "")

if E2E:
    from kafka import KafkaConsumer

    from common.seguridad import contexto_tls_cliente
    from localizaciones import Localizaciones
    from openweather import ClienteOpenWeather
    from WM_FO import Operario
    from WM_W import ClienteApiCentral, OficinaClima
    from WM_WS_E import Engine
    from WM_WS_M import ClienteRegistry, Credenciales, SaludEngine, ejecutar, vigilar_engine


# --- Utilidades ---------------------------------------------------------------

def api(metodo, ruta, cuerpo=None, token=None, base=API):
    """(código HTTP, JSON) de una petición a API_Central (o al Front con base=FRONT)."""
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    cabeceras = {"Accept": "application/json"}
    if datos is not None:
        cabeceras["Content-Type"] = "application/json"
    if token:
        cabeceras["Authorization"] = f"Bearer {token}"
    peticion = urllib.request.Request(base + ruta, data=datos, headers=cabeceras, method=metodo)
    try:
        with urllib.request.urlopen(peticion, timeout=10) as respuesta:
            texto = respuesta.read()
            return respuesta.status, json.loads(texto) if texto else None
    except urllib.error.HTTPError as error:
        with error:
            texto = error.read()
            return error.code, json.loads(texto) if texto else None


def estacion(ws_id):
    return api("GET", f"/api/v1/estaciones/{ws_id}")[1]


def riegos_de(ws_id):
    """Riegos de la estación, del más reciente al más antiguo."""
    return [r for r in api("GET", "/api/v1/riegos?limite=500")[1]["riegos"] if r["ws_id"] == ws_id]


def esperar(condicion, plazo, que):
    """Repite condicion() hasta que devuelva algo verdadero; si no, falla diciendo qué."""
    limite = time.monotonic() + plazo
    ultimo = None
    while time.monotonic() < limite:
        try:
            ultimo = condicion()
        except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
            ultimo = error
        else:
            if ultimo:
                return ultimo
        time.sleep(0.3)
    raise AssertionError(f"Tras {plazo} s no se cumple: {que} (último valor: {ultimo!r})")


def compose(*argumentos):
    return subprocess.run(["docker", "compose", "-p", PROYECTO, *argumentos], cwd=RAIZ,
                          capture_output=True, text=True, timeout=300)


# --- Actores ------------------------------------------------------------------

class Estacion:
    """Una WS real: Monitor (sesión TLS + vigilancia del Engine) y Engine, en hilos."""

    def __init__(self, ws_id, ubicacion, puerto_engine, carpeta):
        self.ws_id = ws_id
        self.ubicacion = ubicacion
        self.puerto = puerto_engine
        self.carpeta = Path(carpeta) / ws_id
        self.tls = contexto_tls_cliente(CA)
        self.credenciales = Credenciales(ws_id, self.carpeta / "monitor")
        self.registry = ClienteRegistry(REGISTRY, self.tls)
        self.engine = None
        self._monitor = None

    def alta(self):
        self.credenciales.guardar(self.registry.alta(self.ws_id, self.ubicacion))

    def baja(self):
        self.registry.baja(self.ws_id, self.credenciales.credencial())

    def arrancar_monitor(self):
        parada, confirmado, salud = threading.Event(), threading.Event(), SaludEngine()
        servidor = socket.create_server(("127.0.0.1", self.puerto))
        hilos = [
            threading.Thread(target=vigilar_engine, daemon=True,
                             args=(servidor, self.ws_id, salud, parada, confirmado, 1.0, 3.0,
                                   self.credenciales)),
            threading.Thread(target=ejecutar, daemon=True,
                             args=(*CENTRAL, self.ws_id, self.ubicacion, parada, 1.0, 3.0, 1.0,
                                   confirmado, salud, self.tls, self.credenciales)),
        ]
        for hilo in hilos:
            hilo.start()
        self._monitor = (parada, servidor, hilos)

    def parar_monitor(self):
        parada, servidor, hilos = self._monitor
        parada.set()
        for hilo in hilos:
            hilo.join(10)
        servidor.close()
        self._monitor = None

    def arrancar_engine(self):
        self.engine = Engine(KAFKA, "127.0.0.1", self.puerto, timeout=3.0, reintento=1.0,
                             carpeta_datos=str(self.carpeta / "engine"))
        self.engine.arrancar()

    def caer_engine(self):
        """Caída brusca: los hilos paran sin cerrar el riego ni avisar a CENTRAL."""
        self.engine.parada.set()
        self.engine = None

    def arrancar(self):
        self.arrancar_monitor()
        self.arrancar_engine()

    def parar(self):
        if self.engine is not None:
            self.engine.detener()
            self.engine = None
        if self._monitor is not None:
            self.parar_monitor()

    def lista(self, plazo=40):
        """Espera a que esté DISPONIBLE, con clave en CENTRAL y en su Engine, y viendo a CENTRAL."""
        return esperar(lambda: (estacion(self.ws_id)["estado"] == "DISPONIBLE"
                                and estacion(self.ws_id)["clave"]["vigente"]
                                and self.engine is not None and self.engine.estacion.clave
                                and self.engine.estacion.latido.disponible),
                       plazo, f"{self.ws_id} DISPONIBLE y con clave")


if E2E:
    class OperarioQueApunta(Operario):
        """Operario real que además apunta las notificaciones que le llegan."""

        def __init__(self, *argumentos):
            super().__init__(*argumentos)
            self.recibidas = []

        def _recibir(self, topic, mensaje, atrasado=False):
            if isinstance(mensaje, dict) and mensaje.get("fo_id") == self.fo_id:
                self.recibidas.append((mensaje.get("tipo"), mensaje.get("peticion_id"), atrasado))
            super()._recibir(topic, mensaje, atrasado)


def operario(fo_id):
    fo = OperarioQueApunta(KAFKA, fo_id)
    threading.Thread(target=fo.escuchar, daemon=True).start()
    if not fo.listo.wait(40):
        raise AssertionError(f"{fo_id} no conecta con Kafka")
    esperar(lambda: fo.latido.disponible, 20, f"{fo_id} recibe ESTADO_RED")
    return fo


class OpenWeatherFalso(BaseHTTPRequestHandler):
    """OpenWeather simulado: clima por ciudad, en Kelvin como el de verdad (p. 8)."""

    clima = {}  # ciudad -> (kelvin, condición) o 429

    def do_GET(self):
        ciudad = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("q", [""])[0]
        valor = self.clima.get(ciudad)
        if valor is None:
            codigo, datos = 404, {"cod": "404", "message": "city not found"}
        elif valor == 429:
            codigo, datos = 429, {"cod": 429, "message": "Too many requests"}
        else:
            codigo, datos = 200, {"name": ciudad, "main": {"temp": valor[0]},
                                  "weather": [{"id": 800, "main": valor[1],
                                               "description": valor[1].lower()}]}
        cuerpo = json.dumps(datos).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def log_message(self, *_):
        pass


TEMPLADO = (291.15, "Clear")   # 18 °C
FRIO = (268.15, "Snow")        # −5 °C


# --- Escenarios ----------------------------------------------------------------

@unittest.skipUnless(E2E, "Pruebas de punta a punta: python scripts/pruebas_e2e.py")
class PruebasIntegracion(unittest.TestCase):
    estaciones = {}

    @classmethod
    def setUpClass(cls):
        cls.carpeta = Path(tempfile.mkdtemp(prefix="wm-e2e-"))
        for fo_id, nombre in (("FO1", "Ana"), ("FO2", "Luis")):
            resultado = compose("exec", "-T", "central", "python", "scripts/gestionar_bd.py",
                                "operario", fo_id, nombre)
            if resultado.returncode != 0:
                raise RuntimeError(f"No se pudo dar de alta {fo_id}: {resultado.stderr}")
        datos = [("WS-E1", "Parque Uno"), ("WS-E2", "Parque Dos"), ("WS-E3", "Parque Tres"),
                 ("WS-E4", "Parque Cuatro"), ("WS-E5", "Parque Cinco"), ("WS-E6", "Parque Seis")]
        for numero, (ws_id, ubicacion) in enumerate(datos):
            cls.estaciones[ws_id] = Estacion(ws_id, ubicacion, 9201 + numero, cls.carpeta)
        for est in cls.estaciones.values():
            est.alta()   # opción 1 del menú del Monitor: alta por HTTPS
            est.arrancar()
        for est in cls.estaciones.values():
            est.lista(60)
        cls.fo1 = operario("FO1")

    @classmethod
    def tearDownClass(cls):
        for est in cls.estaciones.values():
            try:
                est.parar()
            except Exception:  # noqa: BLE001 - recoger lo que se pueda
                pass
        shutil.rmtree(cls.carpeta, ignore_errors=True)

    def regar_por_api(self, ws_id, duracion_s):
        codigo, datos = api("POST", "/api/v1/riegos", {"ws_id": ws_id, "duracion_s": duracion_s},
                            token=TOKEN_API)
        self.assertEqual(codigo, 202, datos)
        esperar(lambda: estacion(ws_id)["estado"] == "REGANDO", 15, f"{ws_id} REGANDO")
        return datos["riego_id"]

    def riego(self, riego_id):
        return api("GET", f"/api/v1/riegos/{riego_id}")[1]

    # INT-01 ---------------------------------------------------------------------
    def test_int_01_alta_autenticacion_y_riego_pedido_desde_la_ws(self):
        est = self.estaciones["WS-E1"]
        datos = estacion("WS-E1")
        self.assertEqual((datos["registro"]["estado"], datos["conectada"]), ("ALTA", True))
        self.assertIsNotNone(datos["clave"]["emitida"])
        est.engine.estacion.solicitar_riego(4)   # menú del Engine, opción 1
        fin = esperar(lambda: [r for r in riegos_de("WS-E1") if r["fin"] and r["origen"] == "WS"],
                      30, "riego de WS-E1 pedido desde la WS terminado")[0]
        self.assertEqual((fin["motivo_fin"], fin["duracion_s"]), ("TIEMPO", 4))
        self.assertGreater(fin["volumen_l"], 0)

    # INT-02 ---------------------------------------------------------------------
    def test_int_02_solicitud_del_fo(self):
        self.assertTrue(self.fo1.solicitar("WS-E1", 4), "el FO recibe AUTORIZADO, telemetría y RESUMEN")
        tipos = {tipo for tipo, _, _ in self.fo1.recibidas}
        self.assertTrue({"AUTORIZADO", "TELEMETRIA", "RESUMEN"} <= tipos, tipos)

    # INT-03 ---------------------------------------------------------------------
    def test_int_03_baja_y_autenticacion_rechazada(self):
        est = self.estaciones["WS-E6"]
        est.baja()   # opción 2 del Monitor (sin borrar la credencial local, para reintentar)
        self.assertEqual(estacion("WS-E6")["registro"]["estado"], "BAJA")
        est.credenciales.reautenticar.set()   # opción 3: autenticarse de nuevo
        esperar(lambda: est.credenciales.rechazo == "WS_DADA_DE_BAJA", 20,
                "CENTRAL rechaza a la estación dada de baja")
        self.assertEqual(estacion("WS-E6")["estado"], "DESCONECTADA")

    # INT-04 ---------------------------------------------------------------------
    def test_int_04_revocacion_durante_un_riego_y_reautenticacion(self):
        est = self.estaciones["WS-E2"]
        clave_vieja = est.engine.estacion.clave
        riego_id = self.regar_por_api("WS-E2", 30)
        codigo, datos = api("DELETE", "/api/v1/estaciones/WS-E2/clave", token=TOKEN_API)
        self.assertEqual(codigo, 200, datos)
        self.assertEqual((datos["estado"], datos["motivo_fuera_servicio"]),
                         ("FUERA_SERVICIO", "CLAVE_REVOCADA"))
        esperar(lambda: self.riego(riego_id)["motivo_fin"] == "BLOQUEO", 15, "riego cortado (BLOQUEO)")
        esperar(lambda: est.credenciales.rechazo == "CLAVE_REVOCADA", 15,
                "el Monitor recibe KO#CLAVE_REVOCADA en el PING")
        esperar(lambda: est.engine.estacion.clave is None, 15, "el Engine descarta la clave")
        est.credenciales.reautenticar.set()   # opción 3 del Monitor
        est.lista()
        self.assertNotEqual(est.engine.estacion.clave, clave_vieja, "clave nueva")

    def test_int_04b_mensajes_con_una_clave_erronea_se_rechazan(self):
        est = self.estaciones["WS-E1"]
        est.engine.estacion.simular_clave_erronea(True)   # menú del Engine
        try:
            est.engine.estacion.solicitar_riego(3)
            esperar(lambda: estacion("WS-E1")["incidencia"] == "Mensajes no comprensibles", 15,
                    "CENTRAL marca la incidencia")
        finally:
            est.engine.estacion.simular_clave_erronea(False)
        rechazos = api("GET", "/api/v1/auditoria?accion=MENSAJE_RECHAZADO&ws_id=WS-E1")[1]
        self.assertTrue(rechazos["auditoria"])

    # INT-05 … INT-09 e INT-12: WM_W -----------------------------------------------
    def test_int_05_a_09_y_12_wm_w(self):
        OpenWeatherFalso.clima = {"Templado": TEMPLADO, "Frio": FRIO}
        servidor = ThreadingHTTPServer(("127.0.0.1", 0), OpenWeatherFalso)
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        self.addCleanup(servidor.server_close)
        self.addCleanup(servidor.shutdown)
        url = f"http://127.0.0.1:{servidor.server_address[1]}/data/2.5/weather"
        localizaciones = Localizaciones(self.carpeta / "localizaciones.json")
        oficina = OficinaClima(localizaciones, ClienteApiCentral(API, TOKEN_W),
                               ClienteOpenWeather("clave-de-prueba", url=url))
        parada = threading.Event()
        threading.Thread(target=oficina.ejecutar, args=(parada, 4.0), daemon=True).start()
        self.addCleanup(parada.set)

        def estado():
            return estacion("WS-E3")

        # INT-05: ciudad bajo 0 °C sin riego → FUERA_SERVICIO en ≤ 8 s; el FO lo ve y se deniega.
        localizaciones.asignar("WS-E3", "Templado")
        esperar(lambda: oficina.lecturas().get("WS-E3", {}).get("lectura"), 10, "primera lectura")
        inicio = time.monotonic()
        localizaciones.asignar("WS-E3", "Frio")
        esperar(lambda: estado()["motivo_fuera_servicio"] == "CLIMA", 8, "INT-05: alerta en ≤ 8 s")
        print(f"\n    INT-05: alerta aplicada en {time.monotonic() - inicio:.1f} s")
        esperar(lambda: any(e["ws_id"] == "WS-E3" and e["estado"] == "FUERA_SERVICIO"
                            for e in self.fo1.estaciones), 10, "INT-05: el FO ve FUERA_SERVICIO")
        self.assertFalse(self.fo1.solicitar("WS-E3", 3), "INT-05: solicitud denegada")
        self.assertEqual(self.fo1.recibidas[-1][0], "DENEGADO")

        # INT-12: OpenWeather devuelve 429 → se conserva el estado, sin cancelaciones falsas.
        OpenWeatherFalso.clima["Frio"] = 429
        esperar(lambda: "429" in (oficina.lecturas()["WS-E3"].get("error") or ""), 10,
                "INT-12: WM_W informa del error")
        time.sleep(8)
        self.assertEqual(estado()["motivo_fuera_servicio"], "CLIMA", "INT-12: sigue la alerta")
        OpenWeatherFalso.clima["Frio"] = FRIO

        # INT-07 e INT-08 (fichero): cancelar cambiando la ciudad a mano en el fichero.
        texto = json.loads(localizaciones.ruta.read_text(encoding="utf-8"))
        texto["WS-E3"] = "Templado"
        localizaciones.ruta.write_text(json.dumps(texto), encoding="utf-8")
        esperar(lambda: estado()["estado"] == "DISPONIBLE", 10,
                "INT-07/08: DISPONIBLE sin reiniciar nada tras editar el fichero")

        # INT-06 e INT-08 (menú): alerta durante un riego → termina por TIEMPO y luego FUERA_SERVICIO.
        riego_id = self.regar_por_api("WS-E3", 12)
        oficina.asignar("WS-E3", "Frio")   # opción 2 del menú de WM_W
        esperar(lambda: estado()["alerta_clima"]["activa"], 8, "INT-06: alerta con el riego en curso")
        self.assertEqual(estado()["estado"], "REGANDO", "INT-06: el riego no se corta")
        esperar(lambda: self.riego(riego_id)["fin"], 20, "INT-06: el riego termina")
        self.assertEqual(self.riego(riego_id)["motivo_fin"], "TIEMPO")
        esperar(lambda: estado()["motivo_fuera_servicio"] == "CLIMA", 5,
                "INT-06: FUERA_SERVICIO al terminar el riego")

        # INT-09: alerta + bloqueo manual; al cancelar la alerta sigue bloqueada.
        codigo, _ = api("PUT", "/api/v1/estaciones/WS-E3/estado", {"accion": "BLOQUEAR"},
                        token=TOKEN_API)
        self.assertEqual(codigo, 200)
        oficina.asignar("WS-E3", "Templado")
        esperar(lambda: not estado()["alerta_clima"]["activa"], 8, "INT-09: alerta cancelada")
        self.assertEqual(estado()["motivo_fuera_servicio"], "BLOQUEO", "INT-09: sigue bloqueada")
        api("PUT", "/api/v1/estaciones/WS-E3/estado", {"accion": "ACTIVAR"}, token=TOKEN_API)
        esperar(lambda: estado()["estado"] == "DISPONIBLE", 10, "INT-09: activada de nuevo")

    # REG-02 ---------------------------------------------------------------------
    def test_reg_02_caida_del_monitor_durante_un_riego(self):
        est = self.estaciones["WS-E4"]
        riego_id = self.regar_por_api("WS-E4", 30)
        est.parar_monitor()
        esperar(lambda: estacion("WS-E4")["estado"] == "DESCONECTADA", 15, "DESCONECTADA")
        esperar(lambda: self.riego(riego_id)["motivo_fin"] == "DESCONEXION", 15,
                "riego cortado por DESCONEXION")
        est.arrancar_monitor()   # vuelve con la credencial guardada: se autentica solo
        est.lista()

    # REG-03 ---------------------------------------------------------------------
    def test_reg_03_caida_del_engine_durante_un_riego(self):
        est = self.estaciones["WS-E4"]
        riego_id = self.regar_por_api("WS-E4", 30)
        time.sleep(3)   # algo de telemetría
        est.caer_engine()
        esperar(lambda: self.riego(riego_id)["motivo_fin"] == "FUGA", 20,
                "CENTRAL cierra el riego (el Monitor avisa de la avería)")
        est.arrancar_engine()   # al volver envía lo que llegó a regar (cifrado)
        est.lista()
        esperar(lambda: self.riego(riego_id)["volumen_l"] > 0, 15, "volumen del Engine recuperado")
        rechazos = api("GET", "/api/v1/auditoria?accion=MENSAJE_RECHAZADO&ws_id=WS-E4")[1]
        self.assertEqual(rechazos["auditoria"], [], "el resultado recuperado viaja cifrado")

    # REG-04 ---------------------------------------------------------------------
    def test_reg_04_caida_del_fo_durante_un_riego(self):
        fo2 = operario("FO2")
        hilo = threading.Thread(target=fo2.solicitar, args=("WS-E5", 10), daemon=True)
        hilo.start()
        esperar(lambda: any(t == "AUTORIZADO" for t, _, _ in fo2.recibidas), 15, "AUTORIZADO")
        peticion = next(p for t, p, _ in fo2.recibidas if t == "AUTORIZADO")
        fo2.parada.set()   # el operario se cierra
        riego = esperar(lambda: [r for r in riegos_de("WS-E5") if r["fin"]], 25,
                        "el riego sigue y termina sin el FO")[0]
        self.assertEqual(riego["motivo_fin"], "TIEMPO")
        de_vuelta = operario("FO2")
        esperar(lambda: any(t == "RESUMEN" and p == peticion for t, p, _ in de_vuelta.recibidas),
                20, "al volver recibe su RESUMEN")
        de_vuelta.parada.set()

    # REG-05 ---------------------------------------------------------------------
    def test_reg_05_caida_de_central(self):
        est = self.estaciones["WS-E5"]
        clave = est.engine.estacion.clave
        riego_id = self.regar_por_api("WS-E5", 25)
        resultado = compose("restart", "central")
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        esperar(lambda: self.riego(riego_id)["fin"], 60, "el riego queda cerrado al volver CENTRAL")
        self.assertEqual(self.riego(riego_id)["motivo_fin"], "TIEMPO")
        for otra in self.estaciones.values():
            if otra.ws_id != "WS-E6":   # dada de baja en INT-03
                otra.lista(60)
        self.assertEqual(est.engine.estacion.clave, clave, "se recupera con la misma clave")

    # REG-06 ---------------------------------------------------------------------
    def test_reg_06_bloquear_y_activar_desde_el_panel_y_la_api(self):
        codigo, _ = api("POST", "/api/orden", {"accion": "BLOQUEAR", "ws_id": "WS-E5"})
        self.assertEqual(codigo, 200)
        esperar(lambda: estacion("WS-E5")["motivo_fuera_servicio"] == "BLOQUEO", 10, "bloqueada (panel)")
        self.assertTrue(self.estaciones["WS-E5"].engine.estacion.bloqueada)
        codigo, _ = api("PUT", "/api/v1/estaciones/WS-E5/estado", {"accion": "ACTIVAR"},
                        token=TOKEN_API)
        self.assertEqual(codigo, 200)
        esperar(lambda: estacion("WS-E5")["estado"] == "DISPONIBLE", 10, "activada (API)")
        sin_token = api("PUT", "/api/v1/estaciones/WS-E5/estado", {"accion": "BLOQUEAR"})[0]
        self.assertEqual(sin_token, 401)

    # REG-07 ---------------------------------------------------------------------
    def test_reg_07_fichero_de_peticiones_del_fo(self):
        fichero = self.carpeta / "peticiones.txt"
        fichero.write_text("# como WM_FO/peticiones_5_riegos.txt, con estaciones de la prueba\n"
                           "WS-E1;3\nWS-E5;3\n", encoding="utf-8")
        self.assertEqual(self.fo1.ejecutar_fichero(str(fichero)), [True, True])

    # INT-10 ---------------------------------------------------------------------
    def test_zz_int_10_front(self):
        with urllib.request.urlopen(FRONT + "/", timeout=10) as respuesta:
            pagina = respuesta.read().decode("utf-8")
        for seccion in ("Registro", "Token (clave)", "Operarios", "Clima y alertas",
                        "Mensajes de WM_W", "Errores y avisos", "Riegos en curso"):
            self.assertIn(seccion, pagina)
        for ruta in ("/api/v1/estaciones", "/api/v1/operarios", "/api/v1/clima",
                     "/api/v1/alertas", "/api/v1/auditoria", "/api/v1/eventos"):
            codigo, _ = api("GET", ruta, base=FRONT)
            self.assertEqual(codigo, 200, ruta)
        una = api("GET", "/api/v1/estaciones/WS-E1", base=FRONT)[1]
        self.assertTrue({"registro", "clave", "alerta_clima", "estado"} <= set(una))
        self.assertEqual(api("POST", "/api/v1/riegos", {"ws_id": "WS-E1", "duracion_s": 3},
                             token=TOKEN_API, base=FRONT)[0], 405, "Front de solo consulta (D7)")

    # INT-11 ---------------------------------------------------------------------
    def test_zz_int_11_auditoria_completa_y_kafka_cifrado(self):
        eventos = api("GET", "/api/v1/auditoria?limite=500")[1]["auditoria"]
        acciones = {e["accion"] for e in eventos}
        esperadas = {"REGISTRY_ALTA", "REGISTRY_BAJA", "AUTH_OK", "AUTH_KO", "CLAVE_EMITIDA",
                     "CLAVE_REVOCADA", "WS_CONECTADA", "WS_DESCONECTADA", "FUGA", "FUGA_RESUELTA",
                     "WS_CAMBIO_ESTADO", "WS_BLOQUEADA", "WS_ACTIVADA", "ALERTA_CLIMA",
                     "ALERTA_CANCELADA", "RIEGO_SOLICITADO", "RIEGO_DENEGADO", "RIEGO_INICIADO",
                     "RIEGO_FINALIZADO", "MENSAJE_RECHAZADO", "API_OPERACION"}
        self.assertEqual(esperadas - acciones, set(), "acciones del catálogo que faltan")
        for evento in eventos:
            self.assertTrue(evento["fecha"] and evento["origen_tipo"], evento)
        de_fo = [e for e in eventos if e["origen_tipo"] == "FO"]
        self.assertTrue(de_fo and all(e["ip"] for e in de_fo), "IP declarada del FO")
        # Todo lo que las estaciones de la prueba intercambian por Kafka va cifrado.
        consumidor = KafkaConsumer("wm.ordenes", "wm.eventos_ws", bootstrap_servers=KAFKA,
                                   auto_offset_reset="earliest", enable_auto_commit=False,
                                   consumer_timeout_ms=8000,
                                   value_deserializer=lambda b: json.loads(b.decode("utf-8")))
        mensajes = [r.value for r in consumidor if str(r.value.get("ws_id", "")).startswith("WS-E")]
        consumidor.close()
        self.assertTrue(mensajes)
        en_claro = [m for m in mensajes if set(m) != {"ws_id", "cifrado"}]
        self.assertEqual(en_claro, [], f"{len(en_claro)} de {len(mensajes)} mensajes en claro")
        print(f"\n    INT-11: {len(acciones)} acciones auditadas; {len(mensajes)} mensajes de Kafka, "
              "todos cifrados")


if __name__ == "__main__":
    unittest.main()
