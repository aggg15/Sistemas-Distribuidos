"""Módulo de auditoría estructurada: SQLite + JSON Lines (Issue #14)."""

from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from common.auditoria import ACCIONES, OCULTO, Auditoria, limpiar
from common.base_datos import BaseDatos
from WM_Central import CentralTCP, SesionMonitor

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
                             [("AUTH_OK", "10.0.0.7"), ("CLAVE_EMITIDA", "10.0.0.7")])
            texto = (Path(carpeta) / "auditoria.jsonl").read_text(encoding="utf-8")
            self.assertNotIn(CREDENCIAL, texto)
            self.assertNotIn(clave, texto)


if __name__ == "__main__":
    unittest.main()
