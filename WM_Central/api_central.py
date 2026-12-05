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

Operaciones de control (#16), con «Authorization: Bearer <WM_API_TOKEN>»:
  PUT    /estaciones/{ws_id}/estado  {"accion": "BLOQUEAR"|"ACTIVAR"}
  PUT    /estaciones/estado          lo mismo sobre todas las estaciones
  POST   /riegos                     {"ws_id", "duracion_s"} (202: falta el Engine)
  DELETE /estaciones/{ws_id}/clave   revoca («restaura») sus claves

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
MAX_DURACION_S = 3600
ACCIONES_ORDEN = ("INICIAR", "BLOQUEAR", "ACTIVAR", "REVOCAR")


class PeticionNoValida(Exception):
    pass


def validar_orden(datos, estaciones):
    """Valida una orden de CENTRAL (panel de R1 y API_Central). Devuelve
    (accion, ws_id, duracion_s) o lanza PeticionNoValida."""
    if not isinstance(datos, dict):
        raise PeticionNoValida("Se esperaba un objeto JSON")
    accion = datos.get("accion")
    if accion not in ACCIONES_ORDEN:
        raise PeticionNoValida(f"Acción no válida: usa {', '.join(ACCIONES_ORDEN)}")
    ws_id = datos.get("ws_id")
    if accion == "REVOCAR" and ws_id is None:
        # El enunciado habla de las claves «de una WS específica».
        raise PeticionNoValida("Las claves se revocan de una estación concreta")
    if ws_id is not None and ws_id not in estaciones:
        raise PeticionNoValida("La estación no existe")
    duracion_s = None
    if accion == "INICIAR":
        duracion_s = datos.get("duracion_s")
        # bool es un int en Python: se descarta explícitamente.
        if (not isinstance(duracion_s, int) or isinstance(duracion_s, bool)
                or not 0 < duracion_s <= MAX_DURACION_S):
            raise PeticionNoValida(f"Duración entre 1 y {MAX_DURACION_S} segundos")
    return accion, ws_id, duracion_s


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
    def __init__(self, central, eventos=None, token_wm_w=None, token_api=None):
        self.central = central
        self.eventos = eventos
        self.token_wm_w = token_wm_w
        self.token_api = token_api
        self._clima = {}  # ws_id -> última lectura de WM_W (solo informativa)
        self._lock_clima = threading.Lock()
        # (método, patrón de la ruta, función). El patrón captura los parámetros.
        self._rutas = [
            ("GET", r"/estado", self.estado),
            ("GET", r"/estaciones", self.estaciones),
            ("GET", r"/estaciones/([^/]+)", self.estacion),
            ("PUT", r"/estaciones/estado", self.cambiar_estado_todas),
            ("PUT", r"/estaciones/([^/]+)/estado", self.cambiar_estado),
            ("DELETE", r"/estaciones/([^/]+)/clave", self.revocar_clave),
            ("GET", r"/operarios", self.operarios),
            ("GET", r"/riegos", self.riegos),
            ("POST", r"/riegos", self.iniciar_riego),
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
            if isinstance(resultado, tuple):  # (código, datos): 201, 202...
                return resultado
            return (204, None) if resultado is None else (200, resultado)
        if existe:
            return 405, {"error": f"Método {metodo} no permitido en {PREFIJO}{ruta}"}
        return 404, {"error": "No encontrado"}

    # --- Autenticación (WM_W y operaciones de control) -----------------------

    def _exigir_token(self, peticion, esperado, variable, origen, quien):
        if not esperado:
            raise ErrorApi(503, f"API de {quien} desactivada: CENTRAL no tiene {variable}")
        esquema, _, token = (peticion.autorizacion or "").partition(" ")
        # compare_digest tarda lo mismo acierte o no: no da pistas del token.
        if esquema != "Bearer" or not hmac.compare_digest(token.encode(), esperado.encode()):
            LOG.warning("Petición de %s rechazada: token no válido (IP %s)", quien, peticion.ip)
            self.central.auditoria.registrar("AUTH_KO", "KO", origen, None, peticion.ip,
                                             motivo=f"TOKEN_{origen}")
            raise ErrorApi(401, f"Token de {quien} no válido")

    def _exigir_wm_w(self, peticion):
        self._exigir_token(peticion, self.token_wm_w, "WM_W_TOKEN", "WM_W", "WM_W")

    def _exigir_operador(self, peticion):
        self._exigir_token(peticion, self.token_api, "WM_API_TOKEN", "API", "operación")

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

    # --- Operaciones de control (Issue #16) ----------------------------------
    #
    # Mismo efecto que las órdenes del panel de R1 (GestorRiegos), pero con
    # token y auditadas como API_OPERACION con la IP del cliente.

    def _conectada_alguna_vez(self, ws_id):
        """Las órdenes actúan sobre el registro en memoria de CENTRAL: una
        estación dada de alta que no se ha conectado desde el arranque no está."""
        self._existe(ws_id)
        if ws_id not in self.central.registro.ids():
            raise ErrorApi(409, "La estación no se ha conectado desde que arrancó CENTRAL")

    def _orden(self, peticion, datos):
        try:
            return validar_orden(datos, self.central.registro.ids())
        except PeticionNoValida as error:
            raise ErrorApi(400, str(error)) from None

    def _auditar_operacion(self, peticion, resultado, ws_id, operacion, ruta, **detalle):
        self.central.auditoria.registrar("API_OPERACION", resultado, "API", ws_id, peticion.ip,
                                         operacion=operacion, ruta=PREFIJO + ruta, **detalle)

    @staticmethod
    def _accion_de_estado(cuerpo):
        if not isinstance(cuerpo, dict):
            raise ErrorApi(400, "Se esperaba un objeto JSON")
        accion = cuerpo.get("accion")
        if accion not in ("BLOQUEAR", "ACTIVAR"):
            raise ErrorApi(400, "accion debe ser BLOQUEAR o ACTIVAR")
        return accion

    def cambiar_estado(self, peticion, ws_id):
        self._exigir_operador(peticion)
        accion = self._accion_de_estado(peticion.cuerpo)
        self._conectada_alguna_vez(ws_id)
        self._auditar_operacion(peticion, "OK", ws_id, accion, f"/estaciones/{ws_id}/estado")
        self.central.gestor.ordenar(accion, ws_id)
        return self.estacion(peticion, ws_id)

    def cambiar_estado_todas(self, peticion):
        self._exigir_operador(peticion)
        accion = self._accion_de_estado(peticion.cuerpo)
        destinos = self.central.registro.ids()
        self._auditar_operacion(peticion, "OK", None, accion, "/estaciones/estado")
        self.central.gestor.ordenar(accion)
        return {"accion": accion, "estaciones": destinos}

    def iniciar_riego(self, peticion):
        self._exigir_operador(peticion)
        cuerpo = peticion.cuerpo
        if not isinstance(cuerpo, dict):
            raise ErrorApi(400, "Se esperaba un objeto JSON")
        ws_id = cuerpo.get("ws_id")
        if not isinstance(ws_id, str) or not ws_id:
            raise ErrorApi(400, "Falta ws_id")
        self._conectada_alguna_vez(ws_id)
        _, _, duracion_s = self._orden(peticion, {"accion": "INICIAR", "ws_id": ws_id,
                                                  "duracion_s": cuerpo.get("duracion_s")})
        # Se comprueba antes para devolver el motivo: iniciar() solo da el id o None.
        estado = self.estacion(peticion, ws_id)["estado"]
        if estado != "DISPONIBLE":
            self._auditar_operacion(peticion, "KO", ws_id, "INICIAR", "/riegos",
                                    duracion_s=duracion_s, motivo=estado)
            raise ErrorApi(409, f"La estación no está disponible ({estado})")
        self._auditar_operacion(peticion, "OK", ws_id, "INICIAR", "/riegos",
                                duracion_s=duracion_s)
        self.central.auditoria.registrar("RIEGO_SOLICITADO", "OK", "CENTRAL", None,
                                         ws_id=ws_id, duracion_s=duracion_s)
        riego_id = self.central.gestor.iniciar(ws_id, duracion_s, "CENTRAL", ip=peticion.ip)
        if riego_id is None:
            raise ErrorApi(409, "No se pudo iniciar el riego (ver /api/v1/eventos)")
        # 202: la orden ya está en Kafka, pero el riego empieza cuando el Engine lo confirma.
        return 202, {"riego_id": riego_id, "ws_id": ws_id, "duracion_s": duracion_s,
                     "estado": "SOLICITADO"}

    def revocar_clave(self, peticion, ws_id):
        self._exigir_operador(peticion)
        self._conectada_alguna_vez(ws_id)
        # Se comprueba antes: revocar() corta el riego en curso aunque no haya clave,
        # y una petición rechazada no debe tener efectos.
        if (not self.estacion(peticion, ws_id)["clave"]["vigente"]
                or not self.central.gestor.revocar(ws_id)):
            self._auditar_operacion(peticion, "KO", ws_id, "REVOCAR", f"/estaciones/{ws_id}/clave",
                                    motivo="SIN_CLAVE")
            raise ErrorApi(409, "La estación no tiene una clave vigente")
        self._auditar_operacion(peticion, "OK", ws_id, "REVOCAR", f"/estaciones/{ws_id}/clave")
        return self.estacion(peticion, ws_id)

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
        """Lectura de WM_W, o {"ciudad", "error"} si OpenWeather no le da datos.

        Con error se conserva la última lectura buena (para el Front) y se avisa
        en CENTRAL solo al empezar el problema y al resolverse, con el texto de la
        guía de corrección («Imposible acceder al clima. Conexión con OpenWeather
        no disponible»).
        """
        self._exigir_wm_w(peticion)
        lectura = self._lectura(peticion.cuerpo)
        error = peticion.cuerpo.get("error")
        if error is not None and (not isinstance(error, str) or not 0 < len(error) <= MAX_TEXTO):
            raise ErrorApi(400, f"error debe ser un texto de 1 a {MAX_TEXTO} caracteres")
        self._existe(ws_id)
        lectura["recibida"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock_clima:
            anterior = self._clima.get(ws_id) or {}
            if error is not None:
                lectura = {**{k: v for k, v in anterior.items() if k != "error"},
                           **lectura, "error": error}
            self._clima[ws_id] = lectura
        fallaba = bool(anterior.get("error"))
        if error is not None and not fallaba:
            LOG.warning("Imposible acceder al clima de %s. Conexión con OpenWeather no disponible (%s)",
                        ws_id, error, extra={"color": "rojo"})
        elif error is None and fallaba:
            LOG.info("Clima de %s disponible de nuevo: OpenWeather responde", ws_id,
                     extra={"color": "verde"})
        return {"ws_id": ws_id, **lectura}

    def clima(self, _peticion):
        with self._lock_clima:
            return {"clima": [{"ws_id": ws_id, **lectura}
                              for ws_id, lectura in sorted(self._clima.items())]}
