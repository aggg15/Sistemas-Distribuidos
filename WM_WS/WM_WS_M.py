"""Monitor de una estación: sesión con CENTRAL y vigilancia de la salud del Engine.

Release 2: la estación se da de alta en WM_Registry (HTTPS) desde el menú, se
autentica en CENTRAL con esa credencial (AUTENTICAR) y entrega al Engine la
clave de cifrado que le devuelve CENTRAL (CLAVE).
"""

import argparse
import json
import logging
import os
from pathlib import Path
import signal
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# Permite importar "common" (en la raíz del repositorio) se lance desde donde se lance.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common import consola  # noqa: E402
from common.configuracion import campo_valido, positivo, puerto  # noqa: E402
from common.protocolo import Canal, ConexionCerrada, ErrorProtocolo, empaquetar  # noqa: E402
from common.seguridad import contexto_tls_cliente  # noqa: E402

LOG = logging.getLogger("WM_WS_M")

# CA del proyecto con la que se verifica el certificado de CENTRAL.
CA_TLS = str(Path(__file__).resolve().parent.parent / "certs" / "ca.pem")

# Cada cuánto se revisa si la salud ha cambiado mientras se espera el próximo PING.
INTERVALO_REVISION = 0.2


class RegistroRechazado(Exception):
    """Un KO de registro requiere corregir los datos o el ID duplicado."""


class SinCredencial(Exception):
    """Aún no hay credencial del Registry: hay que dar de alta la estación."""


# Rechazos de CENTRAL que no se arreglan reintentando: hace falta una acción
# desde el menú (alta, baja y alta, o reautenticarse).
RECHAZOS_CREDENCIAL = {
    "WS_NO_REGISTRADA": "la estación no está dada de alta: opción 1 del menú",
    "WS_DADA_DE_BAJA": "la estación está dada de baja: opción 1 del menú para darla de alta",
    "CREDENCIAL_INVALIDA": "la credencial no es válida: baja y alta (opciones 2 y 1)",
    "CREDENCIAL_CADUCADA": "la credencial ha caducado: baja y alta (opciones 2 y 1)",
    "AUTENTICACION_REQUERIDA": "CENTRAL exige credencial: opción 1 del menú",
    # No cierra la sesión (llega como respuesta al PING), pero también pide el menú.
    "CLAVE_REVOCADA": "la clave de cifrado ha sido revocada: opción 3 del menú",
}


