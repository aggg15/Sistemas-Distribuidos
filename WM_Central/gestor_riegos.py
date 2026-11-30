"""Ciclo de riego de CENTRAL: autorizar, seguir y cerrar cada riego.

No usa Kafka directamente: recibe los mensajes ya decodificados y publica con
la función publicar(topic, mensaje, clave) -> bool. Así se prueba sin broker.

Recorrido (docs/DISENO.md, apartado 4):
  SOLICITUD → validar → reservar la WS → INICIAR_RIEGO al Engine
  RIEGO_INICIADO → AUTORIZADO al FO → TELEMETRIA cada segundo
  RIEGO_FINALIZADO → RESUMEN al FO y fila cerrada en la BD
"""

from dataclasses import dataclass
import ipaddress
import itertools
import logging
import sqlite3
import threading
import time

from common.auditoria import Auditoria
from common.topics import TOPIC_ESTADO_RED, TOPIC_NOTIFICACIONES, TOPIC_ORDENES

LOG = logging.getLogger("WM_Central")
# Color en la consola de CENTRAL (common/consola.py) de cada paso del riego.
COLOR_AVISO = {"AUTORIZADO": "verde", "RESUMEN": "cian"}

PLAZO_AUTORIZACION_S = 5.0   # tiempo que se espera a que el Engine abra la válvula
CADUCIDAD_SOLICITUD_S = 30.0  # solicitudes más antiguas no se atienden
MOTIVOS_FIN = ("TIEMPO", "MANUAL", "FUGA", "BLOQUEO", "DESCONEXION")
ORIGENES = ("FO", "WS", "CENTRAL")


@dataclass
class RiegoEnCurso:
    ws_id: str
    origen: str
    fo_id: object        # None si no lo pidió un operario
    peticion_id: object
    duracion_s: int
    limite: float        # hasta cuándo se espera RIEGO_INICIADO
    riego_id: int = 0
    activo: bool = False  # False: reservado, esperando al Engine
    caudal_lpm: float = 0.0
    volumen_l: float = 0.0
    segundos: int = 0
    ip: object = None     # IP que declara el FO en su solicitud (auditoría, D9)


def ip_declarada(valor):
    """La IP que el FO pone en su SOLICITUD si es una IP válida; si no, None.
    Es «declarada»: el FO habla por Kafka y CENTRAL no puede comprobarla."""
    try:
        return str(ipaddress.ip_address(valor)) if isinstance(valor, str) else None
    except ValueError:
        return None


