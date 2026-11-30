"""Módulo de auditoría estructurada: SQLite + JSON Lines (Issue #14)."""

from datetime import datetime
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock
import urllib.request

from api_central import ApiCentral
from common.auditoria import ACCIONES, OCULTO, Auditoria, limpiar
from common.base_datos import BaseDatos
from common.protocolo import Canal
from common.topics import TOPIC_EVENTOS_WS, TOPIC_ORDENES
from panel_web import RegistroEventos, crear_panel
from WM_Central import CentralTCP, SesionMonitor

try:
    from WM_WS_E import EstacionSimulada
except ImportError:  # kafka-python no instalado
    EstacionSimulada = None

try:
    from tests.test_autenticacion import CREDENCIAL, dar_de_alta
    HAY_CRYPTOGRAPHY = True
except ImportError:
    HAY_CRYPTOGRAPHY = False


def leer_jsonl(ruta):
    return [json.loads(linea) for linea in Path(ruta).read_text(encoding="utf-8").splitlines()]


class BdQueFalla:
    """Imita una BD bloqueada; con fallar=False vuelve a funcionar."""

    def __init__(self, bd):
        self.bd = bd
        self.fallar = True

    def insertar_auditoria(self, *args, **kwargs):
        if self.fallar:
            raise sqlite3.OperationalError("database is locked")
        return self.bd.insertar_auditoria(*args, **kwargs)


