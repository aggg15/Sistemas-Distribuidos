"""Ciclo de riego completo: CENTRAL (gestor) y Engine unidos por un bus en memoria.

El bus sustituye a Kafka: cada mensaje publicado se entrega en el momento al
módulo que escucha ese topic. Así se prueba el recorrido sin broker.
"""

import socket
import tempfile
import threading
import time
import unittest

from common.base_datos import BaseDatos
from common.protocolo import Canal
from common.topics import (TOPIC_ESTADO_RED, TOPIC_EVENTOS_WS, TOPIC_NOTIFICACIONES,
                           TOPIC_ORDENES)
from gestor_riegos import GestorRiegos
from WM_Central import CentralTCP, RegistroConexiones, SesionMonitor

try:
    from WM_WS_E import EstacionSimulada
except ImportError:  # kafka-python no instalado
    EstacionSimulada = None


class Bus:
    def __init__(self):
        self.destinos = {}
        self.mensajes = []
        self.caidos = set()  # topics en los que "Kafka" falla

    def publicar(self, topic, mensaje, clave=None):
        if topic in self.caidos:
            return False
        self.mensajes.append((topic, mensaje))
        if topic in self.destinos:
            self.destinos[topic](mensaje)
        return True

    def de(self, topic):
        return [mensaje for t, mensaje in self.mensajes if t == topic]


def solicitud(ws_id="WS-01", duracion_s=3, fo_id="FO1", peticion_id="P1"):
    return {"tipo": "SOLICITUD", "peticion_id": peticion_id, "origen": "FO",
            "fo_id": fo_id, "ws_id": ws_id, "duracion_s": duracion_s}


