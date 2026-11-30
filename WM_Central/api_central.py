"""API_Central v1: consultas REST del estado de CENTRAL (Issue #12).

Vive en el proceso de CENTRAL (ARCHITECTURE.md, decisión D6) porque necesita
el estado en memoria: sesiones, salud y riegos en curso. No depende de HTTP:
resolver() recibe método, ruta y parámetros y devuelve (código, JSON). El
servidor (panel_web.py) solo traduce peticiones y respuestas.

Rutas (prefijo /api/v1). Consultas GET públicas (#12):
  /estado                 resumen: Kafka, estaciones por estado, alertas, riegos
  /estaciones             todas las estaciones dadas de alta en algún momento
  /estaciones/{ws_id}     una estación
  /operarios              operarios, última actividad y riegos en curso
  /riegos?activos=1       riegos en curso (sin el parámetro: historial)
  /riegos/{id}            un riego
  /eventos                últimos mensajes de CENTRAL
  /auditoria              auditoría con filtros (#18)
  /alertas · /clima       alertas activas y últimas lecturas de WM_W

WM_W (#17), con «Authorization: Bearer <WM_W_TOKEN>»:
  PUT    /alertas/{ws_id}  {"motivo", "ciudad", "temperatura_c", "condicion"}
  DELETE /alertas/{ws_id}  cancela la alerta (204, también si no había)
  PUT    /clima/{ws_id}    lectura informativa para el Front (en memoria)

Nunca se devuelven credenciales ni claves: las estaciones se leen con las
columnas públicas de la BD (solo «tiene clave sí/no» y la fecha de emisión).
"""

from datetime import datetime, timezone
import hmac
import logging
import re
import threading
import urllib.parse

from common.auditoria import ACCIONES  # noqa: E402

LOG = logging.getLogger("WM_Central")

PREFIJO = "/api/v1"
LIMITE_HISTORIAL = 100
ESTADOS = ("DISPONIBLE", "REGANDO", "FUGA", "FUERA_SERVICIO", "DESCONECTADA")
MAX_TEXTO = 100  # longitud máxima de cada campo de texto que envía WM_W


class ErrorApi(Exception):
    def __init__(self, codigo, texto):
        super().__init__(texto)
        self.codigo = codigo
        self.texto = texto


class Peticion:
    """Lo que una ruta necesita de la petición HTTP, sin depender del servidor."""

    def __init__(self, parametros=None, cuerpo=None, autorizacion=None, ip=None):
        self.parametros = parametros or {}
        self.cuerpo = cuerpo
        self.autorizacion = autorizacion
        self.ip = ip


