"""WM_Central: sesiones TCP de monitores, SQLite y ciclo de riego por Kafka."""

import argparse
from datetime import datetime, timezone
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import signal
import socket
import sqlite3
import ssl
import sys
import threading
import time

# Permite importar "common" (en la raíz del repositorio) se lance desde donde se lance.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common import consola  # noqa: E402
from common.auditoria import Auditoria  # noqa: E402
from common.base_datos import BaseDatos, RUTA_BD  # noqa: E402
from common.configuracion import campo_valido, entero_positivo, positivo, puerto  # noqa: E402
from common.protocolo import Canal, ConexionCerrada, ErrorProtocolo, NACK  # noqa: E402
from common.seguridad import (  # noqa: E402
    MensajeNoValido, cifrar, contexto_tls_servidor, descifrar, generar_clave,
    verificar_credencial)
from common.topics import TOPIC_EVENTOS_WS, TOPIC_ORDENES, TOPIC_PETICIONES  # noqa: E402
from gestor_riegos import GestorRiegos  # noqa: E402
from panel_remoto import crear_panel_remoto  # noqa: E402
from panel_web import RegistroEventos, crear_panel  # noqa: E402

LOG = logging.getLogger("WM_Central")

INTERVALO_ESTADO_RED_S = 2.0
# Certificado del canal TLS con los Monitores (scripts/generar_certificados.py).
RAIZ = Path(__file__).resolve().parent.parent
CERT_TLS = str(RAIZ / "certs" / "servidor.pem")
CLAVE_TLS = str(RAIZ / "certs" / "servidor.key")


# Cómo se explica cada motivo de FUERA_SERVICIO al operario y en los mensajes.
MOTIVOS_FUERA_SERVICIO = {"CLIMA": "Alerta climática", "BLOQUEO": "bloqueo manual",
                          "CLAVE_REVOCADA": "clave revocada"}


@dataclass
class Estacion:
    ubicacion: str
    sesion: object
    averia: bool = False
    bloqueada: bool = False
    ultima_conexion: str = ""
    riego: object = None  # RiegoEnCurso mientras está reservada o regando
    # Release 2: clave revocada desde CENTRAL (fuera de servicio hasta que el
    # Monitor se autentique de nuevo) y último problema de cifrado con la WS.
    revocada: bool = False
    incidencia: str = ""
    # Alerta de WM_W (Issue #15): persistente en la BD, como el bloqueo.
    alerta_clima: bool = False
    alerta_detalle: object = None

    def estado(self):
        # Prioridad fija del diseño (docs/DISENO.md, apartado 2). El clima va
        # detrás de REGANDO: el riego en curso termina con normalidad (p. 5).
        if self.sesion is None:
            return "DESCONECTADA"
        if self.averia:
            return "FUGA"
        if self.bloqueada or self.revocada:
            return "FUERA_SERVICIO"
        if self.riego is not None and self.riego.activo:
            return "REGANDO"
        if self.alerta_clima:
            return "FUERA_SERVICIO"
        return "DISPONIBLE"

    def motivo_fuera_servicio(self):
        """BLOQUEO, CLAVE_REVOCADA o CLIMA (puede haber varios: se da el primero)."""
        if self.bloqueada:
            return "BLOQUEO"
        if self.revocada:
            return "CLAVE_REVOCADA"
        if self.alerta_clima:
            return "CLIMA"
        return None


def _alerta_de(fila):
    """(activa, detalle) a partir de una fila de la BD."""
    if not fila.get("alerta_clima"):
        return False, None
    try:
        return True, json.loads(fila["alerta_detalle"]) if fila.get("alerta_detalle") else None
    except ValueError:
        return True, None


