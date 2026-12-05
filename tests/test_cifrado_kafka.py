"""Cifrado de los mensajes de Kafka entre CENTRAL y las WS y revocación de
claves (Issues #9 y #10, ARCHITECTURE.md §3.4)."""

import base64
from collections import namedtuple
import json
import tempfile
import unittest
from unittest import mock

from WM_Central import CentralTCP, SesionMonitor
from common.kafka_utils import TOPIC_EVENTOS_WS, TOPIC_ORDENES, TOPIC_PETICIONES
from panel_web import PeticionNoValida, validar_orden

try:
    from common.seguridad import MensajeNoValido, cifrar, descifrar, generar_clave
    from WM_WS_E import Engine
    from tests.test_autenticacion import CREDENCIAL, dar_de_alta
    HAY_CRYPTOGRAPHY = True
except ImportError:
    HAY_CRYPTOGRAPHY = False

RegistroKafka = namedtuple("RegistroKafka", "topic value")


def con_un_byte_cambiado(token, posicion):
    """El mismo token AES-GCM con un byte alterado (como lo modificaría un atacante)."""
    datos = bytearray(base64.urlsafe_b64decode(token))
    datos[posicion % len(datos)] ^= 0x01
    return base64.urlsafe_b64encode(bytes(datos)).decode()


