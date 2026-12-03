"""Autenticación de las WS en CENTRAL con la credencial del Registry y entrega
de la clave simétrica al Engine (Issues #4, #7 y #8, ARCHITECTURE.md §3.2–3.3)."""

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest

from WM_Central import CentralTCP, SesionMonitor, credencial_caducada
from WM_WS_M import (ClienteRegistry, Credenciales, ErrorRegistry, RegistryNoResponde,
                     entregar_clave, ejecutar)

try:
    from common.certificados import generar_en
    from common.seguridad import (contexto_tls_cliente, contexto_tls_servidor, hash_credencial,
                                  verificar_credencial)
    from WM_WS_E import EstacionSimulada
    HAY_CRYPTOGRAPHY = True
except ImportError:
    HAY_CRYPTOGRAPHY = False

CREDENCIAL = "credencial-de-prueba-0123456789abcdefghijklmn"


def dar_de_alta(bd, ws_id, credencial=CREDENCIAL, ubicacion="Parque"):
    """Lo que hace WM_Registry: guarda el hash de la credencial (pocas iteraciones: es una prueba)."""
    bd.alta_registry(ws_id, ubicacion, hash_credencial(credencial, iteraciones=1000))


@unittest.skipUnless(HAY_CRYPTOGRAPHY, "Hace falta cryptography (requirements.txt)")
class PruebasAutenticacionCentral(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.central = CentralTCP(ruta_bd=f"{temporal.name}/wm.db")
        self.bd = self.central.bd
        dar_de_alta(self.bd, "WS-01")

    def sesion(self, exigir=True, caducidad_s=None):
        return SesionMonitor(self.central.registro, ip="10.0.0.7",
                             exigir_autenticacion=exigir, caducidad_s=caducidad_s)

    def test_credencial_correcta_devuelve_la_clave_y_conecta(self):
        respuesta = self.sesion().procesar(f"AUTENTICAR#WS-01#{CREDENCIAL}")
        ok, ws_id, clave = respuesta.split("#")
        self.assertEqual((ok, ws_id), ("OK", "WS-01"))
        self.assertEqual(self.bd.obtener_estacion("WS-01", secretos=True)["clave_cifrado"], clave)
        self.assertTrue(self.central.registro.estado()["WS-01"]["conectada"])

    def test_la_clave_es_unica_por_estacion_y_se_mantiene_al_reconectar(self):
        dar_de_alta(self.bd, "WS-02", "otra-credencial-0123456789abcdefghijklmnopq")
        primera = self.sesion()
        clave_1 = primera.procesar(f"AUTENTICAR#WS-01#{CREDENCIAL}").split("#")[2]
        clave_2 = self.sesion().procesar(
            "AUTENTICAR#WS-02#otra-credencial-0123456789abcdefghijklmnopq").split("#")[2]
        self.assertNotEqual(clave_1, clave_2)
        primera.cerrar()  # el Monitor se desconecta y vuelve
        self.assertEqual(self.sesion().procesar(f"AUTENTICAR#WS-01#{CREDENCIAL}").split("#")[2],
                         clave_1)

    def test_rechazos(self):
        self.bd.alta_registry("WS-03", "Parque", hash_credencial("x" * 43, iteraciones=1000))
        self.bd.baja_registry("WS-03")
        casos = [
            (f"AUTENTICAR#WS-01#{'y' * 43}", "KO#CREDENCIAL_INVALIDA"),
            (f"AUTENTICAR#WS-99#{CREDENCIAL}", "KO#WS_NO_REGISTRADA"),
            (f"AUTENTICAR#WS-03#{'x' * 43}", "KO#WS_DADA_DE_BAJA"),
        ]
        for mensaje, esperado in casos:
            with self.subTest(mensaje=mensaje), self.assertLogs("WM_Central", "WARNING"):
                sesion = self.sesion()
                self.assertEqual(sesion.procesar(mensaje), esperado)
                self.assertIsNone(sesion.ws_id)
        # Una petición mal formada se rechaza sin consultar la BD.
        self.assertEqual(self.sesion().procesar("AUTENTICAR#WS-01#"), "KO#ID o credencial no validos")
        self.assertFalse(self.central.registro.estado().get("WS-01", {}).get("conectada"))

    def test_cinco_credenciales_erroneas(self):
        """SEC-04: cada intento fallido se rechaza y se audita con la IP, sin la credencial."""
        erroneas = [f"{letra * 43}" for letra in "abcde"]
        with self.assertLogs("WM_Central", "WARNING"):
            for credencial in erroneas:
                sesion = self.sesion()
                self.assertEqual(sesion.procesar(f"AUTENTICAR#WS-01#{credencial}"),
                                 "KO#CREDENCIAL_INVALIDA")
                self.assertIsNone(sesion.ws_id)
        rechazos = self.bd.listar_auditoria(accion="AUTH_KO", origen_id="WS-01")
        self.assertEqual(len(rechazos), 5)
        self.assertEqual({(e["resultado"], e["ip"]) for e in rechazos}, {("KO", "10.0.0.7")})
        volcado = json.dumps(rechazos)
        for credencial in erroneas:
            self.assertNotIn(credencial, volcado)
        self.assertIsNone(self.central.registro.clave_de("WS-01"), "no se emite ninguna clave")

    def test_credencial_caducada(self):
        with self.bd._conexion() as conexion:
            hace_dos_dias = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
            conexion.execute("UPDATE estaciones SET fecha_alta=? WHERE id='WS-01'", (hace_dos_dias,))
        with self.assertLogs("WM_Central", "WARNING"):
            self.assertEqual(self.sesion(caducidad_s=86400).procesar(f"AUTENTICAR#WS-01#{CREDENCIAL}"),
                             "KO#CREDENCIAL_CADUCADA")
        # Sin límite configurado (o dentro del plazo) sigue valiendo.
        self.assertTrue(self.sesion().procesar(f"AUTENTICAR#WS-01#{CREDENCIAL}").startswith("OK#"))

    def test_con_seguridad_el_registro_de_release_1_se_rechaza(self):
        with self.assertLogs("WM_Central", "WARNING"):
            self.assertEqual(self.sesion(exigir=True).procesar("REGISTRO#WS-01#Parque"),
                             "KO#AUTENTICACION_REQUERIDA")
        self.assertEqual(self.sesion(exigir=False).procesar("REGISTRO#WS-01#Parque"), "OK#WS-01")

    def test_auditoria_con_ip_y_sin_secretos(self):
        clave = self.sesion().procesar(f"AUTENTICAR#WS-01#{CREDENCIAL}").split("#")[2]
        with self.assertLogs("WM_Central", "WARNING"):
            self.sesion().procesar(f"AUTENTICAR#WS-01#{'z' * 43}")
        eventos = self.bd.listar_auditoria(origen_id="WS-01")
        acciones = {(e["accion"], e["resultado"]) for e in eventos}
        self.assertTrue({("AUTH_OK", "OK"), ("CLAVE_EMITIDA", "OK"), ("AUTH_KO", "KO")} <= acciones)
        self.assertTrue(all(e["ip"] == "10.0.0.7" for e in eventos))
        volcado = json.dumps(eventos)
        self.assertNotIn(CREDENCIAL, volcado)
        self.assertNotIn(clave, volcado)

    def test_caducidad(self):
        ahora = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
        self.assertFalse(credencial_caducada("2026-12-01T11:00:00+00:00", 7200, ahora))
        self.assertTrue(credencial_caducada("2026-12-01T09:00:00+00:00", 7200, ahora))
        self.assertFalse(credencial_caducada(None, 7200, ahora))
        self.assertTrue(credencial_caducada("no es una fecha", 7200, ahora))


@unittest.skipUnless(HAY_CRYPTOGRAPHY, "Hace falta cryptography (requirements.txt)")
class PruebasMonitorConCredencial(unittest.TestCase):
    """Monitor real contra una CENTRAL real por TLS, exigiendo autenticación."""

    @classmethod
    def setUpClass(cls):
        cls.carpeta = Path(tempfile.mkdtemp())
        cls.certs = generar_en(cls.carpeta / "certs", ["127.0.0.1", "localhost"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.carpeta, ignore_errors=True)

    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.central = CentralTCP(host="127.0.0.1", puerto_escucha=0, timeout=1.0,
                                  ruta_bd=f"{temporal.name}/wm.db", exigir_autenticacion=True,
                                  contexto_tls=contexto_tls_servidor(self.certs["cert"],
                                                                     self.certs["key"]))
        dar_de_alta(self.central.bd, "WS-01")
        hilo = threading.Thread(target=self.central.servir, daemon=True)
        hilo.start()
        self.assertTrue(self.central.lista.wait(3))
        self.addCleanup(hilo.join, 5)
        self.addCleanup(self.central.detener)
        self.parada = threading.Event()
        self.credenciales = Credenciales("WS-01", temporal.name)

    def monitor(self):
        hilo = threading.Thread(target=ejecutar, daemon=True, kwargs=dict(
            host="127.0.0.1", puerto_central=self.central.puerto, ws_id="WS-01",
            ubicacion="Parque", parada=self.parada, intervalo=0.05, timeout=1.0,
            reintento=0.05, contexto_tls=contexto_tls_cliente(self.certs["ca"]),
            credenciales=self.credenciales))
        hilo.start()
        self.addCleanup(hilo.join, 5)
        self.addCleanup(self.parada.set)

    def clave_en_bd(self):
        return self.central.bd.obtener_estacion("WS-01", secretos=True)["clave_cifrado"]

    def test_sin_credencial_espera_al_alta_y_luego_se_autentica(self):
        with self.assertLogs("WM_WS_M", "WARNING"):
            self.monitor()
            self.assertFalse(self.credenciales.autenticada.wait(0.5))
        self.credenciales.guardar(CREDENCIAL)  # opción 1 del menú
        self.assertTrue(self.credenciales.autenticada.wait(3))
        self.assertEqual(self.credenciales.clave()[1], self.clave_en_bd())

    def test_credencial_rechazada_no_cierra_el_monitor(self):
        self.credenciales.guardar("y" * 43)
        with self.assertLogs("WM_WS_M", "ERROR"):
            self.monitor()
            self.assertFalse(self.credenciales.autenticada.wait(0.5))
        self.assertEqual(self.credenciales.rechazo, "CREDENCIAL_INVALIDA")
        self.credenciales.guardar(CREDENCIAL)  # baja y alta desde el menú
        self.assertTrue(self.credenciales.autenticada.wait(3))
        self.assertIsNone(self.credenciales.rechazo)

    def test_reautenticarse_desde_el_menu(self):
        self.credenciales.guardar(CREDENCIAL)
        self.monitor()
        self.assertTrue(self.credenciales.autenticada.wait(3))
        self.credenciales.autenticada.clear()
        self.credenciales.reautenticar.set()  # opción 3 del menú
        self.assertTrue(self.credenciales.autenticada.wait(3))
        self.assertEqual(self.credenciales.clave()[1], self.clave_en_bd())

    def test_revocacion_desde_central_y_nueva_clave_desde_el_menu(self):
        self.credenciales.guardar(CREDENCIAL)
        self.monitor()
        self.assertTrue(self.credenciales.autenticada.wait(3))
        vieja = self.credenciales.clave()[1]
        with self.assertLogs("WM_Central", "WARNING"), self.assertLogs("WM_WS_M", "WARNING"):
            self.assertTrue(self.central.gestor.revocar("WS-01"))
            limite = time.monotonic() + 3
            while self.credenciales.rechazo != "CLAVE_REVOCADA" and time.monotonic() < limite:
                time.sleep(0.02)
        self.assertEqual(self.credenciales.rechazo, "CLAVE_REVOCADA")
        self.assertIsNone(self.credenciales.clave()[1], "el Engine recibirá REVOCADA")
        self.assertTrue(self.central.registro.estado()["WS-01"]["conectada"],
                        "la sesión sigue abierta")
        self.credenciales.autenticada.clear()
        self.credenciales.reautenticar.set()  # opción 3 del menú
        self.assertTrue(self.credenciales.autenticada.wait(3))
        nueva = self.credenciales.clave()[1]
        self.assertNotEqual(nueva, vieja)
        self.assertEqual(nueva, self.clave_en_bd())
        self.assertIsNone(self.credenciales.rechazo)

    def test_la_credencial_se_guarda_fuera_del_codigo_y_se_borra_en_la_baja(self):
        self.credenciales.guardar(CREDENCIAL)
        self.assertEqual(self.credenciales.ruta.name, "ws_WS-01.cred")
        self.assertEqual(self.credenciales.credencial(), CREDENCIAL)
        self.credenciales.nueva_clave("clave")
        self.credenciales.borrar()
        self.assertIsNone(self.credenciales.credencial())
        self.assertIsNone(self.credenciales.clave()[1])


class CanalFalso:
    """Canal que responde como el Engine y apunta lo que se le envía."""

    def __init__(self, estacion):
        self.estacion = estacion
        self.enviado = []

    def peticion(self, texto):
        self.enviado.append(texto)
        return self.estacion.responder_monitor(texto)


@unittest.skipUnless(HAY_CRYPTOGRAPHY, "Hace falta cryptography (requirements.txt)")
class PruebasClaveEnElEngine(unittest.TestCase):
    def setUp(self):
        from common.seguridad import generar_clave
        self.clave = generar_clave()
        self.engine = EstacionSimulada(lambda *_: True)
        self.engine.responder_monitor("ID#WS-01")
        self.credenciales = Credenciales("WS-01", tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.credenciales.ruta.parent, True)

    def test_el_monitor_entrega_la_clave_solo_cuando_cambia(self):
        canal = CanalFalso(self.engine)
        with self.assertLogs("WM_WS_E", "INFO"):
            self.credenciales.nueva_clave(self.clave)
            enviada = entregar_clave(canal, self.credenciales, None)
        self.assertEqual(self.engine.clave, self.clave)
        self.assertEqual(entregar_clave(canal, self.credenciales, enviada), enviada)
        self.assertEqual(len(canal.enviado), 1, "la misma clave no se reenvía")
        with self.assertLogs("WM_WS_E", "WARNING"):
            self.credenciales.descartar_clave()  # baja o revocación
            entregar_clave(canal, self.credenciales, enviada)
        self.assertEqual(canal.enviado[-1], "REVOCADA")
        self.assertIsNone(self.engine.clave)

    def test_el_engine_rechaza_una_clave_no_valida(self):
        with self.assertLogs("WM_WS_E", "WARNING"):
            self.assertEqual(self.engine.responder_monitor("CLAVE#no-es-una-clave"),
                             "KO#Clave no valida")
        self.assertIsNone(self.engine.clave)

    def test_la_clave_no_aparece_en_el_resumen(self):
        self.engine.responder_monitor(f"CLAVE#{self.clave}")
        self.assertNotIn(self.clave, self.engine.resumen())
        self.assertIn("con clave de cifrado", self.engine.resumen())


class RegistryFalso(BaseHTTPRequestHandler):
    """Lo mínimo de la API de WM_Registry para probar el cliente del Monitor."""

    estaciones = {}

    def _json(self, codigo, datos=None):
        cuerpo = json.dumps(datos).encode() if datos is not None else b""
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_PUT(self):
        ws_id = self.path.rsplit("/", 1)[1]
        datos = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if ws_id in self.estaciones:
            return self._json(409, {"error": "La estación ya está dada de alta"})
        self.estaciones[ws_id] = datos["ubicacion"]
        self._json(201, {"ws_id": ws_id, "ubicacion": datos["ubicacion"], "credencial": CREDENCIAL})

    def do_DELETE(self):
        if self.headers.get("Authorization") != f"Bearer {CREDENCIAL}":
            return self._json(401, {"error": "Credencial no válida"})
        self.estaciones.pop(self.path.rsplit("/", 1)[1], None)
        self._json(204)

    def log_message(self, *_):
        pass


@unittest.skipUnless(HAY_CRYPTOGRAPHY, "Hace falta cryptography (requirements.txt)")
class PruebasClienteRegistry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.carpeta = Path(tempfile.mkdtemp())
        cls.certs = generar_en(cls.carpeta / "certs", ["127.0.0.1", "localhost"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.carpeta, ignore_errors=True)

    def setUp(self):
        RegistryFalso.estaciones = {}
        servidor = ThreadingHTTPServer(("127.0.0.1", 0), RegistryFalso)
        servidor.socket = contexto_tls_servidor(self.certs["cert"], self.certs["key"]).wrap_socket(
            servidor.socket, server_side=True)
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        self.addCleanup(servidor.server_close)
        self.addCleanup(servidor.shutdown)
        self.url = f"https://127.0.0.1:{servidor.server_address[1]}"
        self.registry = ClienteRegistry(self.url, contexto_tls_cliente(self.certs["ca"]))

    def test_alta_devuelve_la_credencial_y_la_baja_la_usa(self):
        self.assertEqual(self.registry.alta("WS-04", "River Park"), CREDENCIAL)
        with self.assertRaises(ErrorRegistry) as error:
            self.registry.alta("WS-04", "River Park")
        self.assertEqual(error.exception.codigo, 409)
        with self.assertRaises(ErrorRegistry) as error:
            self.registry.baja("WS-04", "otra")
        self.assertEqual(error.exception.codigo, 401)
        self.registry.baja("WS-04", CREDENCIAL)
        self.assertEqual(RegistryFalso.estaciones, {})

    def test_registry_caido_o_con_certificado_no_fiable(self):
        caido = ClienteRegistry("https://127.0.0.1:1", contexto_tls_cliente(self.certs["ca"]),
                                timeout=1)
        with self.assertRaises(RegistryNoResponde):
            caido.alta("WS-04", "River Park")
        otra_ca = generar_en(self.carpeta / "otra", ["127.0.0.1"], nueva_ca=True)
        desconfiado = ClienteRegistry(self.url, contexto_tls_cliente(otra_ca["ca"]))
        with self.assertRaises(RegistryNoResponde):
            desconfiado.alta("WS-04", "River Park")
        self.assertEqual(RegistryFalso.estaciones, {}, "sin TLS de confianza no se envía nada")

    def test_la_credencial_del_registry_la_verifica_central(self):
        # El hash que guarda el Registry (Node.js) usa el formato de common/seguridad.py.
        self.assertTrue(verificar_credencial(CREDENCIAL, hash_credencial(CREDENCIAL, 1000)))


if __name__ == "__main__":
    unittest.main()
