"""Busca textos sensibles en los bytes de las capturas (sin imprimir la credencial)."""
import json, pathlib, sys
cap, cred_file = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
raw = cred_file.read_text().strip()
try:
    credencial = json.loads(raw).get("credencial", raw)
except (ValueError, AttributeError):
    credencial = raw
buscados = {"ID de la estación (WS-07)": b"WS-07", "Ubicación (Huerto Norte)": b"Huerto Norte",
            "Mensaje REGISTRO#": b"REGISTRO#", "Mensaje AUTENTICAR#": b"AUTENTICAR#",
            "Ruta /registry/v1/estaciones": b"/registry/v1/estaciones", "Campo \"credencial\"": b"credencial",
            f"Credencial real de WS-07 ({len(credencial)} caracteres, no se muestra)": credencial.encode()}
for pcap in sorted(cap.glob("m1_*.pcap")):
    datos = pcap.read_bytes()
    print(f"{pcap.name} ({len(datos)} bytes)")
    for nombre, patron in buscados.items():
        print(f"  {nombre:<62} {datos.count(patron)} apariciones")