class RegistroConexiones:
    """Recupera datos duraderos; sesiones y salud se vuelven a conocer en cada arranque."""

    def __init__(self, bd):
        self.bd = bd
        self._estaciones = {
            fila["id"]: Estacion(fila["ubicacion"], None,
                                  bloqueada=bool(fila["bloqueada"]),
                                  ultima_conexion=fila["ultima_conexion"],
                                  **self._alerta(fila))
            for fila in bd.listar_estaciones()
        }
        self._lock = threading.Lock()

    def registrar(self, ws_id, ubicacion, sesion):
        """Autentica una estación. Devuelve None si se acepta o el motivo del rechazo."""
        with self._lock:
            anterior = self._estaciones.get(ws_id)
            if anterior is not None and anterior.sesion is not None:
                return "ID_EN_USO"
            # Solo se aceptan estaciones dadas de alta en la BD (gestionar_bd.py).
            # El OK se enviará únicamente después de confirmar la transacción.
            fila = self.bd.conectar_estacion(ws_id, ubicacion)
            if fila is None:
                return "WS_NO_REGISTRADA"
            self._estaciones[ws_id] = Estacion(
                ubicacion, sesion, bloqueada=bool(fila["bloqueada"]),
                ultima_conexion=fila["ultima_conexion"],
                # Si la desconexión anterior aún no ha cerrado su riego, se conserva
                # para que el hilo que lo está cerrando lo encuentre.
                riego=anterior.riego if anterior is not None else None,
                **self._alerta(fila),
            )
            return None

    def autenticar(self, ws_id, credencial, sesion, caducidad_s=None):
        """Autentica una estación con la credencial que le dio WM_Registry.

        Devuelve (motivo, clave, nueva): motivo es None si se acepta, y clave la
        clave simétrica de la estación. Es única por estación: se reutiliza la
        vigente (un Monitor que se reconecta sigue cifrando con la misma) y solo
        se crea una nueva si no hay (primera vez o tras revocarla).
        """
        fila = self.bd.obtener_estacion(ws_id, secretos=True)
        if fila is None:
            return "WS_NO_REGISTRADA", None, False
        if fila["estado_registro"] != "ALTA":
            return "WS_DADA_DE_BAJA", None, False
        # PBKDF2 es lento a propósito (~0,2 s): se comprueba fuera del lock para
        # no frenar al resto de estaciones.
        if not verificar_credencial(credencial, fila["credencial_hash"]):
            return "CREDENCIAL_INVALIDA", None, False
        if caducidad_s is not None and credencial_caducada(fila["fecha_alta"], caducidad_s):
            return "CREDENCIAL_CADUCADA", None, False
        with self._lock:
            anterior = self._estaciones.get(ws_id)
            if anterior is not None and anterior.sesion is not None:
                return "ID_EN_USO", None, False
            # Se vuelve a leer: la clave pudo revocarse mientras se verificaba.
            actual = self.bd.obtener_estacion(ws_id, secretos=True)
            clave = actual["clave_cifrado"] if actual is not None else None
            nueva = clave is None
            if nueva:
                clave = generar_clave()
                if not self.bd.guardar_clave(ws_id, clave):
                    return "WS_DADA_DE_BAJA", None, False
            fila = self.bd.conectar_estacion(ws_id, actual["ubicacion"])
            if fila is None:
                return "WS_DADA_DE_BAJA", None, False
            self._estaciones[ws_id] = Estacion(
                fila["ubicacion"], sesion, bloqueada=bool(fila["bloqueada"]),
                ultima_conexion=fila["ultima_conexion"],
                riego=anterior.riego if anterior is not None else None,
                **self._alerta(fila),
            )
            return None, clave, nueva

    @staticmethod
    def _alerta(fila):
        activa, detalle = _alerta_de(fila)
        return {"alerta_clima": activa, "alerta_detalle": detalle}

    def desconectar(self, ws_id, sesion):
        with self._lock:
            estacion = self._estaciones.get(ws_id)
            if estacion is not None and estacion.sesion is sesion:
                estacion.sesion = None

    def avisar_averia(self, ws_id, sesion, averia):
        with self._lock:
            estacion = self._estaciones[ws_id]
            if estacion.sesion is not sesion:
                raise ValueError("La sesión ya no pertenece a la estación")
            estacion.averia = averia

    def estado(self):
        with self._lock:
            resultado = {}
            for ws_id, e in self._estaciones.items():
                datos = {"ubicacion": e.ubicacion, "conectada": e.sesion is not None,
                         "averia": e.averia, "bloqueada": e.bloqueada,
                         "ultima_conexion": e.ultima_conexion, "estado": e.estado(),
                         "clave_revocada": e.revocada, "incidencia": e.incidencia,
                         "alerta_clima": e.alerta_clima, "alerta_detalle": e.alerta_detalle,
                         "motivo_fuera_servicio": (e.motivo_fuera_servicio()
                                                   if e.estado() == "FUERA_SERVICIO" else None)}
                if datos["estado"] == "REGANDO":
                    datos["riego"] = {"riego_id": e.riego.riego_id, "fo_id": e.riego.fo_id,
                                      "origen": e.riego.origen,
                                      "caudal_lpm": e.riego.caudal_lpm,
                                      "volumen_l": e.riego.volumen_l,
                                      "segundos": e.riego.segundos}
                resultado[ws_id] = datos
            return resultado

    def ids(self):
        with self._lock:
            return sorted(self._estaciones)

    # --- Reserva de la estación durante un riego ----------------------------

    def reservar(self, ws_id, riego):
        """Asigna el riego si la estación está DISPONIBLE. Devuelve el motivo si no."""
        with self._lock:
            estacion = self._estaciones.get(ws_id)
            if estacion is None:
                return "La estación no existe"
            if estacion.riego is not None:
                return "La estación ya tiene un riego en curso"
            estado = estacion.estado()
            if estado == "FUERA_SERVICIO":
                # Texto de la guía de corrección: «WS X no disponible. WS fuera de servicio.»
                motivo = MOTIVOS_FUERA_SERVICIO.get(estacion.motivo_fuera_servicio(), "")
                return f"{ws_id} no disponible. WS fuera de servicio" + (
                    f" ({motivo})." if motivo else ".")
            if estado != "DISPONIBLE":
                return f"{ws_id} no disponible ({estado})."
            estacion.riego = riego
            return None

    def liberar(self, ws_id, riego):
        """Quita ese riego concreto de la estación. Devuelve None si ya no estaba."""
        with self._lock:
            estacion = self._estaciones.get(ws_id)
            if estacion is None or estacion.riego is not riego:
                return None
            estacion.riego = None
            return riego

    def riego_de(self, ws_id):
        with self._lock:
            estacion = self._estaciones.get(ws_id)
            return estacion.riego if estacion is not None else None

    def bloquear(self, ws_id, bloqueada):
        with self._lock:
            estacion = self._estaciones.get(ws_id)
            if estacion is None:
                return False
            self.bd.guardar_bloqueo(ws_id, bloqueada)  # se conserva tras un reinicio
            estacion.bloqueada = bloqueada
            return True

    # --- Release 2: clave simétrica de cada estación -------------------------

    def clave_de(self, ws_id):
        """Clave vigente de la estación o None (sin autenticar, revocada o de baja).
        Se lee de la BD en cada mensaje: una revocación tiene efecto inmediato."""
        fila = self.bd.obtener_estacion(ws_id, secretos=True) if ws_id else None
        return fila["clave_cifrado"] if fila is not None else None

    def revocar(self, ws_id):
        """Borra la clave de la estación, que queda fuera de servicio hasta que su
        Monitor se autentique de nuevo desde el menú. False si no tenía clave."""
        with self._lock:
            estacion = self._estaciones.get(ws_id)
            if estacion is None or not self.bd.borrar_clave(ws_id):
                return False
            estacion.revocada = True
            return True

    def revocada(self, ws_id):
        with self._lock:
            estacion = self._estaciones.get(ws_id)
            return estacion is not None and estacion.revocada

    def marcar_incidencia(self, ws_id, texto):
        """Guarda (o borra, con texto vacío) el problema de cifrado de una WS.
        Devuelve True si ha cambiado: así se avisa una vez, no en cada mensaje."""
        with self._lock:
            estacion = self._estaciones.get(ws_id)
            if estacion is None or estacion.incidencia == texto:
                return False
            estacion.incidencia = texto
            return True

    # --- Release 2: alerta climática (Issue #15) -----------------------------

    def alerta_clima(self, ws_id, activa, detalle=None):
        """Activa o cancela la alerta y la guarda en la BD (sobrevive a un
        reinicio). Devuelve None si la estación no existe, o si la alerta se ha
        activado o cancelado ahora (True) o ya estaba así (False; WM_W la repite
        en cada lectura y solo se actualiza el detalle)."""
        with self._lock:
            estacion = self._estaciones.get(ws_id)
            detalle = detalle if activa else None
            if estacion is None:
                # Dada de alta en el Registry pero aún no conectada desde que
                # arrancó CENTRAL: se guarda en la BD y se cargará al conectar.
                fila = self.bd.obtener_estacion(ws_id)
                if fila is None:
                    return None
                anterior, detalle_anterior = _alerta_de(fila)
                if (anterior, detalle_anterior) != (activa, detalle):
                    self.bd.guardar_alerta_clima(ws_id, activa, detalle)
                return anterior != activa
            cambia = estacion.alerta_clima != activa
            if cambia or estacion.alerta_detalle != detalle:
                self.bd.guardar_alerta_clima(ws_id, activa, detalle)
                estacion.alerta_clima = activa
                estacion.alerta_detalle = detalle
            return cambia

    def motivo_fuera_servicio(self, ws_id):
        with self._lock:
            estacion = self._estaciones.get(ws_id)
            return estacion.motivo_fuera_servicio() if estacion is not None else None