class Credenciales:
    """Credencial del Registry y clave de cifrado de esta estación.

    La credencial se guarda en data/ws_<ID>.cred (fuera de Git) para no tener
    que darse de alta en cada arranque. La clave simétrica solo vive en memoria
    (ARCHITECTURE.md §5): CENTRAL la entrega en cada autenticación.
    """

    def __init__(self, ws_id, carpeta="data"):
        self.ruta = Path(carpeta) / f"ws_{ws_id}.cred"
        self.cambio = threading.Event()        # alta o baja hecha desde el menú
        self.reautenticar = threading.Event()  # opción «autenticarse de nuevo»
        self.autenticada = threading.Event()
        self.rechazo = None                    # último motivo de rechazo de CENTRAL
        self._lock = threading.Lock()
        self._clave = None
        self._version = 0                      # sube con cada clave distinta

    def credencial(self):
        try:
            return self.ruta.read_text(encoding="utf-8").strip() or None
        except FileNotFoundError:
            return None

    def guardar(self, credencial):
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        # 0600: solo el usuario que ejecuta el Monitor puede leerla.
        descriptor = os.open(self.ruta, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as fichero:
            fichero.write(credencial)
        self.rechazo = None
        self.cambio.set()

    def borrar(self):
        try:
            self.ruta.unlink()
        except FileNotFoundError:
            pass
        # Sin aviso de «cambio»: solo una credencial nueva desbloquea la sesión.
        self.descartar_clave()

    def nueva_clave(self, clave):
        with self._lock:
            if clave != self._clave:
                self._clave = clave
                self._version += 1

    def descartar_clave(self):
        with self._lock:
            if self._clave is not None:
                self._clave = None
                self._version += 1

    def clave(self):
        """(versión, clave): el hilo del Engine reenvía la clave cuando cambia la versión."""
        with self._lock:
            return self._version, self._clave


class RegistryNoResponde(Exception):
    """No se pudo hablar con WM_Registry (caído, red o certificado)."""


class ErrorRegistry(Exception):
    """WM_Registry respondió con un error HTTP."""

    def __init__(self, codigo, texto):
        super().__init__(f"{codigo}: {texto}")
        self.codigo = codigo
        self.texto = texto


class ClienteRegistry:
    """Cliente de la API REST de WM_Registry, siempre por HTTPS.

    El certificado del Registry se verifica con la CA del proyecto, igual que
    el de CENTRAL: los datos de la estación y la credencial nunca van en claro.
    """

    def __init__(self, url, contexto_tls, timeout=5.0):
        self.url = url.rstrip("/")
        self.contexto_tls = contexto_tls
        self.timeout = timeout

    def _peticion(self, metodo, ws_id, cuerpo=None, credencial=None):
        ruta = f"{self.url}/registry/v1/estaciones/{urllib.parse.quote(ws_id)}"
        cabeceras = {"Accept": "application/json"}
        datos = None
        if cuerpo is not None:
            datos = json.dumps(cuerpo).encode("utf-8")
            cabeceras["Content-Type"] = "application/json"
        if credencial:
            cabeceras["Authorization"] = f"Bearer {credencial}"
        peticion = urllib.request.Request(ruta, data=datos, headers=cabeceras, method=metodo)
        try:
            with urllib.request.urlopen(peticion, timeout=self.timeout,
                                        context=self.contexto_tls) as respuesta:
                texto = respuesta.read()
                return json.loads(texto) if texto else None
        except urllib.error.HTTPError as error:
            with error:
                try:
                    texto = json.loads(error.read()).get("error", error.reason)
                except ValueError:
                    texto = error.reason
            raise ErrorRegistry(error.code, texto) from None
        except (urllib.error.URLError, OSError) as error:
            motivo = getattr(error, "reason", error)
            raise RegistryNoResponde(str(motivo)) from None

    def alta(self, ws_id, ubicacion):
        """Devuelve la credencial (el Registry solo la envía esta vez)."""
        datos = self._peticion("PUT", ws_id, {"ubicacion": ubicacion})
        if not isinstance(datos, dict) or not datos.get("credencial"):
            raise ErrorRegistry(500, "respuesta sin credencial")
        return datos["credencial"]

    def baja(self, ws_id, credencial):
        self._peticion("DELETE", ws_id, credencial=credencial)


class SaludEngine:
    """Salud del Engine compartida entre el hilo que lo vigila y el de CENTRAL.

    Empieza en KO: mientras el Engine no conteste, la estación no puede regar
    y el enunciado pide notificarlo a CENTRAL como avería.
    """

    def __init__(self, ok=False):
        self._ok = ok
        self._lock = threading.Lock()

    @property
    def ok(self):
        with self._lock:
            return self._ok

    def actualizar(self, ok):
        with self._lock:
            cambiado = ok != self._ok
            self._ok = ok
        if cambiado and ok:
            LOG.info("Salud del Engine: OK", extra={"color": "verde"})
        elif cambiado:
            LOG.warning("Salud del Engine: KO (avería)", extra={"color": "rojo"})


def notificar_salud(canal, ws_id, ok):
    operacion = "RESUELTA" if ok else "AVERIA"
    respuesta = canal.peticion(f"{operacion}#{ws_id}")
    if respuesta != "OK":
        raise ErrorProtocolo(f"Respuesta a {operacion} inesperada: {respuesta!r}")
    LOG.info("CENTRAL informada: %s", operacion)


def autenticar(canal, ws_id, credenciales):
    """AUTENTICAR#id#credencial por el canal TLS. Guarda la clave que devuelve CENTRAL."""
    credencial = credenciales.credencial()
    if credencial is None:
        raise SinCredencial()
    respuesta = canal.peticion(f"AUTENTICAR#{ws_id}#{credencial}")
    if respuesta.startswith("KO#"):
        raise RegistroRechazado(respuesta[3:])
    campos = respuesta.split("#", 2)
    if len(campos) != 3 or campos[0] != "OK" or campos[1] != ws_id or not campos[2]:
        raise ErrorProtocolo("Respuesta de autenticación inesperada")
    credenciales.nueva_clave(campos[2])
    credenciales.rechazo = None
    credenciales.autenticada.set()


def mantener_sesion(conexion, ws_id, ubicacion, parada, intervalo=2.0, timeout=3.0,
                    registro_confirmado=None, salud=None, al_registrar=None,
                    credenciales=None):
    canal = Canal(conexion, timeout=timeout)
    try:
        canal.saludar()
        if credenciales is not None:
            autenticar(canal, ws_id, credenciales)
        else:
            # Modo de Release 1 (--sin-seguridad): registro sin credencial.
            respuesta = canal.peticion(f"REGISTRO#{ws_id}#{ubicacion}")
            if respuesta.startswith("KO#"):
                raise RegistroRechazado(respuesta[3:])
            if respuesta != f"OK#{ws_id}":
                raise ErrorProtocolo(f"Respuesta de registro inesperada: {respuesta!r}")
        if registro_confirmado is not None:
            registro_confirmado.set()
        if al_registrar is not None:
            al_registrar()
        LOG.info("%s en WM_Central: %s | %s",
                 "Autenticada" if credenciales is not None else "Registrada", ws_id, ubicacion,
                 extra={"color": "verde"})

        # Tras un registro, CENTRAL considera que la estación no tiene avería.
        notificado_ok = True
        proximo_ping = time.monotonic() + intervalo
        # Este hilo es el único que usa el canal: los avisos de salud se envían
        # desde aquí, intercalados con los PING, nunca desde el hilo del Engine.
        while not parada.is_set():
            if credenciales is not None and credenciales.reautenticar.is_set():
                # Opción del menú: se cierra la sesión (EOT) y ejecutar() vuelve
                # a conectar enseguida con una autenticación nueva.
                credenciales.reautenticar.clear()
                credenciales.autenticada.clear()
                LOG.info("Cerrando la sesión para autenticarse de nuevo")
                return "REAUTENTICAR"
            if salud is not None and salud.ok != notificado_ok:
                notificado_ok = salud.ok
                notificar_salud(canal, ws_id, notificado_ok)
                continue
            restante = proximo_ping - time.monotonic()
            if restante <= 0:
                respuesta = canal.peticion(f"PING#{ws_id}")
                if respuesta == "KO#CLAVE_REVOCADA" and credenciales is not None:
                    # La sesión sigue abierta (CENTRAL ve la estación FUERA DE
                    # SERVICIO): el Engine descarta la clave y se espera a la
                    # opción 3 del menú para obtener una nueva.
                    if credenciales.rechazo != "CLAVE_REVOCADA":
                        credenciales.rechazo = "CLAVE_REVOCADA"
                        credenciales.descartar_clave()
                        LOG.warning("CENTRAL ha revocado la clave de cifrado: %s",
                                    RECHAZOS_CREDENCIAL["CLAVE_REVOCADA"],
                                    extra={"color": "rojo"})
                elif respuesta != "OK":
                    raise ErrorProtocolo(f"Respuesta a PING inesperada: {respuesta!r}")
                # Cada 2 s: solo con --verbose, para no tapar el resto de mensajes.
                LOG.debug("Latido confirmado: %s", ws_id)
                proximo_ping = time.monotonic() + intervalo
                continue
            parada.wait(min(restante, INTERVALO_REVISION))
    finally:
        canal.cerrar()


def entregar_clave(canal, credenciales, enviada):
    """Envía al Engine la clave de cifrado si ha cambiado desde la última vez.

    enviada es la versión ya entregada (None: ninguna). Devuelve la nueva.
    Sin clave (baja o revocación) se le dice REVOCADA para que la descarte.
    """
    version, clave = credenciales.clave()
    if version == enviada:
        return enviada
    if clave is not None:
        respuesta = canal.peticion(f"CLAVE#{clave}")
        if respuesta != "OK":
            raise ErrorProtocolo(f"El Engine no aceptó la clave: {respuesta!r}")
        LOG.info("Clave de cifrado entregada al Engine", extra={"color": "verde"})
    elif enviada is not None:
        if canal.peticion("REVOCADA") != "OK":
            raise ErrorProtocolo("El Engine no aceptó la revocación de la clave")
        LOG.warning("El Engine ha descartado su clave de cifrado")
    return version


def atender_engine(conexion, ws_id, salud, parada, registro_confirmado,
                   intervalo=1.0, timeout=3.0, credenciales=None):
    """Da el ID y la clave al Engine y le pide su estado cada segundo (CHECK → OK/KO)."""
    canal = Canal(conexion, timeout=timeout)
    try:
        canal.esperar_saludo()
        # El ID solo se entrega cuando CENTRAL lo ha confirmado.
        while not registro_confirmado.wait(INTERVALO_REVISION):
            if parada.is_set():
                return
        respuesta = canal.peticion(f"ID#{ws_id}")
        if respuesta != "OK":
            raise ErrorProtocolo(f"El Engine no aceptó el ID: {respuesta!r}")
        LOG.info("Engine conectado y asignado a %s", ws_id, extra={"color": "verde"})
        enviada = None  # un Engine recién conectado aún no tiene clave
        while not parada.is_set():
            if credenciales is not None:
                enviada = entregar_clave(canal, credenciales, enviada)
            respuesta = canal.peticion("CHECK")
            if respuesta not in ("OK", "KO"):
                raise ErrorProtocolo(f"Respuesta a CHECK inesperada: {respuesta!r}")
            salud.actualizar(respuesta == "OK")
            parada.wait(intervalo)
    finally:
        canal.cerrar()


def vigilar_engine(servidor, ws_id, salud, parada, registro_confirmado,
                   intervalo=1.0, timeout=3.0, credenciales=None):
    """Atiende al Engine de esta estación; si se cae, espera a que vuelva."""
    servidor.settimeout(0.25)
    while not parada.is_set():
        try:
            conexion, direccion = servidor.accept()
        except socket.timeout:
            continue
        LOG.info("Conexión del Engine desde %s", direccion)
        with conexion:
            try:
                atender_engine(conexion, ws_id, salud, parada, registro_confirmado,
                               intervalo, timeout, credenciales)
            except ConexionCerrada:
                LOG.warning("El Engine cerró la conexión")
            except (OSError, ErrorProtocolo) as error:
                # Incluye TimeoutError: el Engine no contesta.
                LOG.warning("El Engine no responde: %s", error)
            finally:
                # Sin respuesta del Engine se considera avería (enunciado).
                salud.actualizar(False)


def conectar(host, puerto_central, timeout, contexto_tls=None):
    """Abre el socket con CENTRAL y, si hay contexto, hace el handshake TLS.

    El cliente verifica el certificado de CENTRAL con la CA del proyecto y que
    sea para ese host: sin esa comprobación (como el _create_unverified_context
    del ejemplo de la asignatura) un MITM podría hacerse pasar por CENTRAL.
    """
    conexion = socket.create_connection((host, puerto_central), timeout=timeout)
    if contexto_tls is None:
        return conexion
    try:
        return contexto_tls.wrap_socket(conexion, server_hostname=host)
    except BaseException:
        conexion.close()
        raise


def esperar_accion(credenciales, parada):
    """Espera a que desde el menú se dé de alta o se pida autenticarse de nuevo."""
    while not parada.wait(INTERVALO_REVISION):
        if credenciales.cambio.is_set() or credenciales.reautenticar.is_set():
            credenciales.cambio.clear()
            credenciales.reautenticar.clear()
            return


def ejecutar(host, puerto_central, ws_id, ubicacion, parada, intervalo=2.0,
             timeout=3.0, reintento=2.0, registro_confirmado=None, salud=None,
             contexto_tls=None, credenciales=None):
    if registro_confirmado is None:
        registro_confirmado = threading.Event()
    # Mientras CENTRAL no responde se avisa una sola vez, no en cada reintento.
    sin_central = threading.Event()
    while not parada.is_set():
        try:
            if credenciales is not None and credenciales.credencial() is None:
                raise SinCredencial()
            if not sin_central.is_set():
                LOG.info("Conectando con WM_Central en %s:%s", host, puerto_central)
            with conectar(host, puerto_central, timeout, contexto_tls) as conexion:
                if mantener_sesion(conexion, ws_id, ubicacion, parada, intervalo, timeout,
                                   registro_confirmado, salud, al_registrar=sin_central.clear,
                                   credenciales=credenciales) == "REAUTENTICAR":
                    continue  # se reconecta sin esperar
        except SinCredencial:
            LOG.warning("Sin credencial de WM_Registry: da de alta la estación (opción 1 "
                        "del menú)", extra={"color": "amarillo"})
            esperar_accion(credenciales, parada)
            continue
        except ssl.SSLCertVerificationError as error:
            # Reintentar no lo arregla: la CA o la IP del certificado no coinciden.
            LOG.error("El certificado de WM_Central no es de confianza: %s. Comprueba "
                      "que certs/ca.pem es la CA del servidor y que el certificado "
                      "incluye la IP %s", error.verify_message or error, host)
            return 1
        except RegistroRechazado as error:
            motivo = str(error)
            if credenciales is not None and motivo in RECHAZOS_CREDENCIAL:
                # Reintentar no lo arregla, pero el Monitor sigue vivo: se
                # corrige desde el menú (alta, baja y alta) y vuelve a intentarlo.
                credenciales.rechazo = motivo
                credenciales.autenticada.clear()
                credenciales.descartar_clave()
                LOG.error("WM_Central rechaza la autenticación (%s): %s", motivo,
                          RECHAZOS_CREDENCIAL[motivo])
                esperar_accion(credenciales, parada)
                continue
            if str(error) == "ID_EN_USO" and registro_confirmado.is_set():
                # Tras un corte de red, CENTRAL puede conservar la sesión vieja
                # hasta que expire su timeout. No se expulsa a otro monitor.
                LOG.warning("La sesión anterior sigue activa; se reintentará el registro")
            else:
                LOG.error("Registro rechazado: %s", error)
                if str(error) == "WS_NO_REGISTRADA":
                    LOG.error("La estación %s no está dada de alta en WM_Central", ws_id)
                return 1
        except (OSError, ConexionCerrada, ErrorProtocolo) as error:
            if parada.is_set():
                pass
            elif not sin_central.is_set():
                sin_central.set()
                if isinstance(error, ssl.SSLError):
                    pista = " ¿CENTRAL tiene TLS activado?"
                elif contexto_tls is None and isinstance(error, socket.timeout):
                    pista = " ¿CENTRAL exige TLS? Quita --sin-tls y usa su certs/ca.pem."
                else:
                    pista = ""
                LOG.warning("Imposible conectar con WM_Central (%s).%s Se reintenta cada %.0f s",
                            str(error) or "EOT recibido", pista, reintento,
                            extra={"color": "rojo"})
            else:
                LOG.debug("WM_Central sigue sin responder: %s", error)
        if not parada.is_set():
            parada.wait(reintento)
    LOG.info("Monitor detenido")
    return 0


def cargar_tls(parser, args):
    """Contexto TLS del Monitor, o None solo con --sin-tls.

    Sin la CA no se puede comprobar que se habla con la CENTRAL real: el
    Monitor no arranca en lugar de enviar su identificación en claro.
    """
    if args.sin_tls:
        LOG.warning("TLS desactivado (--sin-tls): la sesión con CENTRAL irá en claro")
        return None
    ca = args.ca or CA_TLS
    if not Path(ca).is_file():
        parser.exit(1, f"Falta la CA {ca}: copia certs/ca.pem desde la máquina de "
                       "CENTRAL o, solo para pruebas, usa --sin-tls\n")
    try:
        contexto = contexto_tls_cliente(ca, comprobar_nombre=not args.sin_comprobar_nombre)
    except (ssl.SSLError, OSError) as error:
        parser.exit(1, f"CA no válida ({ca}): {error}\n")
    LOG.info("TLS con WM_Central (CA %s)", ca)
    return contexto


MENU = """1. Alta en WM_Registry
2. Baja en WM_Registry
3. Autenticarse de nuevo en WM_Central
4. Ver estado
0. Salir"""


def dar_de_alta(registry, ws_id, ubicacion, credenciales):
    if credenciales.credencial() is not None:
        consola.escribir("La estación ya tiene credencial. Para renovarla: baja (2) y alta (1)",
                         "amarillo")
        return
    try:
        credencial = registry.alta(ws_id, ubicacion)
    except RegistryNoResponde as error:
        consola.escribir(f"WM_Registry no responde ({error})", "rojo")
        return
    except ErrorRegistry as error:
        if error.codigo == 409:
            consola.escribir(f"{ws_id} ya está dada de alta en WM_Registry con otra credencial",
                             "rojo")
        else:
            consola.escribir(f"WM_Registry rechaza el alta: {error.texto}", "rojo")
        return
    credenciales.guardar(credencial)  # nunca se muestra: solo se guarda
    consola.escribir(f"Alta en WM_Registry correcta. Credencial guardada en {credenciales.ruta}",
                     "verde")


def dar_de_baja(registry, ws_id, credenciales):
    credencial = credenciales.credencial()
    if credencial is None:
        consola.escribir("La estación no tiene credencial: no está dada de alta", "amarillo")
        return
    try:
        registry.baja(ws_id, credencial)
    except RegistryNoResponde as error:
        consola.escribir(f"WM_Registry no responde ({error})", "rojo")
        return
    except ErrorRegistry as error:
        consola.escribir(f"WM_Registry rechaza la baja: {error.texto}", "rojo")
        if error.codigo != 401:
            return
        # 401: la credencial ya no vale en el Registry; se borra igualmente.
    credenciales.borrar()
    # La sesión actual se cierra: al volver a conectar, CENTRAL la rechazará.
    credenciales.reautenticar.set()
    consola.escribir(f"Baja en WM_Registry: {ws_id} queda sin credencial", "amarillo")


def mostrar_estado(ws_id, credenciales):
    _, clave = credenciales.clave()
    lineas = [
        f"Estación: {ws_id}",
        f"Credencial del Registry: {'sí' if credenciales.credencial() else 'no'}",
        f"Autenticada en WM_Central: {'sí' if credenciales.autenticada.is_set() else 'no'}",
        f"Clave de cifrado: {'sí' if clave else 'no'}",  # la clave nunca se muestra
    ]
    if credenciales.rechazo:
        lineas.append(f"Último rechazo de CENTRAL: {credenciales.rechazo}")
    consola.escribir("\n".join(lineas))


def menu(registry, ws_id, ubicacion, credenciales, parada):
    while not parada.is_set():
        consola.escribir(f"\n--- WM_WS_M | {ws_id} ---", "negrita")
        consola.escribir(MENU)
        opcion = consola.preguntar("Opción: ").strip()
        if opcion == "1":
            dar_de_alta(registry, ws_id, ubicacion, credenciales)
        elif opcion == "2":
            dar_de_baja(registry, ws_id, credenciales)
        elif opcion == "3":
            if credenciales.credencial() is None:
                consola.escribir("Sin credencial: primero el alta (opción 1)", "amarillo")
            else:
                credenciales.reautenticar.set()
                consola.escribir("Autenticándose de nuevo en WM_Central...")
        elif opcion == "4":
            mostrar_estado(ws_id, credenciales)
        elif opcion == "0":
            return
        elif opcion:
            consola.escribir("Opción no válida", "amarillo")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", nargs="?", default=os.getenv("WM_CENTRAL_HOST"))
    parser.add_argument("puerto", nargs="?", type=puerto,
                        default=os.getenv("WM_CENTRAL_PORT"))
    parser.add_argument("ws_id", nargs="?", default=os.getenv("WM_WS_ID"))
    parser.add_argument("ubicacion", nargs="?", default=os.getenv("WM_WS_LOCATION"))
    parser.add_argument("--timeout", type=positivo,
                        default=os.getenv("WM_SOCKET_TIMEOUT", "3"))
    parser.add_argument("--intervalo-ping", type=positivo,
                        default=os.getenv("WM_PING_INTERVAL", "2"))
    parser.add_argument("--reintento", type=positivo,
                        default=os.getenv("WM_RECONNECT_DELAY", "2"))
    parser.add_argument("--puerto-engine", type=puerto,
                        default=os.getenv("WM_ENGINE_PORT"),
                        help="Puerto donde espera al WM_WS_E. Sin él no se vigila el Engine")
    parser.add_argument("--intervalo-check", type=positivo,
                        default=os.getenv("WM_CHECK_INTERVAL", "1"))
    parser.add_argument("--ca", default=os.getenv("WM_CA_CERT"),
                        help="CA para verificar a CENTRAL (por defecto certs/ca.pem)")
    parser.add_argument("--sin-tls", action="store_true",
                        default=os.getenv("WM_SIN_TLS", "") == "1",
                        help="Conectar en claro, como en Release 1 (solo pruebas)")
    parser.add_argument("--sin-comprobar-nombre", action="store_true",
                        default=os.getenv("WM_TLS_SIN_NOMBRE", "") == "1",
                        help="No comprobar que el certificado es para ese host/IP "
                             "(certificado autofirmado sin IP, solo pruebas)")
    parser.add_argument("--registry", default=os.getenv("WM_REGISTRY_URL"),
                        help="URL de WM_Registry (por defecto https://HOST_DE_CENTRAL:8443)")
    parser.add_argument("--datos", default=os.getenv("WM_MONITOR_DATA", "data"),
                        help="Carpeta de la credencial del Registry (por defecto data)")
    parser.add_argument("--sin-seguridad", action="store_true",
                        default=os.getenv("WM_SIN_SEGURIDAD", "") == "1",
                        help="REGISTRO sin credencial, como en Release 1 (solo pruebas)")
    parser.add_argument("--verbose", action="store_true",
                        help="Mostrar también cada latido y cada reintento")
    args = parser.parse_args(argv)
    if not args.host or args.puerto is None:
        parser.error("Indica el host y puerto de CENTRAL por argumentos o variables de entorno")
    if not campo_valido(args.ws_id or "") or not campo_valido(args.ubicacion or ""):
        parser.error("ID y ubicación obligatorios, sin #, controles ni espacios en los extremos")
    # Los IDs de estación se usan siempre en mayúsculas (ws-04 = WS-04).
    args.ws_id = args.ws_id.upper()
    try:
        empaquetar(f"REGISTRO#{args.ws_id}#{args.ubicacion}")
    except ValueError as error:
        parser.error(str(error))
    consola.configurar(logging.DEBUG if args.verbose else logging.INFO)
    contexto_tls = cargar_tls(parser, args)
    credenciales = registry = None
    if not args.sin_seguridad:
        if contexto_tls is None:
            parser.exit(1, "La autenticación con credencial exige TLS: quita --sin-tls "
                           "o usa también --sin-seguridad (solo pruebas)\n")
        credenciales = Credenciales(args.ws_id, args.datos)
        registry = ClienteRegistry(args.registry or f"https://{args.host}:8443", contexto_tls)
    parada = threading.Event()

    registro_confirmado = threading.Event()
    salud = None
    if args.puerto_engine is not None:
        salud = SaludEngine()
        try:
            servidor = socket.create_server(("0.0.0.0", args.puerto_engine))
        except OSError as error:
            parser.exit(1, f"No se pudo abrir el puerto del Engine: {error}\n")
        LOG.info("Esperando al Engine en el puerto %s", args.puerto_engine)
        threading.Thread(
            target=vigilar_engine,
            args=(servidor, args.ws_id, salud, parada, registro_confirmado,
                  args.intervalo_check, args.timeout, credenciales),
            daemon=True,
        ).start()
    argumentos = (args.host, args.puerto, args.ws_id, args.ubicacion, parada,
                  args.intervalo_ping, args.timeout, args.reintento,
                  registro_confirmado, salud, contexto_tls, credenciales)
    if credenciales is None:
        # Release 1: sin menú, la sesión ocupa el hilo principal.
        for senal in (signal.SIGINT, signal.SIGTERM):
            signal.signal(senal, lambda *_: parada.set())
        return ejecutar(*argumentos)

    # Release 2: la sesión va en otro hilo y el principal atiende el menú.
    resultado = []
    sesion = threading.Thread(target=lambda: resultado.append(ejecutar(*argumentos)))
    sesion.start()
    LOG.info("WM_Registry en %s", registry.url)

    def interrumpir(*_):
        parada.set()
        raise KeyboardInterrupt  # para salir del input() del menú

    signal.signal(signal.SIGTERM, interrumpir)
    try:
        try:
            menu(registry, args.ws_id, args.ubicacion, credenciales, parada)
        except EOFError:
            # Sin teclado (Docker sin -it): la estación funciona sin menú.
            LOG.info("Sin entrada estándar: el Monitor funciona sin menú")
            while not parada.wait(1):  # con plazo para que Ctrl+C funcione en Windows
                pass
    except KeyboardInterrupt:
        pass
    finally:
        parada.set()
        sesion.join()
    return resultado[0] if resultado else 0


if __name__ == "__main__":
    raise SystemExit(main())