@unittest.skipIf(EstacionSimulada is None, "Requiere kafka-python")
class PruebasCicloDeRiego(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.bd = BaseDatos(f"{temporal.name}/wm.db")
        self.bd.guardar_operario("FO1", "Ana")
        self.bd.registrar_estacion("WS-01", "Parque")
        self.bd.registrar_estacion("WS-02", "Jardín")
        self.registro = RegistroConexiones(self.bd)
        self.registro.registrar("WS-01", "Parque", sesion=object())
        self.registro.registrar("WS-02", "Jardín", sesion=object())

        self.ahora = 0.0
        self.bus = Bus()
        self.gestor = GestorRiegos(self.registro, self.bd, self.bus.publicar,
                                   reloj=lambda: self.ahora)
        self.engine = EstacionSimulada(self.bus.publicar, medir_caudal=lambda: 12.0)
        self.engine.responder_monitor("ID#WS-01")
        self.bus.destinos[TOPIC_ORDENES] = self.engine.procesar_orden
        self.bus.destinos[TOPIC_EVENTOS_WS] = self.gestor.procesar_evento

    def notificaciones(self):
        return [m["tipo"] for m in self.bus.de(TOPIC_NOTIFICACIONES)]

    def estado(self, ws_id="WS-01"):
        return self.registro.estado()[ws_id]["estado"]

    def test_riego_completo_solicitado_por_un_operario(self):
        self.gestor.procesar_peticion(solicitud(duracion_s=3))
        self.assertEqual(self.notificaciones(), ["PASO", "PASO", "PASO", "AUTORIZADO"])
        self.assertEqual(self.estado(), "REGANDO")
        for _ in range(3):
            self.engine.avanzar_segundo()
        self.assertEqual(self.notificaciones()[-4:],
                         ["TELEMETRIA", "TELEMETRIA", "TELEMETRIA", "RESUMEN"])
        resumen = self.bus.de(TOPIC_NOTIFICACIONES)[-1]
        self.assertEqual((resumen["motivo"], resumen["duracion_s"], resumen["peticion_id"]),
                         ("TIEMPO", 3, "P1"))
        self.assertAlmostEqual(resumen["volumen_l"], 0.6)
        self.assertEqual(self.estado(), "DISPONIBLE")
        riego = self.bd.listar_riegos()[0]
        self.assertEqual((riego["fo_id"], riego["origen"], riego["motivo_fin"]),
                         ("FO1", "FO", "TIEMPO"))
        self.assertIsNotNone(riego["inicio"])

    def test_telemetria_visible_en_central(self):
        self.gestor.procesar_peticion(solicitud(duracion_s=5))
        self.engine.avanzar_segundo()
        riego = self.registro.estado()["WS-01"]["riego"]
        self.assertEqual((riego["fo_id"], riego["segundos"]), ("FO1", 1))
        self.assertAlmostEqual(riego["volumen_l"], 0.2)

    def test_operario_no_registrado(self):
        self.gestor.procesar_peticion(solicitud(fo_id="FO9"))
        # El aviso se envía al operario aunque no esté registrado: así sabe por qué.
        self.assertEqual(self.notificaciones(), ["PASO", "DENEGADO"])
        self.assertEqual(self.bd.listar_riegos(), [])

    def test_estacion_no_disponible(self):
        self.registro.avisar_averia("WS-01", self.registro._estaciones["WS-01"].sesion, True)
        self.gestor.procesar_peticion(solicitud())
        self.assertIn("FUGA", self.bus.de(TOPIC_NOTIFICACIONES)[-1]["texto"])
        self.gestor.procesar_peticion(solicitud(ws_id="WS-99"))
        self.assertEqual(self.bus.de(TOPIC_NOTIFICACIONES)[-1]["texto"], "La estación no existe")
        self.assertEqual(self.bus.de(TOPIC_ORDENES), [])

    def test_no_dos_riegos_a_la_vez(self):
        self.gestor.procesar_peticion(solicitud(peticion_id="P1"))
        self.gestor.procesar_peticion(solicitud(peticion_id="P2"))
        denegado = self.bus.de(TOPIC_NOTIFICACIONES)[-1]
        self.assertEqual((denegado["tipo"], denegado["peticion_id"]), ("DENEGADO", "P2"))
        self.assertEqual(self.engine.riego.riego_id, 1)

    def test_averia_durante_el_riego(self):
        self.gestor.procesar_peticion(solicitud(duracion_s=10))
        self.engine.avanzar_segundo()
        self.gestor.interrumpir("WS-01", "FUGA")
        resumen = self.bus.de(TOPIC_NOTIFICACIONES)[-1]
        self.assertEqual((resumen["tipo"], resumen["motivo"]), ("RESUMEN", "FUGA"))
        self.assertIsNone(self.engine.riego)  # el Engine recibió PARAR
        self.assertEqual(self.bd.listar_riegos()[0]["motivo_fin"], "FUGA")
        # El RIEGO_FINALIZADO que manda el Engine al parar no genera otro resumen.
        self.assertEqual(self.notificaciones().count("RESUMEN"), 1)

    def test_engine_que_no_contesta(self):
        del self.bus.destinos[TOPIC_ORDENES]  # la orden se envía pero nadie la atiende
        self.gestor.procesar_peticion(solicitud())
        self.gestor.revisar_plazos()
        self.assertEqual(self.notificaciones()[-1], "PASO")  # aún dentro del plazo
        self.ahora += 6
        self.gestor.revisar_plazos()
        self.assertEqual(self.notificaciones()[-1], "DENEGADO")
        self.assertEqual(self.bus.de(TOPIC_ORDENES)[-1]["tipo"], "PARAR")
        self.assertEqual(self.bd.listar_riegos(), [])
        self.assertEqual(self.estado(), "DISPONIBLE")

    def test_engine_rechaza_el_riego(self):
        self.engine.simular_averia(True)  # CENTRAL aún no lo sabe
        self.gestor.procesar_peticion(solicitud())
        denegado = self.bus.de(TOPIC_NOTIFICACIONES)[-1]
        self.assertEqual(denegado["tipo"], "DENEGADO")
        self.assertIn("FUGA", denegado["texto"])
        self.assertEqual(self.bd.listar_riegos(), [])

    def test_kafka_caido_al_enviar_la_orden(self):
        self.bus.caidos.add(TOPIC_ORDENES)
        self.gestor.procesar_peticion(solicitud())
        self.assertEqual(self.notificaciones()[-1], "DENEGADO")
        self.assertEqual(self.estado(), "DISPONIBLE")

    def test_solicitud_caducada(self):
        self.gestor.procesar_peticion(solicitud(), antiguedad_s=60)
        self.assertEqual(self.notificaciones(), ["PASO", "DENEGADO"])

    def test_bloquear_todas_y_activar(self):
        self.gestor.procesar_peticion(solicitud())
        self.gestor.ordenar("BLOQUEAR")
        self.assertEqual(self.bus.de(TOPIC_NOTIFICACIONES)[-1]["motivo"], "BLOQUEO")
        self.assertEqual((self.estado("WS-01"), self.estado("WS-02")),
                         ("FUERA_SERVICIO", "FUERA_SERVICIO"))
        self.assertTrue(all(fila["bloqueada"] for fila in self.bd.listar_estaciones()))
        self.assertTrue(self.engine.bloqueada)
        self.gestor.ordenar("ACTIVAR", "WS-01")
        self.assertEqual((self.estado("WS-01"), self.estado("WS-02")),
                         ("DISPONIBLE", "FUERA_SERVICIO"))

    def test_riego_iniciado_desde_central(self):
        self.gestor.ordenar("INICIAR", "WS-01", duracion_s=2)
        self.assertEqual(self.estado(), "REGANDO")
        self.assertEqual(self.bus.de(TOPIC_NOTIFICACIONES), [])  # no hay operario
        self.assertEqual(self.bd.listar_riegos()[0]["origen"], "CENTRAL")

    def test_riego_manual_desde_la_estacion(self):
        self.gestor.procesar_peticion({"tipo": "SOLICITUD", "peticion_id": "WS-01-1",
                                       "origen": "WS", "ws_id": "WS-01", "duracion_s": 2})
        self.assertEqual(self.estado(), "REGANDO")
        self.assertEqual(self.bd.listar_riegos()[0]["origen"], "WS")

    def test_estado_de_la_red(self):
        self.gestor.procesar_peticion(solicitud())
        self.gestor.publicar_estado_red()
        red = self.bus.de(TOPIC_ESTADO_RED)[-1]["estaciones"]
        self.assertEqual([(e["ws_id"], e["estado"]) for e in red],
                         [("WS-01", "REGANDO"), ("WS-02", "DISPONIBLE")])

    def test_riego_denegado_desde_la_estacion_se_le_explica(self):
        self.registro.avisar_averia("WS-01", self.registro._estaciones["WS-01"].sesion, True)
        self.gestor.procesar_peticion({"tipo": "SOLICITUD", "peticion_id": "WS-01-1",
                                       "origen": "WS", "ws_id": "WS-01", "duracion_s": 2})
        aviso = self.bus.de(TOPIC_ORDENES)[-1]
        self.assertEqual((aviso["tipo"], aviso["ws_id"]), ("DENEGADO", "WS-01"))
        self.assertIn("FUGA", aviso["texto"])

    # --- Resiliencia ---------------------------------------------------------

    def test_central_reiniciada_recupera_el_riego_en_curso(self):
        self.gestor.procesar_peticion(solicitud(duracion_s=4))
        self.engine.avanzar_segundo()
        # Reinicio de CENTRAL: memoria vacía, misma BD. El Monitor vuelve a registrarse.
        self.registro = RegistroConexiones(self.bd)
        self.assertEqual(self.estado(), "DESCONECTADA")
        self.registro.registrar("WS-01", "Parque", sesion=object())
        gestor = GestorRiegos(self.registro, self.bd, self.bus.publicar)
        self.bus.destinos[TOPIC_EVENTOS_WS] = gestor.procesar_evento

        self.engine.avanzar_segundo()  # la telemetría del Engine lo hace reaparecer
        self.assertEqual(self.estado(), "REGANDO")
        self.assertEqual(self.registro.estado()["WS-01"]["riego"]["fo_id"], "FO1")
        for _ in range(2):
            self.engine.avanzar_segundo()
        self.assertEqual(self.bus.de(TOPIC_NOTIFICACIONES)[-1]["tipo"], "RESUMEN")
        self.assertEqual(self.bd.listar_riegos()[0]["motivo_fin"], "TIEMPO")
        self.assertEqual(self.estado(), "DISPONIBLE")

    def test_riego_terminado_con_central_caida_se_cierra_al_volver(self):
        self.gestor.procesar_peticion(solicitud(duracion_s=10))
        self.engine.avanzar_segundo()
        # CENTRAL reinicia y lo primero que lee de Kafka es el fin del riego.
        self.registro = RegistroConexiones(self.bd)
        gestor = GestorRiegos(self.registro, self.bd, self.bus.publicar)
        gestor.procesar_evento({"tipo": "RIEGO_FINALIZADO", "ws_id": "WS-01",
                                "riego_id": 1, "motivo": "MANUAL", "volumen_l": 0.2,
                                "duracion_s": 1})
        riego = self.bd.listar_riegos()[0]
        self.assertEqual((riego["motivo_fin"], riego["volumen_l"]), ("MANUAL", 0.2))
        resumen = self.bus.de(TOPIC_NOTIFICACIONES)[-1]
        self.assertEqual((resumen["tipo"], resumen["fo_id"]), ("RESUMEN", "FO1"))

    def test_engine_recuperado_envia_lo_que_rego(self):
        self.gestor.procesar_peticion(solicitud(duracion_s=10))
        self.engine.avanzar_segundo()
        del self.bus.destinos[TOPIC_ORDENES]  # el Engine se ha caído: no recibe PARAR
        self.gestor.interrumpir("WS-01", "FUGA")  # el Monitor avisó de la avería
        self.assertAlmostEqual(self.bd.listar_riegos()[0]["volumen_l"], 0.2)
        fin_central = self.bd.listar_riegos()[0]["fin"]

        self.gestor.procesar_evento({"tipo": "RIEGO_FINALIZADO", "ws_id": "WS-01",
                                     "riego_id": 1, "motivo": "FUGA", "volumen_l": 0.4,
                                     "duracion_s": 2, "recuperado": True})
        riego = self.bd.listar_riegos()[0]
        self.assertEqual((riego["volumen_l"], riego["duracion_s"]), (0.4, 2))
        self.assertEqual((riego["motivo_fin"], riego["fin"]), ("FUGA", fin_central))
        resumen = self.bus.de(TOPIC_NOTIFICACIONES)[-1]
        self.assertIn("Estado final enviado por la estación", resumen["texto"])
        self.assertEqual(self.notificaciones().count("RESUMEN"), 2)

    def test_telemetria_de_un_riego_ya_cerrado_no_lo_reabre(self):
        self.gestor.procesar_peticion(solicitud(duracion_s=10))
        self.gestor.ordenar("BLOQUEAR", "WS-01")
        self.gestor.ordenar("ACTIVAR", "WS-01")
        self.gestor.procesar_evento({"tipo": "TELEMETRIA", "ws_id": "WS-01", "riego_id": 1,
                                     "caudal_lpm": 12.0, "volumen_l": 0.2, "segundos": 1})
        self.assertEqual(self.estado(), "DISPONIBLE")

    # --- Alerta climática (Issue #15) ---------------------------------------

    def ordenes(self, tipo):
        return [m for m in self.bus.de(TOPIC_ORDENES) if m["tipo"] == tipo]

    def test_alerta_climatica_no_corta_el_riego_en_curso(self):
        self.gestor.procesar_peticion(solicitud(duracion_s=3))
        self.gestor.alerta_clima("WS-01", True, {"motivo": "HELADA", "temperatura": -1.5})
        self.assertEqual(self.estado(), "REGANDO", "el riego sigue")
        self.assertTrue(self.engine.suspendida_clima)
        for _ in range(3):
            self.engine.avanzar_segundo()
        self.assertEqual(self.bus.de(TOPIC_NOTIFICACIONES)[-1]["motivo"], "TIEMPO")
        self.assertEqual(self.estado(), "FUERA_SERVICIO")
        self.assertEqual(self.registro.estado()["WS-01"]["motivo_fuera_servicio"], "CLIMA")
        self.gestor.procesar_peticion(solicitud(peticion_id="P2"))
        denegado = self.bus.de(TOPIC_NOTIFICACIONES)[-1]
        self.assertEqual(denegado["tipo"], "DENEGADO")
        self.assertIn("Alerta climática", denegado["texto"])
        auditoria = self.bd.listar_auditoria(accion="ALERTA_CLIMA")
        self.assertEqual((len(auditoria), auditoria[0]["origen_tipo"]), (1, "WM_W"))

    def test_alerta_sin_riego_y_cancelacion(self):
        self.gestor.alerta_clima("WS-01", True, {"motivo": "HELADA"})
        self.assertEqual(self.estado(), "FUERA_SERVICIO")
        self.assertEqual(self.estado("WS-02"), "DISPONIBLE", "solo afecta a esa estación")
        # WM_W repite la alerta en cada lectura: no se reenvía la orden.
        self.gestor.alerta_clima("WS-01", True, {"motivo": "HELADA"})
        self.assertEqual(len(self.ordenes("PARADA_CLIMA")), 1)
        self.gestor.alerta_clima("WS-01", False)
        self.assertEqual(self.estado(), "DISPONIBLE")
        self.assertFalse(self.engine.suspendida_clima)
        self.assertEqual(len(self.ordenes("REANUDAR_CLIMA")), 1)
        self.assertEqual(len(self.bd.listar_auditoria(accion="ALERTA_CANCELADA")), 1)
        self.gestor.procesar_peticion(solicitud(duracion_s=1))
        self.assertEqual(self.estado(), "REGANDO", "se restaura sin reiniciar nada")

    def test_una_estacion_bloqueada_sigue_bloqueada_al_cancelar_la_alerta(self):
        self.gestor.ordenar("BLOQUEAR", "WS-01")
        self.gestor.alerta_clima("WS-01", True)
        self.gestor.alerta_clima("WS-01", False)
        self.assertEqual(self.estado(), "FUERA_SERVICIO")
        self.assertEqual(self.registro.estado()["WS-01"]["motivo_fuera_servicio"], "BLOQUEO")

    def test_la_alerta_sobrevive_a_un_reinicio_de_central(self):
        self.gestor.alerta_clima("WS-01", True, {"motivo": "CALOR"})
        registro = RegistroConexiones(self.bd)
        registro.registrar("WS-01", "Parque", sesion=object())
        datos = registro.estado()["WS-01"]
        self.assertEqual((datos["estado"], datos["alerta_detalle"]),
                         ("FUERA_SERVICIO", {"motivo": "CALOR"}))

    def test_el_engine_con_alerta_rechaza_riegos_nuevos(self):
        self.engine.procesar_orden({"tipo": "PARADA_CLIMA", "ws_id": "WS-01"})
        self.engine.procesar_orden({"tipo": "INICIAR_RIEGO", "ws_id": "WS-01",
                                    "riego_id": 99, "duracion_s": 3})
        rechazo = self.bus.de(TOPIC_EVENTOS_WS)[-1]
        self.assertEqual((rechazo["tipo"], rechazo["motivo"]), ("RIEGO_RECHAZADO", "CLIMA"))
        self.assertIn("alerta climática", self.engine.resumen())

    def test_alerta_de_una_estacion_que_no_existe(self):
        self.assertFalse(self.gestor.alerta_clima("WS-99", True))
        self.assertEqual(self.ordenes("PARADA_CLIMA"), [])

    def test_mensajes_raros_no_rompen_nada(self):
        self.gestor.procesar_peticion({"tipo": "OTRA"})
        self.gestor.procesar_peticion(solicitud(duracion_s="x"))
        self.gestor.procesar_evento({"tipo": "TELEMETRIA", "ws_id": "WS-01", "riego_id": 99})
        self.gestor.procesar_evento(None)
        self.assertEqual(self.estado(), "DISPONIBLE")


@unittest.skipIf(EstacionSimulada is None, "Requiere kafka-python")
class PruebasAveriaDesdeElMonitor(unittest.TestCase):
    """Un AVERIA que llega por el socket del Monitor corta el riego en curso."""

    def test_averia_por_socket_corta_el_riego(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        central = CentralTCP(timeout=1, ruta_bd=f"{temporal.name}/wm.db")
        central.bd.registrar_estacion("WS-01", "Parque")
        bus = Bus()
        central.gestor.publicar = bus.publicar
        engine = EstacionSimulada(bus.publicar, medir_caudal=lambda: 12.0)
        engine.responder_monitor("ID#WS-01")
        bus.destinos[TOPIC_ORDENES] = engine.procesar_orden
        bus.destinos[TOPIC_EVENTOS_WS] = central.gestor.procesar_evento

        cliente, servidor = socket.socketpair()
        self.addCleanup(cliente.close)
        hilo = threading.Thread(target=central.atender, args=(servidor, "prueba"))
        hilo.start()
        canal = Canal(cliente, timeout=1)
        canal.saludar()
        canal.peticion("REGISTRO#WS-01#Parque")

        central.gestor.ordenar("INICIAR", "WS-01", duracion_s=10)
        self.assertIsNotNone(engine.riego)
        self.assertEqual(canal.peticion("AVERIA#WS-01"), "OK")
        # CENTRAL corta el riego en otro hilo: se espera a que quede cerrado en la
        # BD y auditado (en Windows no se puede borrar la BD mientras se escribe).
        limite = time.monotonic() + 2
        while (not central.bd.listar_auditoria(accion="RIEGO_FINALIZADO")
               and time.monotonic() < limite):
            time.sleep(0.01)
        self.assertIsNone(engine.riego)
        self.assertEqual(central.registro.estado()["WS-01"]["estado"], "FUGA")
        self.assertEqual(central.bd.listar_riegos()[0]["motivo_fin"], "FUGA")

        canal.cerrar()
        hilo.join(timeout=2)


class PruebasCentralQueSeApaga(unittest.TestCase):
    """Si la sesión se cierra porque CENTRAL se apaga (docker stop, actualización
    en AWS), el riego en curso no se corta: la estación lo termina y CENTRAL lo
    recupera al volver (DISENO.md §10). Lo destapó el escenario REG-05 (#26)."""

    def test_solo_la_caida_del_monitor_corta_el_riego(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        central = CentralTCP(timeout=1, ruta_bd=f"{temporal.name}/wm.db")
        central.bd.registrar_estacion("WS-01", "Parque")
        cortes = []

        class GestorQueApunta:
            def interrumpir(self, ws_id, motivo):
                cortes.append((ws_id, motivo))

        for apagandose, esperado in ((False, [("WS-01", "DESCONEXION")]), (True, [])):
            with self.subTest(central_apagandose=apagandose):
                cortes.clear()
                parando = threading.Event()
                sesion = SesionMonitor(central.registro, GestorQueApunta(),
                                       central_parando=parando)
                self.assertEqual(sesion.procesar("REGISTRO#WS-01#Parque"), "OK#WS-01")
                if apagandose:
                    parando.set()
                sesion.cerrar()
                time.sleep(0.2)  # el corte se hace en otro hilo
                self.assertEqual(cortes, esperado)
                self.assertEqual(central.registro.estado()["WS-01"]["estado"], "DESCONECTADA")


if __name__ == "__main__":
    unittest.main()
