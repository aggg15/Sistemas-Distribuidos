"""Primitivas de seguridad de Release 2 (docs/release2/ARCHITECTURE.md §4, D1–D3).

- Credenciales de WM_Registry: aleatorias, guardadas solo como hash PBKDF2.
- Cifrado simétrico de mensajes: AES-256-GCM (cifrado autenticado), una clave por WS.
- Contextos TLS para HTTPS del Registry y los sockets CENTRAL ↔ Monitor.

Las credenciales y el hash solo usan la biblioteca estándar. El cifrado necesita
`cryptography` (requirements.txt): se importa al usarlo para que el resto de
módulos funcione aunque no esté instalado.
"""

import base64
import hashlib
import hmac
import json
import secrets
import ssl
import time

ITERACIONES_PBKDF2 = 200_000
BYTES_SAL = 16
ALGORITMO_HASH = "pbkdf2_sha256"


class MensajeNoValido(Exception):
    """Token manipulado, cifrado con otra clave, caducado, clave mal formada o
    contenido no válido."""


# --- Credenciales -----------------------------------------------------------

def generar_credencial():
    """Credencial de 256 bits en base64 URL (43 caracteres, sin '#')."""
    return secrets.token_urlsafe(32)


def _b64(datos):
    return base64.urlsafe_b64encode(datos).decode("ascii").rstrip("=")


def _desde_b64(texto):
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def hash_credencial(credencial, iteraciones=ITERACIONES_PBKDF2):
    """Devuelve 'pbkdf2_sha256$iteraciones$sal$hash'. Cada llamada usa una sal nueva."""
    if not credencial:
        raise ValueError("Credencial vacía")
    sal = secrets.token_bytes(BYTES_SAL)
    resumen = hashlib.pbkdf2_hmac("sha256", credencial.encode("utf-8"), sal, iteraciones)
    return f"{ALGORITMO_HASH}${iteraciones}${_b64(sal)}${_b64(resumen)}"


def verificar_credencial(credencial, almacenado):
    """True si la credencial corresponde al hash. False ante cualquier dato mal formado."""
    if not credencial or not almacenado:
        return False
    try:
        algoritmo, iteraciones, sal, esperado = almacenado.split("$")
        if algoritmo != ALGORITMO_HASH:
            return False
        resumen = hashlib.pbkdf2_hmac("sha256", credencial.encode("utf-8"),
                                      _desde_b64(sal), int(iteraciones))
        # Comparación en tiempo constante: no revela cuántos bytes coinciden.
        return hmac.compare_digest(resumen, _desde_b64(esperado))
    except (ValueError, TypeError):
        return False


# --- Cifrado simétrico de mensajes (AES-256-GCM) ----------------------------
#
# AES es el estándar de cifrado simétrico (temario: DES, 3DES y AES son los
# algoritmos de bloque; DES es inseguro y 3DES lento). Se usa en modo GCM, que
# además de cifrar autentica: un mensaje alterado o cifrado con otra clave se
# detecta y se rechaza (integridad), sin necesitar un HMAC aparte.
#
# Token (texto base64 URL):  versión(1) | instante(8) | nonce(12) | cifrado + etiqueta(16)
#   - versión e instante no van cifrados, pero sí autenticados (datos asociados):
#     nadie puede cambiar el instante para saltarse el ttl.
#   - nonce: 96 bits aleatorios nuevos en cada mensaje (tamaño recomendado para GCM).

VERSION_TOKEN = 1
BYTES_CLAVE = 32           # AES-256
BYTES_NONCE = 12
BYTES_ETIQUETA = 16
DESFASE_RELOJ_S = 60       # margen para relojes algo adelantados


def _aes(clave):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # requirements.txt
    try:
        bruta = _desde_b64(clave) if isinstance(clave, str) else None
    except (ValueError, TypeError):
        bruta = None
    if bruta is None or len(bruta) != BYTES_CLAVE:
        raise MensajeNoValido("Clave de cifrado no válida (se esperan 32 bytes en base64)")
    return AESGCM(bruta)


