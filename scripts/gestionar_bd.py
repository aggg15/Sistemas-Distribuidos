"""Altas de operarios y estaciones y consulta de los datos persistentes de CENTRAL."""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.base_datos import BaseDatos, RUTA_BD  # noqa: E402
from common.fechas import fecha_madrid  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=os.getenv("WM_DB_PATH", RUTA_BD))
    acciones = parser.add_subparsers(dest="accion", required=True)
    alta = acciones.add_parser("operario", help="Crear o actualizar un operario")
    alta.add_argument("id")
    alta.add_argument("nombre")
    # Solo las estaciones dadas de alta pueden autenticarse en CENTRAL.
    estacion = acciones.add_parser("estacion", help="Dar de alta una estación o cambiar su ubicación")
    estacion.add_argument("id")
    estacion.add_argument("ubicacion")
    for accion in ("operarios", "estaciones", "riegos"):
        acciones.add_parser(accion, help=f"Listar {accion} guardados")
    # Las estaciones se listan sin credencial ni clave: solo si las tienen.
    auditoria = acciones.add_parser("auditoria", help="Últimos eventos de auditoría")
    auditoria.add_argument("--limite", type=int, default=50)
    # dest propio: args.accion ya es el subcomando (operario, auditoria...).
    auditoria.add_argument("--accion", dest="filtro_accion",
                           help="Solo esta acción (p. ej. AUTH_KO)")
    auditoria.add_argument("--ws", help="Solo los eventos de esta estación u origen")
    auditoria.add_argument("--desde", help="Desde esta fecha ISO 8601 (p. ej. 2026-12-01)")
    args = parser.parse_args(argv)
    try:
        bd = BaseDatos(args.db)
        if args.accion == "operario":
            bd.guardar_operario(args.id, args.nombre)
            print(f"Operario guardado: {args.id}")
        elif args.accion == "estacion":
            # Mismo criterio que el Monitor: los IDs de estación en mayúsculas.
            bd.registrar_estacion(args.id.upper(), args.ubicacion)
            print(f"Estación dada de alta: {args.id.upper()} | {args.ubicacion}")
        else:
            listar = {"operarios": bd.listar_operarios,
                      "estaciones": bd.listar_estaciones, "riegos": bd.listar_riegos,
                      "auditoria": lambda: bd.listar_auditoria(
                          limite=args.limite, accion=args.filtro_accion, origen_id=args.ws,
                          desde=args.desde)}
            datos = listar[args.accion]()
            for fila in datos:
                for campo in ("ultima_conexion", "inicio", "fin", "fecha_alta", "fecha_baja",
                              "clave_emitida", "fecha"):
                    if fila.get(campo) is not None:
                        fila[campo] = fecha_madrid(fila[campo])
            print(json.dumps(datos, ensure_ascii=False, indent=2))
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"Error de base de datos: {error}\n")


if __name__ == "__main__":
    main()