@unittest.skipUnless(HAY_CRYPTOGRAPHY, "Hace falta cryptography (requirements.txt)")
class PruebasCifradoCentral(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.central = CentralTCP(ruta_bd=f"{temporal.name}/wm.db", exigir_autenticacion=True)
        self.central.productor = object()  # Kafka simulado: se apunta lo enviado
        self.enviados = []
        parche = mock.patch("common.kafka_utils.enviar",
                            lambda _p, topic, valor, clave=None: self.enviados.append((topic, valor)))
        parche.start()
        self.addCleanup(parche.stop)
        dar_de_alta(self.central.bd, "WS-01")
        self.sesion = self.autenticar()
        self.clave = self.central.registro.clave_de("WS-01")

    def autenticar(self):
        sesion = SesionMonitor(self.central.registro, gestor=self.central.gestor,
                               exigir_autenticacion=True)
        self.assertTrue(sesion.procesar(f"AUTENTICAR#WS-01#{CREDENCIAL}").startswith("OK#"))
        return sesion

    def sobre(self, mensaje, clave=None):
        return {"ws_id": mensaje["ws_id"], "cifrado": cifrar(clave or self.clave, mensaje)}

    def test_las_ordenes_viajan_cifradas_con_la_clave_de_la_estacion(self):
        with self.assertLogs("WM_Central", "INFO"):
            self.central.gestor.ordenar("BLOQUEAR", "WS-01")
        topic, valor = self.enviados[-1]
        self.assertEqual(topic, TOPIC_ORDENES)
        self.assertEqual(set(valor), {"ws_id", "cifrado"})
        self.assertNotIn("BLOQUEAR", json.dumps(valor), "el contenido no va en claro")
        self.assertEqual(descifrar(self.clave, valor["cifrado"]),
                         {"tipo": "BLOQUEAR", "ws_id": "WS-01"})

    def test_sin_clave_no_se_envian_ordenes(self):
        with self.assertLogs("WM_Central", "WARNING"):
            self.assertFalse(self.central.publicar(
                TOPIC_ORDENES, {"tipo": "ACTIVAR", "ws_id": "WS-02"}, "WS-02"))
        self.assertEqual(self.enviados, [])

    def test_abrir_sobre(self):
        evento = {"tipo": "TELEMETRIA", "ws_id": "WS-01", "riego_id": 1}
        self.assertEqual(self.central.abrir_sobre(self.sobre(evento), TOPIC_EVENTOS_WS), evento)
        # Las solicitudes del FO van en claro (enunciado, p. 5).
        peticion = {"tipo": "SOLICITUD", "origen": "FO", "fo_id": "FO-1", "ws_id": "WS-01"}
        self.assertEqual(self.central.abrir_sobre(peticion, TOPIC_PETICIONES), peticion)
        rechazados = [
            (self.sobre(evento, generar_clave()), TOPIC_EVENTOS_WS),         # otra clave
            (evento, TOPIC_EVENTOS_WS),                                       # en claro
            ({**peticion, "origen": "WS"}, TOPIC_PETICIONES),                 # en claro
            ({"ws_id": "WS-01", "cifrado": cifrar(self.clave, {**evento, "ws_id": "WS-07"})},
             TOPIC_EVENTOS_WS),                                               # suplanta otra WS
        ]
        with self.assertLogs("WM_Central", "ERROR"):
            for valor, topic in rechazados:
                with self.subTest(valor=valor):
                    self.assertIsNone(self.central.abrir_sobre(valor, topic))
                    self.assertEqual(self.central.registro.estado()["WS-01"]["incidencia"],
                                     "Mensajes no comprensibles")

    def test_el_problema_se_avisa_y_audita_una_vez_y_se_avisa_al_resolverse(self):
        evento = {"tipo": "TELEMETRIA", "ws_id": "WS-01"}
        with self.assertLogs("WM_Central", "ERROR") as avisos:
            for _ in range(3):
                self.central.abrir_sobre(self.sobre(evento, generar_clave()), TOPIC_EVENTOS_WS)
        self.assertEqual(len(avisos.records), 1)
        self.assertIn("Mensajes no comprensibles", avisos.output[0])
        self.assertEqual(len(self.central.bd.listar_auditoria(accion="MENSAJE_RECHAZADO")), 1)
        with self.assertLogs("WM_Central", "INFO") as avisos:
            self.central.abrir_sobre(self.sobre(evento), TOPIC_EVENTOS_WS)
        self.assertIn("restablecida", avisos.output[0])
        self.assertEqual(self.central.registro.estado()["WS-01"]["incidencia"], "")

    def test_revocar_deja_la_estacion_fuera_de_servicio_hasta_reautenticarse(self):
        vieja = self.clave
        with self.assertLogs("WM_Central", "WARNING"):
            self.central.gestor.ordenar("REVOCAR", "WS-01")
        self.assertIsNone(self.central.registro.clave_de("WS-01"))
        estado = self.central.registro.estado()["WS-01"]
        self.assertEqual((estado["estado"], estado["clave_revocada"]), ("FUERA_SERVICIO", True))
        self.assertEqual(len(self.central.bd.listar_auditoria(accion="CLAVE_REVOCADA")), 1)
        # La sesión sigue abierta: el PING avisa al Monitor.
        self.assertEqual(self.sesion.procesar("PING#WS-01"), "KO#CLAVE_REVOCADA")
        # Lo que el Engine aún cifre con la clave vieja se descarta sin alarma.
        evento = {"tipo": "RIEGO_FINALIZADO", "ws_id": "WS-01"}
        self.assertIsNone(self.central.abrir_sobre(self.sobre(evento, vieja), TOPIC_EVENTOS_WS))
        self.assertEqual(self.central.registro.estado()["WS-01"]["incidencia"], "")
        # Opción 3 del Monitor: nueva sesión y clave nueva.
        self.sesion.cerrar()
        self.autenticar()
        nueva = self.central.registro.clave_de("WS-01")
        self.assertNotEqual(nueva, vieja)
        self.assertEqual(self.central.registro.estado()["WS-01"]["estado"], "DISPONIBLE")

    def test_un_byte_modificado_se_rechaza_y_se_audita(self):
        """SEC-09 en CENTRAL: cualquier byte cambiado invalida el sobre."""
        evento = {"tipo": "RIEGO_FINALIZADO", "ws_id": "WS-01", "riego_id": 1}
        token = cifrar(self.clave, evento)
        longitud = len(base64.urlsafe_b64decode(token))
        with self.assertLogs("WM_Central", "ERROR"):
            for posicion in (0, 9, 25, longitud // 2, longitud - 1):
                with self.subTest(posicion=posicion):
                    sobre = {"ws_id": "WS-01", "cifrado": con_un_byte_cambiado(token, posicion)}
                    self.assertIsNone(self.central.abrir_sobre(sobre, TOPIC_EVENTOS_WS))
        self.assertEqual(len(self.central.bd.listar_auditoria(accion="MENSAJE_RECHAZADO")), 1,
                         "se audita al empezar el problema, no cada mensaje")

    def test_el_panel_solo_revoca_una_estacion_concreta(self):
        self.assertEqual(validar_orden({"accion": "REVOCAR", "ws_id": "WS-01"}, ["WS-01"]),
                         ("REVOCAR", "WS-01", None))
        with self.assertRaises(PeticionNoValida):
            validar_orden({"accion": "REVOCAR", "ws_id": None}, ["WS-01"])


@unittest.skipUnless(HAY_CRYPTOGRAPHY, "Hace falta cryptography (requirements.txt)")
class PruebasCifradoEngine(unittest.TestCase):
    def setUp(self):
        self.engine = Engine("kafka:9092", "127.0.0.1", 1)
        self.engine.productor = object()
        self.enviados = []
        parche = mock.patch("WM_WS_E.enviar",
                            lambda _p, topic, valor, clave=None: self.enviados.append((topic, valor)))
        parche.start()
        self.addCleanup(parche.stop)
        self.estacion = self.engine.estacion
        self.clave = generar_clave()
        with self.assertLogs("WM_WS_E", "INFO"):
            self.estacion.responder_monitor("ID#WS-01")
            self.estacion.responder_monitor(f"CLAVE#{self.clave}")

    def orden(self, clave=None, ws_id="WS-01"):
        mensaje = {"tipo": "ACTIVAR", "ws_id": ws_id}
        return {"ws_id": ws_id, "cifrado": cifrar(clave or self.clave, mensaje)}

    def test_publica_cifrado_con_su_clave(self):
        self.assertTrue(self.engine.publicar(TOPIC_EVENTOS_WS, {"tipo": "TELEMETRIA",
                                                                "ws_id": "WS-01"}))
        _, valor = self.enviados[-1]
        self.assertEqual(valor["ws_id"], "WS-01")
        self.assertEqual(descifrar(self.clave, valor["cifrado"]),
                         {"tipo": "TELEMETRIA", "ws_id": "WS-01"})

    def test_sin_clave_publica_en_claro(self):
        with self.assertLogs("WM_WS_E", "WARNING"):
            self.estacion.responder_monitor("REVOCADA")
        mensaje = {"tipo": "TELEMETRIA", "ws_id": "WS-01"}
        self.engine.publicar(TOPIC_EVENTOS_WS, mensaje)
        self.assertEqual(self.enviados[-1][1], mensaje)

    def test_abre_solo_las_ordenes_suyas_y_bien_cifradas(self):
        self.assertEqual(self.engine.abrir_sobre(self.orden()),
                         {"tipo": "ACTIVAR", "ws_id": "WS-01"})
        self.assertIsNone(self.engine.abrir_sobre(self.orden(ws_id="WS-02")))
        self.assertFalse(self.estacion.incomprensible, "lo de otra estación no es un error")
        with self.assertLogs("WM_WS_E", "ERROR") as avisos:
            self.assertIsNone(self.engine.abrir_sobre(self.orden(generar_clave())))
            self.assertIsNone(self.engine.abrir_sobre({"tipo": "ACTIVAR", "ws_id": "WS-01"}))
        self.assertEqual(len(avisos.records), 1, "se avisa al empezar, no en cada mensaje")
        self.assertIn("Mensajes con WM_Central no comprensibles", avisos.output[0])
        with self.assertLogs("WM_WS_E", "INFO") as avisos:
            self.engine.abrir_sobre(self.orden())
        self.assertIn("restablecida", avisos.output[0])

    def test_un_iniciar_riego_inyectado_en_kafka_no_abre_la_valvula(self):
        """SEC-08: un INICIAR_RIEGO en claro o con otra clave en wm.ordenes se ignora."""
        orden = {"tipo": "INICIAR_RIEGO", "ws_id": "WS-01", "riego_id": 66, "duracion_s": 30}
        token = cifrar(self.clave, orden)
        inyectados = [
            orden,                                                            # en claro
            {"ws_id": "WS-01", "cifrado": cifrar(generar_clave(), orden)},    # otra clave
            {"ws_id": "WS-01", "cifrado": con_un_byte_cambiado(token, 30)},   # SEC-09
            {"ws_id": "WS-01", "cifrado": "no-es-un-token"},
        ]
        with self.assertLogs("WM_WS_E", "ERROR"):
            for valor in inyectados:
                with self.subTest(valor=valor):
                    self.engine._recibir(RegistroKafka(TOPIC_ORDENES, valor))
                    self.assertIsNone(self.estacion.riego)
        self.assertEqual([v for _, v in self.enviados if "cifrado" not in v], [],
                         "nada sale en claro")
        # Control: la misma orden bien cifrada sí se ejecuta.
        with self.assertLogs("WM_WS_E", "INFO"):
            self.engine._recibir(RegistroKafka(TOPIC_ORDENES, {"ws_id": "WS-01",
                                                               "cifrado": token}))
        self.assertIsNotNone(self.estacion.riego)

    def test_clave_erronea_simulada_desde_el_menu(self):
        with self.assertLogs("WM_WS_E", "WARNING"):
            self.estacion.simular_clave_erronea(True)
        self.assertIn("CLAVE ERRÓNEA", self.estacion.resumen())
        self.engine.publicar(TOPIC_EVENTOS_WS, {"tipo": "TELEMETRIA", "ws_id": "WS-01"})
        with self.assertRaises(MensajeNoValido):
            descifrar(self.clave, self.enviados[-1][1]["cifrado"])  # CENTRAL no lo entiende
        with self.assertLogs("WM_WS_E", "ERROR"):
            self.assertIsNone(self.engine.abrir_sobre(self.orden()))
        with self.assertLogs("WM_WS_E", "INFO"):
            self.estacion.simular_clave_erronea(False)
            self.assertIsNotNone(self.engine.abrir_sobre(self.orden()))

    def test_central_entiende_al_engine(self):
        with tempfile.TemporaryDirectory() as carpeta:
            central = CentralTCP(ruta_bd=f"{carpeta}/wm.db", exigir_autenticacion=True)
            dar_de_alta(central.bd, "WS-01")
            sesion = SesionMonitor(central.registro, exigir_autenticacion=True)
            clave = sesion.procesar(f"AUTENTICAR#WS-01#{CREDENCIAL}").split("#")[2]
            with self.assertLogs("WM_WS_E", "INFO"):
                self.estacion.responder_monitor(f"CLAVE#{clave}")
            evento = {"tipo": "TELEMETRIA", "ws_id": "WS-01", "riego_id": 3}
            self.engine.publicar(TOPIC_EVENTOS_WS, evento)
            self.assertEqual(central.abrir_sobre(self.enviados[-1][1], TOPIC_EVENTOS_WS), evento)


if __name__ == "__main__":
    unittest.main()