def credencial_caducada(fecha_alta, caducidad_s, ahora=None):
    """True si la credencial se emitió hace más de caducidad_s segundos.

    La guía de corrección pide credenciales «caducables»: al caducar, el Monitor
    debe darse de baja y de alta de nuevo en WM_Registry para obtener otra.
    """
    if not fecha_alta:
        return False
    try:
        emitida = datetime.fromisoformat(fecha_alta)
    except ValueError:
        return True  # fecha ilegible: no se puede comprobar, se trata como caducada
    if emitida.tzinfo is None:
        emitida = emitida.replace(tzinfo=timezone.utc)
    ahora = ahora or datetime.now(timezone.utc)
    return (ahora - emitida).total_seconds() > caducidad_s


class SesionMonitor:
    def __init__(self, registro, gestor=None, ip=None, exigir_autenticacion=False,
                 caducidad_s=None, auditoria=None, central_parando=None):
        self.registro = registro
        self.gestor = gestor
        self.ip = ip
        # Event que CENTRAL activa al apagarse: entonces la sesión se cierra por
        # ella, no porque el Monitor haya caído (ver cerrar()).
        self.central_parando = central_parando
        # Release 2: solo AUTENTICAR con la credencial del Registry. Sin ello
        # (pruebas y --sin-seguridad) se admite también el REGISTRO de Release 1.
        self.exigir_autenticacion = exigir_autenticacion
        self.caducidad_s = caducidad_s
        self.auditoria = auditoria or Auditoria(registro.bd)
        self.ws_id = None

    def _auditar(self, accion, resultado, ws_id, detalle=None):
        # La IP es la del socket del Monitor (getpeername, decisión D9).
        self.auditoria.registrar(accion, resultado, "WS", ws_id, self.ip, **(detalle or {}))

    def _autenticar(self, ws_id, credencial):
        if not campo_valido(ws_id) or not credencial:
            return "KO#ID o credencial no validos"
        try:
            motivo, clave, nueva = self.registro.autenticar(ws_id, credencial, self,
                                                            self.caducidad_s)
        except sqlite3.Error:
            LOG.exception("No se pudo autenticar a %s", ws_id)
            return "KO#ERROR_BD"
        if motivo is not None:
            LOG.warning("Autenticación denegada: %s desde %s (%s)", ws_id, self.ip, motivo)
            self._auditar("AUTH_KO", "KO", ws_id, {"motivo": motivo})
            return f"KO#{motivo}"
        self.ws_id = ws_id
        LOG.info("Monitor autenticado: %s desde %s", ws_id, self.ip, extra={"color": "verde"})
        self._auditar("AUTH_OK", "OK", ws_id)
        if nueva:
            # La clave nunca se registra: solo que se ha emitido.
            self._auditar("CLAVE_EMITIDA", "OK", ws_id)
        self._auditar("WS_CONECTADA", "OK", ws_id)
        return f"OK#{ws_id}#{clave}"

    def _interrumpir_riego(self, motivo):
        # En otro hilo: publicar en Kafka puede tardar y este hilo debe
        # contestar al Monitor dentro de su plazo.
        if self.gestor is not None:
            threading.Thread(target=self.gestor.interrumpir, args=(self.ws_id, motivo),
                             daemon=True).start()

    def procesar(self, mensaje):
        campos = mensaje.split("#")
        operacion = campos[0]
        if self.ws_id is None:
            if operacion == "AUTENTICAR" and len(campos) == 3:
                return self._autenticar(*campos[1:])
            if self.exigir_autenticacion:
                if operacion == "REGISTRO":
                    LOG.warning("Registro sin credencial rechazado desde %s", self.ip)
                    self._auditar("AUTH_KO", "KO", campos[1] if len(campos) > 1 else None,
                                  {"motivo": "AUTENTICACION_REQUERIDA"})
                    return "KO#AUTENTICACION_REQUERIDA"
                return "KO#Primero debe enviar AUTENTICAR con ID y credencial"
            if operacion != "REGISTRO" or len(campos) != 3:
                return "KO#Primero debe enviar REGISTRO con ID y ubicacion"
            ws_id, ubicacion = campos[1:]
            if not campo_valido(ws_id) or not campo_valido(ubicacion):
                return "KO#ID o ubicacion no validos"
            try:
                rechazo = self.registro.registrar(ws_id, ubicacion, self)
            except sqlite3.Error:
                LOG.exception("No se pudo guardar el registro de %s", ws_id)
                return "KO#ERROR_BD"
            if rechazo is not None:
                LOG.warning("Registro denegado: %s | %s (%s)", ws_id, ubicacion, rechazo)
                return f"KO#{rechazo}"
            self.ws_id = ws_id
            LOG.info("Monitor conectado: %s | %s", ws_id, ubicacion, extra={"color": "verde"})
            self._auditar("WS_CONECTADA", "OK", ws_id, {"modo": "REGISTRO_R1"})
            return f"OK#{ws_id}"

        if len(campos) != 2 or campos[1] != self.ws_id:
            return "KO#La peticion debe contener el ID de esta sesion"
        if operacion == "PING" and self.registro.revocada(self.ws_id):
            # La sesión sigue abierta (la WS se ve FUERA DE SERVICIO), pero el
            # Monitor debe volver a autenticarse desde su menú para tener clave.
            return "KO#CLAVE_REVOCADA"
        if operacion == "PING":
            LOG.debug("PING de %s", self.ws_id)
            return "OK"
        if operacion in ("AVERIA", "RESUELTA"):
            self.registro.avisar_averia(self.ws_id, self, operacion == "AVERIA")
            LOG.info("%s: %s", self.ws_id, operacion,
                     extra={"color": "rojo" if operacion == "AVERIA" else "verde"})
            self._auditar("FUGA" if operacion == "AVERIA" else "FUGA_RESUELTA", "OK", self.ws_id)
            if operacion == "AVERIA":
                self._interrumpir_riego("FUGA")
            return "OK"
        return "KO#Operacion desconocida"

    def cerrar(self):
        if self.ws_id is not None:
            self.registro.desconectar(self.ws_id, self)
            LOG.info("Monitor desconectado: %s", self.ws_id, extra={"color": "amarillo"})
            self._auditar("WS_DESCONECTADA", "OK", self.ws_id)
            if self.central_parando is not None and self.central_parando.is_set():
                # Es CENTRAL la que se apaga (docker stop, actualización en AWS):
                # la estación termina su riego por su cuenta y, al volver, CENTRAL
                # lo recupera de la BD (DISENO.md §10). No se corta.
                return
            self._interrumpir_riego("DESCONEXION")