class GestorRiegos:
    """Las decisiones se toman de una en una (RLock): una solicitud, un evento
    del Engine o una avería nunca se procesan a la vez para la misma estación."""

    def __init__(self, registro, bd, publicar, reloj=time.monotonic, auditoria=None):
        self.registro = registro
        self.bd = bd
        # Sin auditoría propia (pruebas), solo la tabla de la BD, sin JSONL.
        self.auditoria = auditoria or Auditoria(bd)
        self.publicar = publicar
        self.reloj = reloj
        self._lock = threading.RLock()
        self._peticiones_central = itertools.count(1)

    # --- Auditoría (Issue #18) ----------------------------------------------

    @staticmethod
    def _quien(datos):
        """(origen_tipo, origen_id) de una solicitud: el operario, la WS o CENTRAL."""
        if datos.get("origen") == "FO":
            return "FO", datos.get("fo_id")
        if datos.get("origen") == "WS":
            return "WS", datos.get("ws_id")
        return "CENTRAL", None

    def _auditar_riego(self, accion, resultado, datos, **detalle):
        origen_tipo, origen_id = self._quien(datos)
        if datos.get("ip"):
            detalle["ip_declarada"] = True
        self.auditoria.registrar(accion, resultado, origen_tipo, origen_id, datos.get("ip"),
                                 ws_id=datos.get("ws_id"), peticion_id=datos.get("peticion_id"),
                                 **detalle)

    def auditar_cambios_estado(self):
        """WS_CAMBIO_ESTADO cada vez que una estación pasa de un estado a otro.
        Se llama cada medio segundo (tareas_periodicas)."""
        actuales = {ws_id: datos["estado"] for ws_id, datos in self.registro.estado().items()}
        anteriores = getattr(self, "_estados", None)
        self._estados = actuales
        if anteriores is None:
            return  # primera vuelta: estado de partida, no un cambio
        for ws_id, estado in sorted(actuales.items()):
            if anteriores.get(ws_id) not in (None, estado):
                self.auditoria.registrar("WS_CAMBIO_ESTADO", "OK", "CENTRAL", ws_id,
                                         de=anteriores[ws_id], a=estado)

    # --- Avisos -------------------------------------------------------------

    def _avisar(self, riego_o_datos, tipo, texto, **extra):
        """Muestra el paso en CENTRAL y, si lo pidió un operario, se lo envía."""
        datos = riego_o_datos
        if isinstance(riego_o_datos, RiegoEnCurso):
            datos = {"fo_id": datos.fo_id, "peticion_id": datos.peticion_id,
                     "ws_id": datos.ws_id, "origen": datos.origen, "ip": datos.ip}
        if tipo == "DENEGADO":
            self._auditar_riego("RIEGO_DENEGADO", "KO", datos, motivo=texto)
        nivel = logging.WARNING if tipo == "DENEGADO" else logging.INFO
        if tipo != "TELEMETRIA":
            LOG.log(nivel, "[%s] %s: %s", datos["ws_id"], tipo, texto,
                    extra={"color": COLOR_AVISO.get(tipo)})
        if datos.get("fo_id") is None:
            if tipo == "DENEGADO" and datos.get("origen") == "WS":
                # Riego pedido desde el menú de la estación: se le explica el motivo.
                self.publicar(TOPIC_ORDENES, {"tipo": "DENEGADO", "ws_id": datos["ws_id"],
                                              "texto": texto}, datos["ws_id"])
            return
        self.publicar(TOPIC_NOTIFICACIONES, {
            "tipo": tipo, "fo_id": datos["fo_id"], "peticion_id": datos["peticion_id"],
            "ws_id": datos["ws_id"], "texto": texto, **extra,
        }, datos["fo_id"])

    # --- Solicitudes (FO, menú de la WS o CENTRAL) ---------------------------

    def procesar_peticion(self, peticion, antiguedad_s=0.0):
        if not isinstance(peticion, dict) or peticion.get("tipo") != "SOLICITUD":
            LOG.warning("Petición ignorada: %s", peticion)
            return None
        origen = peticion.get("origen")
        if origen not in ORIGENES:
            LOG.warning("Petición con origen desconocido: %s", peticion)
            return None
        datos = {"fo_id": peticion.get("fo_id") if origen == "FO" else None,
                 "peticion_id": peticion.get("peticion_id"),
                 "ws_id": peticion.get("ws_id"), "origen": origen,
                 "ip": ip_declarada(peticion.get("ip")) if origen == "FO" else None}
        self._avisar(datos, "PASO", f"Solicitud de riego recibida (origen {origen})")
        self._auditar_riego("RIEGO_SOLICITADO", "OK", datos,
                            duracion_s=peticion.get("duracion_s"))

        if antiguedad_s > CADUCIDAD_SOLICITUD_S:
            # Llegó mientras CENTRAL estaba caída: ya no tiene sentido regar.
            self._avisar(datos, "DENEGADO", "Solicitud caducada")
            return None
        if origen == "FO" and not (datos["fo_id"] and self.bd.operario_existe(datos["fo_id"])):
            self._avisar(datos, "DENEGADO", "Operario no registrado en CENTRAL")
            return None
        try:
            duracion_s = int(peticion["duracion_s"])
            if duracion_s <= 0:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            self._avisar(datos, "DENEGADO", "Duración no válida")
            return None
        return self.iniciar(datos["ws_id"], duracion_s, origen, datos["fo_id"],
                            datos["peticion_id"], ip=datos["ip"])

    def iniciar(self, ws_id, duracion_s, origen="CENTRAL", fo_id=None, peticion_id=None,
                ip=None):
        if peticion_id is None:
            peticion_id = f"CENTRAL-{next(self._peticiones_central)}"
        riego = RiegoEnCurso(ws_id, origen, fo_id, peticion_id, duracion_s,
                             limite=self.reloj() + PLAZO_AUTORIZACION_S, ip=ip)
        with self._lock:
            self._avisar(riego, "PASO", "Comprobando disponibilidad de la estación")
            motivo = self.registro.reservar(ws_id, riego)
            if motivo is not None:
                self._avisar(riego, "DENEGADO", motivo)
                return None
            try:
                riego.riego_id = self.bd.crear_riego(ws_id, fo_id, origen)
            except sqlite3.Error as error:
                LOG.exception("No se pudo guardar el riego")
                self.auditoria.registrar("ERROR", "KO", "CENTRAL", ws_id, componente="BD",
                                         operacion="crear_riego", error=str(error))
                self.registro.liberar(ws_id, riego)
                self._avisar(riego, "DENEGADO", "Error en la base de datos de CENTRAL")
                return None
            self._avisar(riego, "PASO",
                         f"Estación disponible: solicitando autorización (riego {riego.riego_id})")
            enviada = self.publicar(TOPIC_ORDENES, {
                "tipo": "INICIAR_RIEGO", "ws_id": ws_id, "riego_id": riego.riego_id,
                "fo_id": fo_id, "duracion_s": duracion_s,
                # El Engine lo devuelve en sus eventos: si CENTRAL se reinicia,
                # así sabe a qué solicitud del operario corresponde el riego.
                "peticion_id": peticion_id,
            }, ws_id)
            if not enviada:
                self._terminar(riego, None, texto="No se pudo enviar la orden a la estación")
                return None
            return riego.riego_id

    # --- Eventos del Engine --------------------------------------------------

    def procesar_evento(self, evento):
        if not isinstance(evento, dict):
            return
        ws_id, tipo = evento.get("ws_id"), evento.get("tipo")
        with self._lock:
            riego = self.registro.riego_de(ws_id)
            if riego is None or riego.riego_id != evento.get("riego_id"):
                self._evento_sin_riego(evento)
                return
            if tipo == "RIEGO_INICIADO" and not riego.activo:
                riego.activo = True
                self.bd.iniciar_riego(riego.riego_id)
                self.auditoria.registrar("RIEGO_INICIADO", "OK", "WS", ws_id,
                                         riego_id=riego.riego_id, origen=riego.origen,
                                         fo_id=riego.fo_id, duracion_s=riego.duracion_s)
                self._avisar(riego, "AUTORIZADO",
                             f"Riego autorizado: electroválvula abierta durante "
                             f"{riego.duracion_s} s")
            elif tipo == "RIEGO_RECHAZADO":
                self._terminar(riego, None,
                               texto=f"La estación rechazó el riego ({evento.get('motivo')})")
            elif tipo == "TELEMETRIA":
                riego.caudal_lpm = evento.get("caudal_lpm", 0.0)
                riego.volumen_l = evento.get("volumen_l", 0.0)
                riego.segundos = evento.get("segundos", riego.segundos)
                self._avisar(riego, "TELEMETRIA", "", caudal_lpm=riego.caudal_lpm,
                             volumen_l=riego.volumen_l, segundos=riego.segundos)
            elif tipo == "RIEGO_FINALIZADO":
                self._terminar(riego, evento.get("motivo"), evento.get("volumen_l"),
                               evento.get("duracion_s"))

    def _evento_sin_riego(self, evento):
        """Evento de un riego que CENTRAL no tiene en memoria. Pasa si CENTRAL se
        reinició mientras se regaba o si ya lo cerró ella (avería, bloqueo...)."""
        try:
            fila = self.bd.obtener_riego(int(evento.get("riego_id")))
        except (TypeError, ValueError):
            fila = None
        if fila is None or fila["ws_id"] != evento.get("ws_id") or fila["inicio"] is None:
            LOG.debug("Evento de un riego desconocido: %s", evento)
            return
        tipo = evento.get("tipo")
        if tipo == "TELEMETRIA" and fila["fin"] is None:
            self._recuperar(fila, evento)
        elif tipo == "RIEGO_FINALIZADO":
            self._cierre_tardio(fila, evento)

    def _recuperar(self, fila, telemetria):
        """CENTRAL se reinició con un riego abierto en la BD y la estación sigue
        regando: se vuelve a seguir ese riego."""
        riego = RiegoEnCurso(fila["ws_id"], fila["origen"], fila["fo_id"],
                             telemetria.get("peticion_id"), 0,
                             limite=0, riego_id=fila["id"], activo=True)
        if self.registro.reservar(fila["ws_id"], riego) is not None:
            return  # p. ej. el Monitor aún no ha vuelto a conectar: se reintenta con la próxima
        LOG.info("[%s] Riego %s en curso recuperado tras reiniciar CENTRAL",
                 fila["ws_id"], fila["id"])
        self.procesar_evento(telemetria)

    def _cierre_tardio(self, fila, evento):
        """Datos finales de un riego que CENTRAL no estaba siguiendo. Si ya lo había
        cerrado, el Engine manda lo que de verdad regó (p. ej. al recuperarse de
        una caída) y se corrige la BD manteniendo el motivo de CENTRAL."""
        abierto = fila["fin"] is None
        motivo = evento.get("motivo") if abierto else fila["motivo_fin"]
        motivo = motivo if motivo in MOTIVOS_FIN else "MANUAL"
        volumen_l = evento.get("volumen_l", 0.0)
        duracion_s = evento.get("duracion_s", 0)
        self.bd.cerrar_riego(fila["id"], duracion_s, volumen_l, motivo)
        if not (abierto or evento.get("recuperado")):
            LOG.debug("Riego %s: datos definitivos del Engine guardados", fila["id"])
            return
        datos = {"fo_id": fila["fo_id"], "peticion_id": evento.get("peticion_id"),
                 "ws_id": fila["ws_id"], "origen": fila["origen"]}
        self._avisar(datos, "RESUMEN",
                     f"Estado final enviado por la estación (riego {fila['id']}, {motivo}): "
                     f"{volumen_l:.2f} L en {duracion_s} s",
                     motivo=motivo, volumen_l=volumen_l, duracion_s=duracion_s)

    # --- Cortes decididos por CENTRAL ----------------------------------------

    def interrumpir(self, ws_id, motivo):
        """Avería, desconexión o bloqueo: el riego termina ya, conteste o no el Engine."""
        with self._lock:
            riego = self.registro.riego_de(ws_id)
            if riego is None:
                return
            self.publicar(TOPIC_ORDENES, {"tipo": "PARAR", "ws_id": ws_id,
                                          "riego_id": riego.riego_id, "motivo": motivo}, ws_id)
            self._terminar(riego, motivo)

    def revisar_plazos(self):
        """Cancela las autorizaciones a las que el Engine no ha respondido a tiempo."""
        with self._lock:
            for ws_id in self.registro.ids():
                riego = self.registro.riego_de(ws_id)
                if riego is not None and not riego.activo and self.reloj() > riego.limite:
                    # Por si el Engine abre la válvula tarde: la orden PARAR llega después.
                    self.publicar(TOPIC_ORDENES, {"tipo": "PARAR", "ws_id": ws_id,
                                                  "riego_id": riego.riego_id,
                                                  "motivo": "MANUAL"}, ws_id)
                    self._terminar(riego, None, texto="La estación no ha respondido a tiempo")

    def _terminar(self, riego, motivo, volumen_l=None, duracion_s=None, texto=None):
        """Libera la estación. Si llegó a regar, cierra la fila y envía el resumen;
        si no, borra la fila y deniega la solicitud."""
        if self.registro.liberar(riego.ws_id, riego) is None:
            return  # Otro hilo ya lo cerró.
        if not riego.activo:
            if riego.riego_id:
                self.bd.borrar_riego(riego.riego_id)
            self._avisar(riego, "DENEGADO", texto or f"Riego cancelado ({motivo})")
            return
        motivo = motivo if motivo in MOTIVOS_FIN else "MANUAL"
        volumen_l = riego.volumen_l if volumen_l is None else volumen_l
        duracion_s = riego.segundos if duracion_s is None else duracion_s
        try:
            self.bd.cerrar_riego(riego.riego_id, duracion_s, volumen_l, motivo)
        except sqlite3.Error as error:
            LOG.exception("No se pudo cerrar el riego %s en la BD", riego.riego_id)
            self.auditoria.registrar("ERROR", "KO", "CENTRAL", riego.ws_id, componente="BD",
                                     operacion="cerrar_riego", riego_id=riego.riego_id,
                                     error=str(error))
        self.auditoria.registrar("RIEGO_FINALIZADO", "OK", "CENTRAL", riego.ws_id,
                                 riego_id=riego.riego_id, motivo=motivo,
                                 volumen_l=volumen_l, duracion_s=duracion_s)
        self._avisar(riego, "RESUMEN",
                     f"Riego finalizado ({motivo}): {volumen_l:.2f} L en {duracion_s} s",
                     motivo=motivo, volumen_l=volumen_l, duracion_s=duracion_s)
        if self.registro.motivo_fuera_servicio(riego.ws_id) == "CLIMA":
            LOG.warning("[%s] Queda FUERA DE SERVICIO por la alerta climática", riego.ws_id,
                        extra={"color": "rojo"})

    # --- Órdenes de CENTRAL (punto 11 del enunciado) -------------------------

    def ordenar(self, accion, ws_id=None, duracion_s=None):
        """accion: INICIAR, BLOQUEAR, ACTIVAR o REVOCAR, sobre una estación o todas
        (ws_id=None; el panel no deja revocar todas a la vez)."""
        destinos = [ws_id] if ws_id is not None else self.registro.ids()
        for destino in destinos:
            if accion == "INICIAR":
                self.auditoria.registrar("RIEGO_SOLICITADO", "OK", "CENTRAL", None,
                                         ws_id=destino, duracion_s=duracion_s)
                self.iniciar(destino, duracion_s, "CENTRAL")
            elif accion in ("BLOQUEAR", "ACTIVAR"):
                bloquear = accion == "BLOQUEAR"
                if not self.registro.bloquear(destino, bloquear):
                    LOG.warning("No existe la estación %s", destino)
                    continue
                LOG.info("[%s] %s por orden de CENTRAL", destino,
                         "FUERA DE SERVICIO" if bloquear else "ACTIVADA")
                self.auditoria.registrar("WS_BLOQUEADA" if bloquear else "WS_ACTIVADA", "OK",
                                         "CENTRAL", destino)
                self.publicar(TOPIC_ORDENES, {"tipo": accion, "ws_id": destino}, destino)
                if bloquear:
                    self.interrumpir(destino, "BLOQUEO")
            elif accion == "REVOCAR":
                self.revocar(destino)
            else:
                raise ValueError(f"Acción desconocida: {accion}")

    def revocar(self, ws_id):
        """Restaurar (revocar) las claves de una WS ante una supuesta vulnerabilidad.

        El riego en curso se corta antes (la orden PARAR aún va cifrada con la
        clave vieja); después la WS queda fuera de servicio hasta que su Monitor
        se autentique de nuevo desde el menú y reciba una clave nueva.
        """
        self.interrumpir(ws_id, "BLOQUEO")
        if not self.registro.revocar(ws_id):
            LOG.warning("[%s] No tiene clave que revocar", ws_id)
            return False
        LOG.warning("[%s] Claves revocadas: FUERA DE SERVICIO hasta una nueva autenticación",
                    ws_id, extra={"color": "rojo"})
        self.auditoria.registrar("CLAVE_REVOCADA", "OK", "CENTRAL", ws_id)
        return True

    def alerta_clima(self, ws_id, activa, detalle=None, origen="WM_W", ip=None):
        """Alerta climática de WM_W (enunciado, p. 5, viñetas 3 y 4).

        A diferencia de BLOQUEAR, no se llama a interrumpir: el riego en curso
        termina con normalidad y la estación queda FUERA_SERVICIO después.
        Al cancelarla vuelve a DISPONIBLE salvo que siga bloqueada o revocada.
        Devuelve False si la estación no existe. ip: la de WM_W, para la auditoría.
        """
        with self._lock:
            cambia = self.registro.alerta_clima(ws_id, activa, detalle)
            if cambia is None:
                LOG.warning("Alerta climática para una estación que no existe: %s", ws_id)
                return False
            if not cambia:
                return True  # WM_W repite la alerta en cada lectura: no se avisa otra vez
            if self.registro.estado().get(ws_id, {}).get("conectada"):
                # Desconectada no hay Engine que avisar: CENTRAL ya deniega los riegos.
                tipo = "PARADA_CLIMA" if activa else "REANUDAR_CLIMA"
                self.publicar(TOPIC_ORDENES, {"tipo": tipo, "ws_id": ws_id,
                                              "detalle": detalle if activa else None}, ws_id)
            if activa:
                continua = (" (el riego en curso termina con normalidad)"
                            if self.registro.riego_de(ws_id) is not None else "")
                LOG.warning("[%s] Alerta climática%s: FUERA DE SERVICIO%s", ws_id,
                            f" ({detalle.get('motivo')})" if isinstance(detalle, dict) else "",
                            continua, extra={"color": "rojo"})
            else:
                sigue = self.registro.motivo_fuera_servicio(ws_id)
                LOG.info("[%s] Alerta climática cancelada%s", ws_id,
                         f": sigue FUERA DE SERVICIO ({sigue})" if sigue else "",
                         extra={"color": "verde"})
            self.auditoria.registrar("ALERTA_CLIMA" if activa else "ALERTA_CANCELADA", "OK",
                                     origen, ws_id, ip, **(detalle or {}))
            return True

    def publicar_estado_red(self):
        """Los operarios ven todas las estaciones y en qué estado están."""
        estaciones = [{"ws_id": ws_id, "ubicacion": datos["ubicacion"],
                       "estado": datos["estado"]}
                      for ws_id, datos in sorted(self.registro.estado().items())]
        self.publicar(TOPIC_ESTADO_RED, {"tipo": "ESTADO_RED", "estaciones": estaciones},
                      "red")