class PruebasAuditoria(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.carpeta = Path(temporal.name)
        self.bd = BaseDatos(self.carpeta / "wm.db")
        self.jsonl = self.carpeta / "data" / "auditoria.jsonl"
        self.auditoria = Auditoria(self.bd, self.jsonl)

    def test_cada_evento_va_a_la_bd_y_al_fichero_con_fecha_completa(self):
        self.assertTrue(self.auditoria.registrar("AUTH_OK", "OK", "WS", "WS-04", "10.0.0.7"))
        fila = self.bd.listar_auditoria()[0]
        linea = leer_jsonl(self.jsonl)[0]
        self.assertEqual((fila["origen_tipo"], fila["origen_id"], fila["ip"], fila["accion"],
                          fila["resultado"]), ("WS", "WS-04", "10.0.0.7", "AUTH_OK", "OK"))
        self.assertEqual(linea["fecha"], fila["fecha"], "el mismo instante en los dos sitios")
        self.assertIsNotNone(datetime.fromisoformat(linea["fecha"]).tzinfo, "fecha con zona")

    def test_detalle_en_json(self):
        self.auditoria.registrar("ALERTA_CLIMA", "OK", "WM_W", "WS-04", "10.0.0.9",
                                 motivo="HELADA", ciudad="Oslo,NO", temperatura_c=-4.2)
        esperado = {"motivo": "HELADA", "ciudad": "Oslo,NO", "temperatura_c": -4.2}
        self.assertEqual(self.bd.listar_auditoria()[0]["detalle"], esperado)
        self.assertEqual(leer_jsonl(self.jsonl)[0]["detalle"], esperado)

    def test_ningun_secreto_llega_a_la_auditoria(self):
        secretos = ["credencial-super-secreta", "clave-fernet-secreta", "token-secreto",
                    "hash-secreto", "api-key-secreta"]
        self.auditoria.registrar(
            "AUTH_KO", "KO", "WS", "WS-04", motivo="CREDENCIAL_INVALIDA",
            credencial=secretos[0], clave=secretos[1], cabeceras={"Authorization": "Bearer x"},
            otros={"token_wm_w": secretos[2], "credencial_hash": secretos[3]},
            error=f"GET /weather?q=Oslo&appid={secretos[4]} falló; Bearer {secretos[2]}")
        for texto in (json.dumps(self.bd.listar_auditoria()), self.jsonl.read_text(encoding="utf-8")):
            for secreto in secretos:
                self.assertNotIn(secreto, texto)
        detalle = leer_jsonl(self.jsonl)[0]["detalle"]
        self.assertEqual(detalle["motivo"], "CREDENCIAL_INVALIDA", "lo que no es secreto se conserva")
        self.assertEqual(detalle["credencial"], OCULTO)
        self.assertEqual(detalle["cabeceras"]["Authorization"], OCULTO)

    def test_limpiar_acota_textos_y_estructuras(self):
        self.assertEqual(len(limpiar("x" * 2000)), 501)
        self.assertEqual(len(limpiar(list(range(200)))), 50)
        self.assertEqual(limpiar({"nivel": {"a": {"b": {"c": {"d": {"e": {"f": 1}}}}}}})
                         ["nivel"]["a"]["b"]["c"]["d"]["e"], "…")

    def test_eventos_no_validos_se_descartan(self):
        with self.assertLogs("WM_Central", "WARNING"):
            self.assertFalse(self.auditoria.registrar("ACCION_INVENTADA", "OK", "WS"))
            self.assertFalse(self.auditoria.registrar("AUTH_OK", "QUIZA", "WS"))
            self.assertFalse(self.auditoria.registrar("AUTH_OK", "OK", "MARCIANO"))
        self.assertEqual(self.bd.listar_auditoria(), [])
        self.assertFalse(self.jsonl.exists())

    def test_con_la_bd_bloqueada_se_guarda_en_el_fichero(self):
        bd = BdQueFalla(self.bd)
        auditoria = Auditoria(bd, self.jsonl)
        with self.assertLogs("WM_Central", "ERROR") as avisos:
            for _ in range(3):
                self.assertTrue(auditoria.registrar("FUGA", "OK", "WS", "WS-04"))
        self.assertEqual(len(avisos.records), 1, "se avisa al empezar a fallar")
        self.assertEqual(len(leer_jsonl(self.jsonl)), 3)
        bd.fallar = False
        with self.assertLogs("WM_Central", "INFO") as avisos:
            auditoria.registrar("FUGA_RESUELTA", "OK", "WS", "WS-04")
        self.assertIn("vuelve a guardarse", avisos.output[0])
        self.assertEqual(len(self.bd.listar_auditoria()), 1)

    def test_con_el_fichero_no_escribible_se_guarda_en_la_bd(self):
        self.jsonl.mkdir(parents=True)  # un directorio en lugar del fichero: no se puede abrir
        with self.assertLogs("WM_Central", "ERROR"):
            self.assertTrue(self.auditoria.registrar("WS_BLOQUEADA", "OK", "CENTRAL", "WS-04"))
        self.assertEqual(len(self.bd.listar_auditoria()), 1)

    def test_si_fallan_los_dos_no_se_lanza_nada(self):
        self.jsonl.mkdir(parents=True)
        auditoria = Auditoria(BdQueFalla(self.bd), self.jsonl)
        with self.assertLogs("WM_Central", "ERROR"):
            self.assertFalse(auditoria.registrar("ERROR", "KO", "CENTRAL", detalle="Kafka caído"))

    def test_consulta_con_filtros(self):
        self.auditoria.registrar("AUTH_OK", "OK", "WS", "WS-04")
        self.auditoria.registrar("AUTH_KO", "KO", "WS", "WS-05")
        self.auditoria.registrar("AUTH_OK", "OK", "WS", "WS-05")
        self.assertEqual(len(self.auditoria.consultar(accion="AUTH_OK")), 2)
        self.assertEqual([e["accion"] for e in self.auditoria.consultar(ws_id="WS-05")],
                         ["AUTH_OK", "AUTH_KO"], "más recientes primero")
        self.assertEqual(self.auditoria.consultar(desde="2999-01-01T00:00:00+00:00"), [])
        self.assertEqual(len(self.auditoria.consultar(limite=1)), 1)

    def test_el_catalogo_incluye_lo_que_pide_el_enunciado(self):
        # p. 4, punto 4: autenticaciones, fugas, cambios de situación, bloqueos y errores.
        for accion in ("AUTH_OK", "AUTH_KO", "FUGA", "WS_CAMBIO_ESTADO", "WS_BLOQUEADA", "ERROR"):
            self.assertIn(accion, ACCIONES)


@unittest.skipIf(EstacionSimulada is None, "Requiere kafka-python")
class PruebasEventosAuditados(unittest.TestCase):
    """Escenario de punta a punta (Issue #18): cada evento que pide el enunciado
    (p. 4, punto 4) queda auditado, con la IP de la WS y la declarada por el FO."""

    IP_WS = "10.0.0.7"
    IP_FO = "192.168.1.20"

    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.carpeta = Path(temporal.name)
        self.central = CentralTCP(timeout=1, ruta_bd=f"{temporal.name}/wm.db")
        self.central.bd.registrar_estacion("WS-01", "Parque")
        self.central.bd.guardar_operario("FO1", "Ana")
        self.publicado = []
        self.engine = EstacionSimulada(self._publicar, medir_caudal=lambda: 12.0)
        self.engine.responder_monitor("ID#WS-01")
        self.central.gestor.publicar = self._publicar

    def _publicar(self, topic, mensaje, clave=None):
        """Bus en memoria: órdenes al Engine y eventos del Engine a CENTRAL."""
        self.publicado.append((topic, mensaje))
        if topic == TOPIC_ORDENES:
            self.engine.procesar_orden(mensaje)
        elif topic == TOPIC_EVENTOS_WS:
            self.central.gestor.procesar_evento(mensaje)
        return True

    def acciones(self):
        return [e["accion"] for e in reversed(self.central.bd.listar_auditoria(limite=500))]

    def test_escenario_completo(self):
        gestor = self.central.gestor
        cliente, servidor = socket.socketpair()
        self.addCleanup(cliente.close)
        hilo = threading.Thread(target=self.central.atender, args=(servidor, (self.IP_WS, 50000)))
        hilo.start()
        canal = Canal(cliente, timeout=1)
        canal.saludar()
        self.assertEqual(canal.peticion("REGISTRO#WS-01#Parque"), "OK#WS-01")
        gestor.auditar_cambios_estado()  # estado de partida

        # Riego pedido por un operario (con su IP declarada) que termina por tiempo.
        gestor.procesar_peticion({"tipo": "SOLICITUD", "peticion_id": "P1", "origen": "FO",
                                  "fo_id": "FO1", "ws_id": "WS-01", "duracion_s": 2,
                                  "ip": self.IP_FO})
        gestor.auditar_cambios_estado()
        for _ in range(2):
            self.engine.avanzar_segundo()  # telemetría: no se audita
        gestor.auditar_cambios_estado()
        # Solicitud denegada (operario no registrado) con una IP no válida: se ignora.
        gestor.procesar_peticion({"tipo": "SOLICITUD", "peticion_id": "P2", "origen": "FO",
                                  "fo_id": "FO9", "ws_id": "WS-01", "duracion_s": 2,
                                  "ip": "no-es-una-ip"})
        # Fuga y resolución por el socket del Monitor.
        self.assertEqual(canal.peticion("AVERIA#WS-01"), "OK")
        self.assertEqual(canal.peticion("RESUELTA#WS-01"), "OK")
        # Bloqueo y activación desde CENTRAL; error de BD al crear un riego.
        gestor.ordenar("BLOQUEAR", "WS-01")
        gestor.ordenar("ACTIVAR", "WS-01")
        with mock.patch.object(self.central.bd, "crear_riego",
                               side_effect=sqlite3.OperationalError("disk I/O error")), \
                self.assertLogs("WM_Central", "ERROR"):
            gestor.ordenar("INICIAR", "WS-01", 5)
        canal.cerrar()
        hilo.join(timeout=2)

        acciones = self.acciones()
        for accion in ("WS_CONECTADA", "RIEGO_SOLICITADO", "RIEGO_INICIADO", "WS_CAMBIO_ESTADO",
                       "RIEGO_FINALIZADO", "RIEGO_DENEGADO", "FUGA", "FUGA_RESUELTA",
                       "WS_BLOQUEADA", "WS_ACTIVADA", "ERROR", "WS_DESCONECTADA"):
            self.assertIn(accion, acciones)
        eventos = self.central.bd.listar_auditoria(limite=500)
        de_la_ws = [e for e in eventos if e["accion"] in ("WS_CONECTADA", "FUGA", "FUGA_RESUELTA",
                                                          "WS_DESCONECTADA")]
        self.assertEqual({e["ip"] for e in de_la_ws}, {self.IP_WS}, "IP del socket del Monitor")
        solicitud = next(e for e in eventos if e["accion"] == "RIEGO_SOLICITADO"
                         and e["origen_tipo"] == "FO" and e["ip"])
        self.assertEqual((solicitud["origen_id"], solicitud["ip"]), ("FO1", self.IP_FO))
        self.assertTrue(solicitud["detalle"]["ip_declarada"])
        denegada = next(e for e in eventos if e["detalle"].get("peticion_id") == "P2"
                        and e["accion"] == "RIEGO_DENEGADO")
        self.assertIsNone(denegada["ip"], "una IP declarada no válida no se guarda")
        cambios = [(e["detalle"]["de"], e["detalle"]["a"]) for e in reversed(eventos)
                   if e["accion"] == "WS_CAMBIO_ESTADO"]
        self.assertEqual(cambios[:2], [("DISPONIBLE", "REGANDO"), ("REGANDO", "DISPONIBLE")])
        finalizado = next(e for e in eventos if e["accion"] == "RIEGO_FINALIZADO")
        self.assertEqual(finalizado["detalle"]["motivo"], "TIEMPO")
        self.assertNotIn("TELEMETRIA", json.dumps(eventos), "la telemetría no se audita")
        # El fichero JSONL tiene los mismos eventos que la BD.
        self.assertEqual(len(leer_jsonl(self.carpeta / "auditoria.jsonl")), len(eventos))

    def test_consulta_por_api_central(self):
        auditoria = self.central.auditoria
        auditoria.registrar("FUGA", "OK", "WS", "WS-01", self.IP_WS)
        auditoria.registrar("AUTH_KO", "KO", "WS", "WS-02", "10.0.0.8", motivo="CREDENCIAL_INVALIDA")
        api = ApiCentral(self.central)
        codigo, datos = api.resolver("GET", "/api/v1/auditoria?accion=FUGA")
        self.assertEqual((codigo, [e["origen_id"] for e in datos["auditoria"]]), (200, ["WS-01"]))
        self.assertEqual(len(api.resolver("GET", "/api/v1/auditoria?ws_id=WS-02")[1]["auditoria"]), 1)
        self.assertEqual(api.resolver("GET", "/api/v1/auditoria?desde=2999-01-01")[1]["auditoria"], [])
        self.assertEqual(len(api.resolver("GET", "/api/v1/auditoria?desde=2020-01-01T00:00:00Z")
                             [1]["auditoria"]), 2)
        for consulta in ("accion=INVENTADA", "limite=0", "limite=abc", "desde=ayer"):
            with self.subTest(consulta=consulta):
                self.assertEqual(api.resolver("GET", f"/api/v1/auditoria?{consulta}")[0], 400)

    def test_las_ordenes_del_panel_se_auditan_con_la_ip(self):
        self.central.registro.registrar("WS-01", "Parque", sesion=object())
        servidor = crear_panel(self.central, RegistroEventos(), host="127.0.0.1", puerto=0)
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        self.addCleanup(servidor.server_close)
        self.addCleanup(servidor.shutdown)
        peticion = urllib.request.Request(
            f"http://127.0.0.1:{servidor.server_address[1]}/api/orden", method="POST",
            data=json.dumps({"accion": "BLOQUEAR", "ws_id": "WS-01"}).encode(),
            headers={"Content-Type": "application/json"})
        with self.assertLogs("WM_Central", "INFO"):
            with urllib.request.urlopen(peticion, timeout=2) as respuesta:
                self.assertEqual(respuesta.status, 200)
        operacion = self.central.bd.listar_auditoria(accion="API_OPERACION")[0]
        self.assertEqual((operacion["origen_tipo"], operacion["ip"], operacion["detalle"]["operacion"]),
                         ("API", "127.0.0.1", "BLOQUEAR"))


@unittest.skipUnless(HAY_CRYPTOGRAPHY, "Hace falta cryptography (requirements.txt)")
class PruebasAuditoriaDeCentral(unittest.TestCase):
    def test_central_escribe_auditoria_jsonl_junto_a_la_bd(self):
        with tempfile.TemporaryDirectory() as carpeta:
            central = CentralTCP(ruta_bd=f"{carpeta}/wm.db", exigir_autenticacion=True)
            dar_de_alta(central.bd, "WS-04")
            sesion = SesionMonitor(central.registro, ip="10.0.0.7", exigir_autenticacion=True,
                                   auditoria=central.auditoria)
            clave = sesion.procesar(f"AUTENTICAR#WS-04#{CREDENCIAL}").split("#")[2]
            eventos = leer_jsonl(Path(carpeta) / "auditoria.jsonl")
            self.assertEqual([(e["accion"], e["ip"]) for e in eventos],
                             [("AUTH_OK", "10.0.0.7"), ("CLAVE_EMITIDA", "10.0.0.7"),
                              ("WS_CONECTADA", "10.0.0.7")])
            texto = (Path(carpeta) / "auditoria.jsonl").read_text(encoding="utf-8")
            self.assertNotIn(CREDENCIAL, texto)
            self.assertNotIn(clave, texto)


if __name__ == "__main__":
    unittest.main()