class CentralTCP:
    def __init__(self, host="0.0.0.0", puerto_escucha=9999, timeout=6.0,
                 max_conexiones=64, ruta_bd=RUTA_BD, servidor_kafka=None,
                 puerto_http=None, contexto_tls=None, exigir_autenticacion=False,
                 caducidad_credencial_s=None):
        self.host = host
        # Con contexto TLS, todo el protocolo con los Monitores viaja cifrado
        # (ARCHITECTURE.md D2). Sin él, sockets en claro como en Release 1.
        self.contexto_tls = contexto_tls
        # Release 2: los Monitores se autentican con la credencial del Registry.
        # False solo en pruebas y con --sin-seguridad (REGISTRO de Release 1).
        self.exigir_autenticacion = exigir_autenticacion
        self.caducidad_credencial_s = caducidad_credencial_s
        self.puerto = puerto_escucha
        self.puerto_http = puerto_http
        self.timeout = timeout
        self.max_conexiones = max_conexiones
        self.servidor_kafka = servidor_kafka
        self.productor = None
        self.bd = BaseDatos(ruta_bd)
        # data/auditoria.jsonl junto a la BD: una línea JSON por evento (#14).
        self.auditoria = Auditoria(self.bd, Path(ruta_bd).parent / "auditoria.jsonl")
        self.registro = RegistroConexiones(self.bd)
        self.gestor = GestorRiegos(self.registro, self.bd, self.publicar,
                                   auditoria=self.auditoria)
        LOG.info("SQLite: %s | %s operarios", self.bd.ruta, len(self.bd.listar_operarios()))
        for ws_id, estado in self.registro.estado().items():
            LOG.info("Estación recuperada: %s | %s | DESCONECTADA", ws_id, estado["ubicacion"])
        self.parada = threading.Event()
        self.lista = threading.Event()
        self._lock = threading.Lock()
        self._conexiones = {}

    # --- Kafka --------------------------------------------------------------

    def publicar(self, topic, mensaje, clave):
        """Devuelve True solo si Kafka confirma la entrega.

        Las órdenes para una estación con clave viajan cifradas (ARCHITECTURE.md
        §3.4): {"ws_id", "cifrado": token AES-256-GCM con el mensaje de Release 1}.
        """
        if self.productor is None:
            LOG.warning("Kafka no disponible: no se ha enviado %s", mensaje.get("tipo"))
            return False
        if topic == TOPIC_ORDENES:
            ws_id = mensaje.get("ws_id")
            clave_ws = self.registro.clave_de(ws_id)
            if clave_ws is not None:
                mensaje = {"ws_id": ws_id, "cifrado": cifrar(clave_ws, mensaje)}
            elif self.exigir_autenticacion:
                LOG.warning("WS %s no disponible: sin clave de cifrado, no se envía %s",
                            ws_id, mensaje.get("tipo"))
                return False
        from kafka.errors import KafkaError
        from common.kafka_utils import enviar
        try:
            enviar(self.productor, topic, mensaje, clave=clave)
            return True
        except (KafkaError, OSError) as error:
            LOG.warning("No se pudo enviar %s a Kafka: %s", mensaje.get("tipo"), error)
            return False

    def escuchar_kafka(self):
        # Importación aquí: sin --kafka, CENTRAL funciona sin tener kafka-python.
        from kafka.errors import KafkaError
        from common.kafka_utils import crear_consumidor, crear_productor
        auditado = False  # el error de Kafka se audita al empezar, no en cada reintento
        while not self.parada.is_set():
            try:
                if self.productor is None:
                    self.productor = crear_productor(self.servidor_kafka)
                consumidor = crear_consumidor(self.servidor_kafka,
                                              [TOPIC_PETICIONES, TOPIC_EVENTOS_WS], "central",
                                              confirmacion_manual=True)
            except (KafkaError, OSError) as error:
                LOG.warning("Kafka no disponible (%s). Reintento en 2 s", error)
                if not auditado:
                    self.auditoria.registrar("ERROR", "KO", "CENTRAL", componente="KAFKA",
                                             broker=self.servidor_kafka, error=str(error))
                    auditado = True
                self.parada.wait(2)
                continue
            auditado = False
            LOG.info("Conectado a Kafka en %s", self.servidor_kafka, extra={"color": "verde"})
            try:
                while not self.parada.is_set():
                    lotes = consumidor.poll(timeout_ms=500)
                    for registros in lotes.values():
                        for registro in registros:
                            self._procesar_registro_kafka(registro)
                    if lotes:
                        # Se marca como leído solo lo ya procesado: si CENTRAL
                        # cae antes, al volver se relee (no se pierde nada).
                        consumidor.commit()
            except (KafkaError, OSError, ValueError) as error:
                LOG.warning("Error leyendo de Kafka: %s", error)
                self.auditoria.registrar("ERROR", "KO", "CENTRAL", componente="KAFKA",
                                         broker=self.servidor_kafka, error=str(error))
                auditado = True
            finally:
                consumidor.close()

    def _rechazar_mensaje(self, ws_id, motivo):
        if self.registro.marcar_incidencia(ws_id, "Mensajes no comprensibles"):
            # Se avisa y se audita al empezar el problema, no en cada mensaje.
            LOG.error("Imposible conectar con WS %s. Mensajes no comprensibles (%s)",
                      ws_id, motivo, extra={"color": "rojo"})
            self.auditoria.registrar("MENSAJE_RECHAZADO", "KO", "WS", ws_id, motivo=motivo)

    def abrir_sobre(self, valor, topic):
        """Mensaje en claro listo para el gestor, o None si se rechaza.

        Regla: si la estación tiene clave, todo lo que envía debe ir cifrado con
        ella. Las solicitudes del FO van en claro (enunciado, p. 5).
        """
        if not isinstance(valor, dict):
            return valor
        ws_id = valor.get("ws_id")
        clave_ws = self.registro.clave_de(ws_id) if isinstance(ws_id, str) else None
        if "cifrado" in valor:
            if clave_ws is None:
                if self.registro.revocada(ws_id):
                    # Esperado: el Engine aún cifra con la clave vieja hasta que su
                    # Monitor le avisa (siguiente PING). No es una incidencia.
                    LOG.debug("Mensaje de %s con una clave ya revocada: se descarta", ws_id)
                else:
                    self._rechazar_mensaje(ws_id, "SIN_CLAVE")
                return None
            try:
                mensaje = descifrar(clave_ws, valor["cifrado"])
            except MensajeNoValido:
                self._rechazar_mensaje(ws_id, "NO_DESCIFRA")
                return None
            if mensaje.get("ws_id") != ws_id:
                self._rechazar_mensaje(ws_id, "WS_NO_COINCIDE")
                return None
            if self.registro.marcar_incidencia(ws_id, ""):
                LOG.info("Comunicación con WS %s restablecida", ws_id, extra={"color": "verde"})
            return mensaje
        de_la_ws = topic == TOPIC_EVENTOS_WS or valor.get("origen") == "WS"
        if de_la_ws and clave_ws is not None:
            self._rechazar_mensaje(ws_id, "EN_CLARO")
            return None
        return valor

    def _procesar_registro_kafka(self, registro):
        try:
            valor = self.abrir_sobre(registro.value, registro.topic)
            if valor is None:
                return
            if registro.topic == TOPIC_PETICIONES:
                # registro.timestamp: milisegundos desde 1970 en que Kafka lo
                # guardó (hora del broker, ver CONFIG_TOPICS en kafka_utils).
                antiguedad_s = time.time() - registro.timestamp / 1000
                self.gestor.procesar_peticion(valor, antiguedad_s)
            else:
                self.gestor.procesar_evento(valor)
        except (sqlite3.Error, ValueError, TypeError, AttributeError) as error:
            # Un mensaje mal formado no debe parar la lectura de los demás.
            LOG.exception("Error procesando un mensaje de %s", registro.topic)
            self.auditoria.registrar("ERROR", "KO", "CENTRAL", componente="KAFKA_MENSAJE",
                                     topic=registro.topic, error=f"{type(error).__name__}: {error}")

    def tareas_periodicas(self):
        siguiente_estado = 0.0
        while not self.parada.wait(0.5):
            self.gestor.revisar_plazos()
            self.gestor.auditar_cambios_estado()
            # Sin productor no hay a dónde enviarlo: se evita un aviso cada 2 s.
            if self.productor is not None and time.monotonic() >= siguiente_estado:
                self.gestor.publicar_estado_red()
                siguiente_estado = time.monotonic() + INTERVALO_ESTADO_RED_S

    # --- Sockets de los Monitores -------------------------------------------

    def _cifrar(self, conexion, direccion):
        """Handshake TLS como servidor. Devuelve el socket cifrado o None si falla.

        Se hace en el hilo de la conexión, no en el bucle de accept: un cliente
        lento o que no hable TLS no bloquea a los demás.
        """
        conexion.settimeout(self.timeout)
        try:
            segura = self.contexto_tls.wrap_socket(conexion, server_side=True)
        except (ssl.SSLError, OSError) as error:
            LOG.warning("Handshake TLS fallido con %s: %s", direccion, error)
            self._auditar_tls_fallido(direccion, error)
            conexion.close()
            with self._lock:
                self._conexiones.pop(conexion, None)
            return None
        with self._lock:
            # wrap_socket deja inservible el socket original: se registra el nuevo
            # para que servir() pueda desbloquearlo al parar.
            self._conexiones[segura] = self._conexiones.pop(conexion, None)
        LOG.debug("TLS con %s: %s %s", direccion, segura.version(), segura.cipher()[0])
        return segura

    def _auditar_tls_fallido(self, direccion, error):
        self.auditoria.registrar("AUTH_KO", "KO", "WS", ip=str(direccion[0]),
                                 motivo="HANDSHAKE_TLS", error=str(error)[:200])

    def atender(self, conexion, direccion):
        if self.contexto_tls is not None:
            conexion = self._cifrar(conexion, direccion)
            if conexion is None:
                return
        # La IP de la WS sale del socket (getpeername) y va a la auditoría (D9).
        sesion = SesionMonitor(self.registro, self.gestor, ip=str(direccion[0]),
                               exigir_autenticacion=self.exigir_autenticacion,
                               caducidad_s=self.caducidad_credencial_s,
                               auditoria=self.auditoria, central_parando=self.parada)
        canal = Canal(conexion, timeout=self.timeout)
        with conexion:
            try:
                canal.esperar_saludo()
                while not self.parada.is_set():
                    canal.responder(sesion.procesar)
                    if sesion.ws_id is None:
                        break  # Registro rechazado: respuesta KO y cierre.
            except ConexionCerrada:
                LOG.info("Cierre ordenado desde %s", direccion)
            except TimeoutError:
                LOG.warning("Tiempo de espera agotado: %s", direccion)
            except (OSError, ErrorProtocolo, ValueError) as error:
                if not self.parada.is_set():
                    LOG.warning("Conexión interrumpida %s: %s", direccion, error)
            finally:
                sesion.cerrar()
                canal.cerrar()
                with self._lock:
                    self._conexiones.pop(conexion, None)

    def detener(self):
        # La espera de accept está acotada. Los sockets los cierra su hilo.
        self.parada.set()

    def arrancar_panel(self):
        """Panel web en su propio hilo. Devuelve el servidor para poder pararlo."""
        eventos = RegistroEventos()
        LOG.addHandler(eventos)
        panel = crear_panel(self, eventos, puerto=self.puerto_http)
        threading.Thread(target=panel.serve_forever, daemon=True).start()
        LOG.info("Panel web en http://localhost:%s", panel.server_address[1])
        if not os.getenv("WM_W_TOKEN"):
            LOG.warning("Sin WM_W_TOKEN: las rutas de WM_W de API_Central responderán 503")
        if not os.getenv("WM_API_TOKEN"):
            LOG.warning("Sin WM_API_TOKEN: las operaciones de control de API_Central "
                        "responderán 503 (el panel web sigue funcionando)")
        return panel, eventos

    def servir(self):
        familia = socket.AF_INET6 if ":" in self.host else socket.AF_INET
        panel = eventos = None
        if self.puerto_http:
            panel, eventos = self.arrancar_panel()
        try:
            with socket.socket(familia, socket.SOCK_STREAM) as servidor:
                servidor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                servidor.bind((self.host, self.puerto))
                servidor.listen()
                servidor.settimeout(0.25)
                self.puerto = servidor.getsockname()[1]
                LOG.info("TCP escuchando en %s:%s (%s)", self.host, self.puerto,
                         "TLS" if self.contexto_tls is not None else "SIN cifrar")
                if self.servidor_kafka:
                    for objetivo in (self.escuchar_kafka, self.tareas_periodicas):
                        threading.Thread(target=objetivo, daemon=True).start()
                else:
                    LOG.warning("Sin Kafka: solo se atienden los Monitores")
                self.lista.set()
                while not self.parada.is_set():
                    try:
                        conexion, direccion = servidor.accept()
                    except socket.timeout:
                        # socket.timeout y no TimeoutError: en Python 3.9 son distintos.
                        continue
                    with self._lock:
                        lleno = len(self._conexiones) >= self.max_conexiones
                        if not lleno:
                            hilo = threading.Thread(target=self.atender,
                                                    args=(conexion, direccion))
                            self._conexiones[conexion] = hilo
                    if lleno and self.contexto_tls is not None:
                        # Sin handshake no se le puede mandar nada: se cierra.
                        LOG.warning("Límite de conexiones alcanzado: %s", direccion)
                        conexion.close()
                    elif lleno:
                        LOG.warning("Límite de conexiones alcanzado: %s", direccion)
                        with conexion:
                            conexion.settimeout(self.timeout)
                            try:
                                conexion.sendall(NACK)
                            except OSError:
                                pass
                    else:
                        hilo.start()
        finally:
            self.parada.set()
            with self._lock:
                pendientes = list(self._conexiones.items())
            for conexion, _ in pendientes:
                try:
                    # Desbloquea recv conservando la escritura para enviar EOT.
                    # Se llama al shutdown de socket.socket: el de SSLSocket
                    # desactivaría el cifrado y el EOT saldría en claro.
                    socket.socket.shutdown(conexion, socket.SHUT_RD)
                except OSError:
                    pass
            for _, hilo in pendientes:
                hilo.join()
            if panel is not None:
                panel.shutdown()
                panel.server_close()
                LOG.removeHandler(eventos)
            LOG.info("Central detenida")