def _b64_con_relleno(datos):
    # Con «=» final: es lo que espera base64.urlsafe_b64decode (y el formato de
    # las claves que ya hay guardadas en la BD).
    return base64.urlsafe_b64encode(datos).decode("ascii")


def generar_clave():
    """Clave AES-256 nueva: 32 bytes aleatorios en base64 URL (texto de 44 caracteres)."""
    return _b64_con_relleno(secrets.token_bytes(BYTES_CLAVE))


def _cabecera(instante):
    return VERSION_TOKEN.to_bytes(1, "big") + int(instante).to_bytes(8, "big")


def cifrar(clave, mensaje, ahora=None):
    """Cifra un diccionario JSON con AES-256-GCM. Devuelve el token como texto."""
    if not isinstance(mensaje, dict):
        raise TypeError("Solo se cifran mensajes JSON (diccionarios)")
    datos = json.dumps(mensaje, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    cabecera = _cabecera(time.time() if ahora is None else ahora)
    nonce = secrets.token_bytes(BYTES_NONCE)
    return _b64_con_relleno(cabecera + nonce + _aes(clave).encrypt(nonce, datos, cabecera))


def descifrar(clave, token, ttl=None, ahora=None):
    """Descifra y valida un token. ttl: segundos máximos de antigüedad (None = sin límite).

    Cualquier fallo (clave errónea, manipulación, caducidad, JSON inválido o
    que no sea un objeto) lanza MensajeNoValido y nunca devuelve datos parciales.
    """
    from cryptography.exceptions import InvalidTag
    if not isinstance(token, str) or not token:
        raise MensajeNoValido("Token vacío o no textual")
    aes = _aes(clave)
    try:
        bruto = _desde_b64(token)
    except (ValueError, TypeError) as error:
        raise MensajeNoValido("Token no válido") from error
    inicio_cifrado = 9 + BYTES_NONCE
    if len(bruto) < inicio_cifrado + BYTES_ETIQUETA or bruto[0] != VERSION_TOKEN:
        raise MensajeNoValido("Token no válido")
    cabecera, nonce = bruto[:9], bruto[9:inicio_cifrado]
    try:
        # La etiqueta de GCM cubre el cifrado y la cabecera: si algo cambió, falla.
        datos = aes.decrypt(nonce, bruto[inicio_cifrado:], cabecera)
    except InvalidTag as error:
        raise MensajeNoValido("Token no válido, manipulado o de otra clave") from error
    if ttl is not None:
        instante = int.from_bytes(cabecera[1:], "big")
        ahora = time.time() if ahora is None else ahora
        if ahora - instante > ttl or instante - ahora > DESFASE_RELOJ_S:
            raise MensajeNoValido("Token caducado")
    try:
        mensaje = json.loads(datos.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise MensajeNoValido("El contenido descifrado no es JSON") from error
    if not isinstance(mensaje, dict):
        raise MensajeNoValido("El contenido descifrado no es un objeto JSON")
    return mensaje


# --- TLS --------------------------------------------------------------------

def contexto_tls_servidor(certificado, clave_privada):
    """Contexto para Registry (HTTPS) y CENTRAL (sockets). TLS 1.2 como mínimo."""
    contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    contexto.minimum_version = ssl.TLSVersion.TLSv1_2
    contexto.load_cert_chain(certificado, clave_privada)
    return contexto


def contexto_tls_cliente(ca, comprobar_nombre=True):
    """Contexto para Monitor, WM_W y Front: solo confía en la CA del proyecto.

    El certificado del servidor siempre se verifica. comprobar_nombre=False
    solo desactiva la comparación con el nombre o IP, para pruebas locales
    con un certificado emitido para otra dirección.
    """
    contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    contexto.minimum_version = ssl.TLSVersion.TLSv1_2
    contexto.load_verify_locations(cafile=str(ca))
    contexto.check_hostname = comprobar_nombre
    contexto.verify_mode = ssl.CERT_REQUIRED
    return contexto