class ApiCentral:
    def __init__(self, central, eventos=None, token_wm_w=None):
        self.central = central
        self.eventos = eventos
        self.token_wm_w = token_wm_w
        self._clima = {}  # ws_id -> última lectura de WM_W (solo informativa)
        self._lock_clima = threading.Lock()
        # (método, patrón de la ruta, función). El patrón captura los parámetros.
        self._rutas = [
            ("GET", r"/estado", self.estado),
            ("GET", r"/estaciones", self.estaciones),
            ("GET", r"/estaciones/([^/]+)", self.estacion),
            ("GET", r"/operarios", self.operarios),
            ("GET", r"/riegos", self.riegos),
            ("GET", r"/riegos/([^/]+)", self.riego),
            ("GET", r"/eventos", self.listar_eventos),
            ("GET", r"/auditoria", self.listar_auditoria),
            ("GET", r"/alertas", self.alertas),
            ("PUT", r"/alertas/([^/]+)", self.activar_alerta),
            ("DELETE", r"/alertas/([^/]+)", self.cancelar_alerta),
            ("GET", r"/clima", self.clima),
            ("PUT", r"/clima/([^/]+)", self.guardar_clima),
        ]

    # --- Enrutado -----------------------------------------------------------

    def resolver(self, metodo, ruta_completa, cuerpo=None, autorizacion=None, ip=None):
        """Devuelve (código HTTP, datos JSON o None si no hay cuerpo).

        ruta_completa incluye la query; cuerpo es el JSON ya decodificado.
        """
        partes = urllib.parse.urlsplit(ruta_completa)
        ruta = partes.path.rstrip("/") or "/"
        if not ruta.startswith(PREFIJO):
            return 404, {"error": "No encontrado"}
        ruta = ruta[len(PREFIJO):]
        peticion = Peticion(urllib.parse.parse_qs(partes.query), cuerpo, autorizacion, ip)
        existe = False
        for metodo_ruta, patron, funcion in self._rutas:
            coincide = re.fullmatch(patron, ruta)
            if coincide is None:
                continue
            existe = True
            if metodo_ruta != metodo:
                continue
            argumentos = [urllib.parse.unquote(valor) for valor in coincide.groups()]
            try:
                resultado = funcion(peticion, *argumentos)
            except ErrorApi as error:
                return error.codigo, {"error": error.texto}
            return (204, None) if resultado is None else (200, resultado)
        if existe:
            return 405, {"error": f"Método {metodo} no permitido en {PREFIJO}{ruta}"}
        return 404, {"error": "No encontrado"}

    # --- Autenticación de WM_W ----------------------------------------------

    def _exigir_wm_w(self, peticion):
        if not self.token_wm_w:
            raise ErrorApi(503, "API de WM_W desactivada: CENTRAL no tiene WM_W_TOKEN")
        esquema, _, token = (peticion.autorizacion or "").partition(" ")
        # compare_digest tarda lo mismo acierte o no: no da pistas del token.
        if esquema != "Bearer" or not hmac.compare_digest(token.encode(),
                                                          self.token_wm_w.encode()):
            LOG.warning("Petición de WM_W rechazada: token no válido (IP %s)", peticion.ip)
            self._auditar("AUTH_KO", "KO", None, peticion.ip, {"motivo": "TOKEN_WM_W"})
            raise ErrorApi(401, "Token de WM_W no válido")

    def _auditar(self, accion, resultado, ws_id, ip, detalle):
        self.central.auditoria.registrar(accion, resultado, "WM_W", ws_id, ip, **detalle)

    # --- Estaciones ---------------------------------------------------------

    def _estaciones(self):
        """Une lo persistente (BD) con lo que solo está en memoria (sesión, riego)."""
        en_memoria = self.central.registro.estado()
        totales = self.central.bd.volumen_por_estacion()
        resultado = []
        for fila in self.central.bd.listar_estaciones():
            ws_id = fila["id"]
            memoria = en_memoria.get(ws_id, {})
            estado = memoria.get("estado", "DESCONECTADA")
            riego = memoria.get("riego")
            resultado.append({
                "ws_id": ws_id,
                "ubicacion": memoria.get("ubicacion", fila["ubicacion"]),
                "estado": estado,
                "motivo_fuera_servicio": memoria.get("motivo_fuera_servicio"),
                "conectada": memoria.get("conectada", False),
                "averia": memoria.get("averia", False),
                "bloqueada": bool(fila["bloqueada"]),
                "ultima_conexion": fila["ultima_conexion"],
                "registro": {"estado": fila["estado_registro"], "fecha_alta": fila["fecha_alta"],
                             "fecha_baja": fila["fecha_baja"]},
                "clave": {"vigente": bool(fila["tiene_clave"]), "emitida": fila["clave_emitida"],
                          "revocada": memoria.get("clave_revocada", False)},
                "incidencia": memoria.get("incidencia") or None,
                "alerta_clima": {"activa": memoria.get("alerta_clima", bool(fila["alerta_clima"])),
                                 "detalle": memoria.get("alerta_detalle")},
                "riego": riego,
                "volumen_total_l": round(totales.get(ws_id, 0.0) + (riego["volumen_l"]
                                                                   if riego else 0.0), 2),
            })
        return resultado

    def estaciones(self, _peticion):
        return {"estaciones": self._estaciones()}

    def estacion(self, _peticion, ws_id):
        for estacion in self._estaciones():
            if estacion["ws_id"] == ws_id:
                return estacion
        raise ErrorApi(404, "La estación no existe")

    def estado(self, _peticion):
        estaciones = self._estaciones()
        return {
            "kafka": {"conectado": self.central.productor is not None,
                      "broker": self.central.servidor_kafka},
            "estaciones": {estado: sum(1 for e in estaciones if e["estado"] == estado)
                           for estado in ESTADOS},
            "total_estaciones": len(estaciones),
            "alertas_activas": sum(1 for e in estaciones if e["alerta_clima"]["activa"]),
            "riegos_en_curso": sum(1 for e in estaciones if e["riego"]),
        }

    # --- Operarios ----------------------------------------------------------

    def operarios(self, _peticion):
        en_curso = {}
        for estacion in self._estaciones():
            riego = estacion["riego"]
            if riego and riego.get("fo_id"):
                en_curso.setdefault(riego["fo_id"], []).append(
                    {"riego_id": riego["riego_id"], "ws_id": estacion["ws_id"]})
        historial = self.central.bd.listar_riegos()
        resultado = []
        for operario in self.central.bd.listar_operarios():
            suyos = [r for r in historial if r["fo_id"] == operario["id"] and r["inicio"]]
            # Última actividad: el último riego que llegó a empezar o terminar.
            fechas = [r["fin"] or r["inicio"] for r in suyos]
            resultado.append({
                "fo_id": operario["id"], "nombre": operario["nombre"],
                "ultima_actividad": max(fechas) if fechas else None,
                "total_riegos": len(suyos),
                "riegos_en_curso": en_curso.get(operario["id"], []),
            })
        return {"operarios": resultado}

    # --- Riegos -------------------------------------------------------------

    def _en_curso(self):
        """{riego_id: datos en vivo} de los riegos que están regando ahora."""
        return {e["riego"]["riego_id"]: {**e["riego"], "ws_id": e["ws_id"]}
                for e in self._estaciones() if e["riego"]}

    @staticmethod
    def _riego(fila, vivo=None):
        datos = {"riego_id": fila["id"], "ws_id": fila["ws_id"], "fo_id": fila["fo_id"],
                 "origen": fila["origen"], "inicio": fila["inicio"], "fin": fila["fin"],
                 "duracion_s": fila["duracion_s"], "volumen_l": fila["volumen_l"],
                 "motivo_fin": fila["motivo_fin"], "en_curso": vivo is not None}
        if vivo is not None:
            datos.update(caudal_lpm=vivo["caudal_lpm"], volumen_l=vivo["volumen_l"],
                         duracion_s=vivo["segundos"])
        return datos

    def riegos(self, peticion):
        parametros = peticion.parametros
        activos = parametros.get("activos", ["0"])[-1]
        if activos not in ("0", "1"):
            raise ErrorApi(400, "activos debe ser 0 o 1")
        try:
            limite = int(parametros.get("limite", [LIMITE_HISTORIAL])[-1])
            if not 0 < limite <= 1000:
                raise ValueError
        except ValueError:
            raise ErrorApi(400, "limite debe ser un entero entre 1 y 1000") from None
        en_curso = self._en_curso()
        if activos == "1":
            filas = [self.central.bd.obtener_riego(riego_id) for riego_id in en_curso]
            return {"riegos": [self._riego(f, en_curso[f["id"]]) for f in filas if f]}
        # Historial: solo los que llegaron a regar, del más reciente al más antiguo.
        filas = [f for f in self.central.bd.listar_riegos() if f["inicio"]]
        filas = sorted(filas, key=lambda f: f["id"], reverse=True)[:limite]
        return {"riegos": [self._riego(f, en_curso.get(f["id"])) for f in filas]}

    def riego(self, _peticion, riego_id):
        try:
            fila = self.central.bd.obtener_riego(int(riego_id))
        except ValueError:
            raise ErrorApi(400, "El id del riego debe ser un número") from None
        if fila is None or not fila["inicio"]:
            raise ErrorApi(404, "El riego no existe")
        return self._riego(fila, self._en_curso().get(fila["id"]))

    # --- Eventos ------------------------------------------------------------

    def listar_eventos(self, _peticion):
        return {"eventos": self.eventos.ultimos() if self.eventos is not None else []}

    # --- Auditoría (Issue #18) ----------------------------------------------

    def listar_auditoria(self, peticion):
        """GET /auditoria?desde=&hasta=&accion=&ws_id=&limite= (más recientes primero).

        Pública, como el resto de consultas (decisión D13 de ARCHITECTURE.md):
        la auditoría nunca guarda secretos (common/auditoria.py los filtra).
        """
        parametros = {clave: valores[-1] for clave, valores in peticion.parametros.items()}
        for campo in ("desde", "hasta"):
            if campo in parametros:
                try:
                    fecha = datetime.fromisoformat(parametros[campo].replace("Z", "+00:00"))
                except ValueError:
                    raise ErrorApi(400, f"{campo} debe ser una fecha ISO 8601") from None
                # La BD guarda UTC: una fecha sin zona se toma como UTC.
                if fecha.tzinfo is None:
                    fecha = fecha.replace(tzinfo=timezone.utc)
                parametros[campo] = fecha.astimezone(timezone.utc).isoformat(timespec="seconds")
        try:
            limite = int(parametros.get("limite", LIMITE_HISTORIAL))
            if not 0 < limite <= 500:
                raise ValueError
        except ValueError:
            raise ErrorApi(400, "limite debe ser un entero entre 1 y 500") from None
        accion = parametros.get("accion")
        if accion is not None and accion not in ACCIONES:
            raise ErrorApi(400, "Acción de auditoría desconocida")
        return {"auditoria": self.central.auditoria.consultar(
            desde=parametros.get("desde"), hasta=parametros.get("hasta"), accion=accion,
            ws_id=parametros.get("ws_id"), limite=limite)}

    # --- Clima y alertas (WM_W, Issue #17) -----------------------------------

    def _existe(self, ws_id):
        if self.central.bd.obtener_estacion(ws_id) is None:
            raise ErrorApi(404, "La estación no existe")

    @staticmethod
    def _lectura(cuerpo, obligatorios=()):
        """Valida el JSON de WM_W: solo campos conocidos, textos cortos y números."""
        if not isinstance(cuerpo, dict):
            raise ErrorApi(400, "Se esperaba un objeto JSON")
        datos = {}
        for campo in ("motivo", "ciudad", "condicion"):
            valor = cuerpo.get(campo)
            if valor is None:
                continue
            if not isinstance(valor, str) or not 0 < len(valor) <= MAX_TEXTO:
                raise ErrorApi(400, f"{campo} debe ser un texto de 1 a {MAX_TEXTO} caracteres")
            datos[campo] = valor
        temperatura = cuerpo.get("temperatura_c")
        if temperatura is not None:
            if (isinstance(temperatura, bool) or not isinstance(temperatura, (int, float))
                    or not -100 <= temperatura <= 100):
                raise ErrorApi(400, "temperatura_c debe ser un número entre -100 y 100")
            datos["temperatura_c"] = temperatura
        for campo in obligatorios:
            if campo not in datos:
                raise ErrorApi(400, f"Falta {campo}")
        return datos

    def activar_alerta(self, peticion, ws_id):
        self._exigir_wm_w(peticion)
        detalle = self._lectura(peticion.cuerpo, obligatorios=("motivo",))
        self._existe(ws_id)
        # Idempotente: si ya estaba activa solo se actualiza el detalle (#15).
        self.central.gestor.alerta_clima(ws_id, True, detalle, ip=peticion.ip)
        return self.estacion(peticion, ws_id)

    def cancelar_alerta(self, peticion, ws_id):
        self._exigir_wm_w(peticion)
        self._existe(ws_id)
        self.central.gestor.alerta_clima(ws_id, False, ip=peticion.ip)
        return None  # 204, haya o no alerta

    def alertas(self, _peticion):
        return {"alertas": [{"ws_id": e["ws_id"], "ubicacion": e["ubicacion"],
                             "estado": e["estado"], "detalle": e["alerta_clima"]["detalle"]}
                            for e in self._estaciones() if e["alerta_clima"]["activa"]]}

    def guardar_clima(self, peticion, ws_id):
        self._exigir_wm_w(peticion)
        lectura = self._lectura(peticion.cuerpo)
        self._existe(ws_id)
        lectura["recibida"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock_clima:
            self._clima[ws_id] = lectura
        return {"ws_id": ws_id, **lectura}

    def clima(self, _peticion):
        with self._lock_clima:
            return {"clima": [{"ws_id": ws_id, **lectura}
                              for ws_id, lectura in sorted(self._clima.items())]}