def servir_panel_remoto(parser, url_central, puerto_http):
    consola.escribir(f"WM_Central · solo panel web en el puerto {puerto_http}, "
                     f"datos de {url_central}", "negrita")
    try:
        servidor = crear_panel_remoto(url_central, puerto=puerto_http)
    except OSError as error:
        parser.exit(1, f"No se pudo abrir el panel: {error}\n")
    # ECS para el contenedor con SIGTERM: se sale de serve_forever sin traza.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        servidor.server_close()


def cargar_tls(parser, args):
    """Contexto TLS de CENTRAL, o None solo con --sin-tls.

    En Release 2 el canal con los Monitores va siempre cifrado: si faltan el
    certificado o la clave, CENTRAL no arranca en lugar de caer a texto en claro.
    """
    if args.sin_tls:
        LOG.warning("TLS desactivado (--sin-tls): los Monitores hablarán en claro")
        return None
    cert = args.cert or CERT_TLS
    # Como en el ejemplo de la asignatura, certificado y clave pueden ir en un mismo PEM.
    clave = args.key or (args.cert if args.cert else CLAVE_TLS)
    if not (Path(cert).is_file() and Path(clave).is_file()):
        parser.exit(1, f"Faltan el certificado o la clave TLS ({cert}, {clave}).\n"
                       "Genéralos con: python scripts/generar_certificados.py IP_PUBLICA\n"
                       "o arranca sin cifrado (solo pruebas) con --sin-tls\n")
    try:
        contexto = contexto_tls_servidor(cert, clave)
    except (ssl.SSLError, OSError) as error:
        parser.exit(1, f"Certificado TLS no válido ({cert}): {error}\n")
    LOG.info("TLS activo con los Monitores (certificado %s)", cert)
    return contexto


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("puerto", nargs="?", type=puerto,
                        default=os.getenv("WM_SOCKET_PORT", os.getenv("PORT", "9999")))
    parser.add_argument("kafka", nargs="?", default=os.getenv("WM_KAFKA_SERVER"),
                        help="ip:puerto del broker de Kafka. Sin él no hay ciclo de riego")
    parser.add_argument("--host", default=os.getenv("WM_SOCKET_HOST", "0.0.0.0"))
    parser.add_argument("--timeout", type=positivo,
                        default=os.getenv("WM_SOCKET_TIMEOUT", "6"))
    parser.add_argument("--max-conexiones", type=entero_positivo,
                        default=os.getenv("WM_MAX_CONEXIONES", "64"))
    parser.add_argument("--db", default=os.getenv("WM_DB_PATH", RUTA_BD),
                        help="Ruta del fichero SQLite (por defecto data/wm.db)")
    parser.add_argument("--http", type=int, default=os.getenv("WM_HTTP_PORT", "8080"),
                        help="Puerto del panel web (0 para no abrirlo)")
    parser.add_argument("--remota", default=os.getenv("WM_CENTRAL_REMOTA"),
                        help="URL del panel de una CENTRAL en otra máquina "
                             "(http://IP:8080): solo se sirve su panel (ECS)")
    parser.add_argument("--cert", default=os.getenv("WM_TLS_CERT"),
                        help="Certificado TLS para los Monitores (por defecto certs/servidor.pem)")
    parser.add_argument("--key", default=os.getenv("WM_TLS_KEY"),
                        help="Clave privada del certificado (por defecto certs/servidor.key). "
                             "Puede ser el mismo fichero que --cert si contiene ambos")
    parser.add_argument("--sin-tls", action="store_true",
                        default=os.getenv("WM_SIN_TLS", "") == "1",
                        help="Sockets en claro, como en Release 1 (solo pruebas)")
    parser.add_argument("--sin-seguridad", action="store_true",
                        default=os.getenv("WM_SIN_SEGURIDAD", "") == "1",
                        help="Admitir el REGISTRO sin credencial de Release 1 (solo pruebas)")
    parser.add_argument("--caducidad-credencial", type=positivo,
                        default=os.getenv("WM_CADUCIDAD_CREDENCIAL_H", "24"),
                        help="Horas de validez de la credencial del Registry (por defecto 24)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    consola.configurar(logging.DEBUG if args.verbose else logging.INFO)
    if args.remota:
        servir_panel_remoto(parser, args.remota, args.http)
        return
    contexto_tls = cargar_tls(parser, args)
    consola.escribir(f"WM_Central · sockets en el puerto {args.puerto}, "
                     f"Kafka en {args.kafka or '(sin Kafka)'}", "negrita")
    try:
        central = CentralTCP(args.host, args.puerto, args.timeout, args.max_conexiones,
                             args.db, args.kafka, args.http, contexto_tls,
                             exigir_autenticacion=not args.sin_seguridad,
                             caducidad_credencial_s=args.caducidad_credencial * 3600)
        if args.sin_seguridad:
            LOG.warning("Seguridad desactivada (--sin-seguridad): se admite el REGISTRO "
                        "sin credencial de Release 1")
        for senal in (signal.SIGINT, signal.SIGTERM):
            signal.signal(senal, lambda *_: central.detener())
        central.servir()
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"Error en la central: {error}\n")


if __name__ == "__main__":
    main()
