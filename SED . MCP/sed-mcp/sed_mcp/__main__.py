"""Uso:
  python -m sed_mcp                 inicia el servidor MCP (stdio)
  python -m sed_mcp credenciales    guarda CUIT y contraseña en el Administrador de credenciales de Windows
  python -m sed_mcp probar          prueba el login y cuenta tus causas
  python -m sed_mcp sincronizar [--completo]   carga/actualiza la base local sin límite de tiempo
"""
from __future__ import annotations

import getpass
import json
import sys


def main() -> None:
    args = sys.argv[1:]
    cmd = args[0] if args else "servidor"
    if cmd in ("servidor", "serve"):
        from .server import main as run
        run()
    elif cmd == "credenciales":
        from .auth import guardar_credenciales
        cuit = input("CUIT (sin guiones): ").strip()
        pwd = getpass.getpass("Contraseña del SED (no se muestra): ")
        guardar_credenciales(cuit, pwd)
        print("Guardado en el Administrador de credenciales de Windows (servicio 'sed-mcp-salta').")
    elif cmd == "probar":
        from .client import SedClient
        c = SedClient()
        c.auth.bearer()
        print("Login OK como:", c.auth.nombre_usuario or "(sin nombre en el token)")
        data = c.lista({"causas": "1"}, 0, 1)
        print("Mis causas:", data.get("totalElements"))
        import time
        from datetime import datetime
        desde = int((time.time() - 7 * 86400) * 1000)
        ld = c.lista_diaria_pagina(desde, 0, 50)
        fechas = sorted({datetime.fromtimestamp(a["fechaPub"] / 1000).strftime("%d/%m") for a in ld.get("content", []) if a.get("fechaPub")})
        print(f"Lista Diaria últimos 7 días: {ld.get('totalElements')} publicaciones; fechas: {', '.join(fechas) or '-'}")
        print("  (si solo aparece la fecha de hoy, avisá: el filtro de fecha no se está respetando)")
    elif cmd == "sincronizar":
        from .servicio import Servicio
        s = Servicio()
        modo = "completo" if "--completo" in args else "auto"
        while True:
            r = s.sincronizar(modo, presupuesto_seg=10**9)
            print(json.dumps(r, ensure_ascii=False, indent=1))
            if r["pendientes"] == 0:
                break
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
