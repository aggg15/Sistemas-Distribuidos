"""Auditoría estructurada de Release 2 (Issue #14; enunciado, p. 2 y p. 4, punto 4).

Cada evento tiene fecha completa (ISO 8601 en UTC), quién lo origina
(origen_tipo y origen_id), desde dónde (ip), la acción, el resultado y un
detalle en JSON. Se guarda en dos sitios:

- La tabla «auditoria» de SQLite, que también usa WM_Registry: se consulta
  con filtros (gestionar_bd.py auditoria y, con #18, GET /api/v1/auditoria).
- data/auditoria.jsonl, una línea JSON por evento: se puede leer o copiar
  aunque la BD esté bloqueada o dañada.

Un fallo en una de las dos no impide la otra, y ningún fallo de auditoría
llega a quien la llama: auditar nunca puede tumbar CENTRAL.

Antes de guardar se quitan los secretos del detalle (credenciales, claves,
tokens, cabeceras Authorization, API keys): ver limpiar().
"""

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
import sqlite3
import threading

LOG = logging.getLogger("WM_Central")

ORIGENES = frozenset({"WS", "FO", "WM_W", "REGISTRY", "API", "CENTRAL"})
RESULTADOS = frozenset({"OK", "KO"})

# Catálogo cerrado (ARCHITECTURE.md §3.7): una acción mal escrita es un error
# de programación y se detecta en las pruebas, no en la defensa.
ACCIONES = frozenset({
    "AUTH_OK", "AUTH_KO", "REGISTRY_ALTA", "REGISTRY_BAJA", "REGISTRY_KO",
    "REGISTRY_MODIFICACION", "CLAVE_EMITIDA", "CLAVE_REVOCADA",
    "WS_CONECTADA", "WS_DESCONECTADA", "FUGA", "FUGA_RESUELTA", "WS_CAMBIO_ESTADO",
    "WS_BLOQUEADA", "WS_ACTIVADA", "ALERTA_CLIMA", "ALERTA_CANCELADA",
    "RIEGO_SOLICITADO", "RIEGO_DENEGADO", "RIEGO_INICIADO", "RIEGO_FINALIZADO",
    "MENSAJE_RECHAZADO", "API_OPERACION", "ERROR",
})

OCULTO = "[OCULTO]"
# Un campo es secreto si su nombre contiene alguna de estas palabras...
PALABRAS_SECRETAS = ("credencial", "token", "password", "contrasena", "contraseña",
                     "authorization", "api_key", "apikey", "appid", "secret", "hash")
# ...o si se llama exactamente así.
NOMBRES_SECRETOS = frozenset({"clave", "clave_cifrado", "key", "cifrado"})
# Por si un secreto llega dentro de un texto (por ejemplo, en un mensaje de error).
PATRON_BEARER = re.compile(r"(Bearer\s+)\S+", re.IGNORECASE)
PATRON_APPID = re.compile(r"(appid=)[^&\s]+", re.IGNORECASE)
MAX_TEXTO = 500


def es_secreto(nombre):
    nombre = str(nombre).casefold()
    return nombre in NOMBRES_SECRETOS or any(p in nombre for p in PALABRAS_SECRETAS)


def limpiar(valor, profundidad=0):
    """Copia del detalle sin secretos y con textos acotados."""
    if profundidad > 5:
        return "…"
    if isinstance(valor, dict):
        return {str(k): OCULTO if es_secreto(k) else limpiar(v, profundidad + 1)
                for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [limpiar(v, profundidad + 1) for v in valor[:50]]
    if isinstance(valor, str):
        texto = PATRON_APPID.sub(r"\1" + OCULTO, PATRON_BEARER.sub(r"\1" + OCULTO, valor))
        return texto if len(texto) <= MAX_TEXTO else texto[:MAX_TEXTO] + "…"
    if valor is None or isinstance(valor, (bool, int, float)):
        return valor
    return limpiar(str(valor), profundidad + 1)


def _ahora():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Auditoria:
    def __init__(self, bd, ruta_jsonl=None):
        """bd: BaseDatos. ruta_jsonl: None para no escribir el fichero (pruebas)."""
        self.bd = bd
        self.ruta_jsonl = Path(ruta_jsonl) if ruta_jsonl else None
        self._lock = threading.Lock()
        self._fallo_avisado = set()  # «bd» / «jsonl»: se avisa al empezar a fallar

    def registrar(self, accion, resultado, origen_tipo, origen_id=None, ip=None, **detalle):
        """Guarda un evento. Devuelve True si quedó en al menos uno de los dos sitios.

        Nunca lanza excepciones: un problema de auditoría se avisa en el log.
        """
        if accion not in ACCIONES or resultado not in RESULTADOS or origen_tipo not in ORIGENES:
            LOG.warning("Evento de auditoría no válido descartado: %s %s %s",
                        origen_tipo, accion, resultado)
            return False
        evento = {"fecha": _ahora(), "origen_tipo": origen_tipo,
                  "origen_id": None if origen_id is None else str(origen_id)[:100],
                  "ip": None if ip is None else str(ip)[:64],
                  "accion": accion, "resultado": resultado, "detalle": limpiar(detalle)}
        en_bd = self._a_bd(evento)
        en_fichero = self._a_fichero(evento)
        return en_bd or en_fichero

    def _a_bd(self, evento):
        try:
            self.bd.insertar_auditoria(evento["origen_tipo"], evento["accion"],
                                       evento["resultado"], origen_id=evento["origen_id"],
                                       ip=evento["ip"], detalle=evento["detalle"],
                                       fecha=evento["fecha"])
        except (sqlite3.Error, ValueError, TypeError, OSError) as error:
            self._avisar("bd", f"No se pudo guardar la auditoría en la BD: {error}")
            return False
        self._resuelto("bd")
        return True

    def _a_fichero(self, evento):
        if self.ruta_jsonl is None:
            return False
        linea = json.dumps(evento, ensure_ascii=False) + "\n"
        try:
            with self._lock:
                self.ruta_jsonl.parent.mkdir(parents=True, exist_ok=True)
                with self.ruta_jsonl.open("a", encoding="utf-8") as fichero:
                    fichero.write(linea)
        except OSError as error:
            self._avisar("jsonl", f"No se pudo escribir {self.ruta_jsonl}: {error}")
            return False
        self._resuelto("jsonl")
        return True

    def _avisar(self, destino, texto):
        if destino not in self._fallo_avisado:
            self._fallo_avisado.add(destino)
            LOG.error(texto)

    def _resuelto(self, destino):
        if destino in self._fallo_avisado:
            self._fallo_avisado.discard(destino)
            LOG.info("La auditoría vuelve a guardarse (%s)", destino)

    def consultar(self, desde=None, hasta=None, accion=None, ws_id=None, limite=100):
        """Eventos más recientes primero, con filtros opcionales (fechas ISO 8601)."""
        return self.bd.listar_auditoria(desde=desde, hasta=hasta, accion=accion,
                                        origen_id=ws_id, limite=limite)
