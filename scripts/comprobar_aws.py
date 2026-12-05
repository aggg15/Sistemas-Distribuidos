"""Comprueba desde un PC del laboratorio que la parte cloud responde (Issue #28).

    python scripts/comprobar_aws.py IP_AWS
    python scripts/comprobar_aws.py IP_AWS --ca certs/ca.pem

Solo hace consultas que no cambian nada:

- Kafka (9092): conexión TCP.
- CENTRAL (9999): handshake TLS validando el certificado con la CA del proyecto
  (y que incluye IP_AWS). No se envía ningún mensaje del protocolo.
- API_Central (8080): GET /api/v1/estado.
- WM_Registry (8443): GET / por HTTPS, también validado con la CA.
- Front (8000): GET /salud.

Sale con código 0 si todo responde y 1 si algo falla, indicando qué revisar
(regla del grupo de seguridad, contenedor parado, certificado de otra IP...).
"""

import argparse
import json
from pathlib import Path
import socket
import ssl
import sys
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.seguridad import contexto_tls_cliente  # noqa: E402

TIMEOUT_S = 5


def tcp(ip, puerto):
    with socket.create_connection((ip, puerto), TIMEOUT_S):
        return "acepta conexiones"


def tls(ip, puerto, contexto):
    with socket.create_connection((ip, puerto), TIMEOUT_S) as conexion:
        with contexto.wrap_socket(conexion, server_hostname=ip) as segura:
            return f"{segura.version()}, certificado válido para {ip}"


def http_json(url, contexto=None):
    peticion = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(peticion, timeout=TIMEOUT_S, context=contexto) as respuesta:
        return json.loads(respuesta.read())


def comprobaciones(ip, contexto):
    """(nombre, puerto, función que devuelve un texto o lanza una excepción, qué revisar)."""
    def api():
        datos = http_json(f"http://{ip}:8080/api/v1/estado")
        kafka = "con Kafka" if datos.get("kafka", {}).get("conectado") else "SIN Kafka"
        return f"{datos.get('total_estaciones', '?')} estaciones, CENTRAL {kafka}"

    def registry():
        return f"servicio {http_json(f'https://{ip}:8443/', contexto).get('servicio')} por HTTPS"

    def front():
        return f"{http_json(f'http://{ip}:8000/salud').get('servicio')} responde"

    return [
        ("Kafka", 9092, lambda: tcp(ip, 9092), "regla 9092 y contenedor wm-kafka"),
        ("CENTRAL (TLS)", 9999, lambda: tls(ip, 9999, contexto),
         "regla 9999, contenedor central y certificado emitido para esta IP"),
        ("API_Central", 8080, api, "regla 8080 y contenedor central"),
        ("WM_Registry", 8443, registry, "regla 8443, contenedor registry y certificado"),
        ("Front", 8000, front, "regla 8000 y contenedor front"),
    ]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ip", help="IP pública (Elastic IP) de la instancia de AWS")
    parser.add_argument("--ca", default="certs/ca.pem", help="CA del proyecto (certs/ca.pem)")
    args = parser.parse_args(argv)
    if not Path(args.ca).is_file():
        parser.exit(1, f"No existe {args.ca}: copia certs/ca.pem de la instancia a este PC\n")
    contexto = contexto_tls_cliente(args.ca)

    fallos = 0
    for nombre, puerto, comprobar, revisar in comprobaciones(args.ip, contexto):
        try:
            resultado = comprobar()
        except ssl.SSLCertVerificationError as error:
            fallos += 1
            print(f"[KO] {nombre:<14} {puerto:>5}  certificado no válido ({error.verify_message}). "
                  f"Revisa: {revisar}")
        except (OSError, ValueError, urllib.error.URLError) as error:
            fallos += 1
            motivo = getattr(error, "reason", None) or error
            print(f"[KO] {nombre:<14} {puerto:>5}  {motivo}. Revisa: {revisar}")
        else:
            print(f"[OK] {nombre:<14} {puerto:>5}  {resultado}")
    print()
    print("Todo responde." if fallos == 0 else f"{fallos} comprobación(es) fallida(s).")
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main())
