"""Cliente HTTP de solo lectura para la API del SED (/iol-api/api/)."""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Iterator

import httpx

from .auth import BASE, USER_AGENT, KeycloakAuth

log = logging.getLogger("sed_mcp.client")
API = f"{BASE}/iol-api/api/"

# Únicos endpoints que el MCP puede llamar. Todo lo que firma, borra, presenta
# o marca como leído queda afuera a propósito.
GET_PERMITIDOS = {
    "expedientes/encabezado", "expedientes/ficha", "expedientes/ultimaAccion",
    "expedientes/ultimoMovimiento", "expedientes/orgRadicacionActual", "expedientes/causa",
    "expedientes/partes", "expedientes/relacionados", "expedientes/movimientos",
    "expedientes/escritos", "expedientes/cedulas", "expedientes/actuaciones",
    "expedientes/actuaciones/pdf", "expedientes/actuaciones/adjuntos",
    "expedientes/escritos/pdf", "expedientes/listadoMovimientos", "expedientes/listadoVistas",
    "cedula/getMisCedulas", "novedad/cantidadNovedades", "novedad/getNovedades",
    "ui/getDistritoFuero", "ui/perfilUsuario",
}
POST_PERMITIDOS = {"expedientes/lista", "expedientes/listaDespacho"}


class SedError(RuntimeError):
    pass


class SedClient:
    def __init__(self, auth: KeycloakAuth | None = None, pausa: float = 0.35, timeout: float = 60):
        self.auth = auth or KeycloakAuth()
        self.pausa = pausa
        self._ultimo = 0.0
        self._lock = threading.Lock()
        self._http = httpx.Client(base_url=API, timeout=timeout, headers={
            "User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*",
        })

    # -- transporte ----------------------------------------------------------
    def _throttle(self) -> None:
        with self._lock:
            espera = self._ultimo + self.pausa - time.monotonic()
            if espera > 0:
                time.sleep(espera)
            self._ultimo = time.monotonic()

    def _request(self, method: str, path: str, *, params=None, body=None, binario=False) -> Any:
        permitidos = GET_PERMITIDOS if method == "GET" else POST_PERMITIDOS
        if path not in permitidos:
            raise SedError(f"Endpoint no permitido (solo lectura): {method} {path}")
        for intento in range(3):
            self._throttle()
            headers = {"Authorization": "bearer " + self.auth.bearer(forzar=intento == 1)}
            try:
                r = self._http.request(method, path, params=params, json=body, headers=headers)
            except httpx.TransportError as e:
                log.warning("error de red en %s: %s", path, e)
                time.sleep(2 * (intento + 1))
                continue
            if r.status_code == 401 and intento == 0:
                continue  # token vencido: forzar login y reintentar
            if r.status_code in (429, 502, 503, 504):
                time.sleep(3 * (intento + 1))
                continue
            if r.status_code >= 400:
                raise SedError(f"SED respondió {r.status_code} en {path}: {r.text[:200]}")
            if binario:
                return r.content
            if not r.content:
                return None
            data = r.json()
            if isinstance(data, dict) and "error" in data and "code" in data and len(data) <= 3:
                raise SedError(f"SED error {data.get('code')}: {data.get('error')}")
            return data
        raise SedError(f"No pude completar {method} {path} tras varios intentos.")

    def get(self, path: str, **params) -> Any:
        return self._request("GET", path, params=params)

    # -- paginación ------------------------------------------------------------
    @staticmethod
    def paginar(fn, size: int = 50, max_paginas: int = 200) -> Iterator[dict]:
        for page in range(max_paginas):
            data = fn(page, size)
            content = (data or {}).get("content") or []
            yield from content
            if not content or data.get("last", True):
                break

    # -- causas ----------------------------------------------------------------
    def lista(self, filtro: dict, page: int = 0, size: int = 50, tipo: str = "CAU") -> dict:
        return self._request("POST", "expedientes/lista", body={
            "filter": json.dumps(filtro), "tipoBusqueda": tipo, "page": page, "size": size,
        })

    def mis_causas(self) -> Iterator[dict]:
        return self.paginar(lambda p, s: self.lista({"causas": "1"}, p, s))

    def buscar(self, identificador: str) -> list[dict]:
        return list(self.paginar(lambda p, s: self.lista({"identificador": identificador}, p, s), max_paginas=3))

    def encabezado(self, exp_id: str) -> dict:
        return self.get("expedientes/encabezado", expId=exp_id)

    def ficha(self, exp_id: str) -> dict:
        return self.get("expedientes/ficha", expId=exp_id)

    def ultima_accion(self, exp_id: str) -> dict:
        return self.get("expedientes/ultimaAccion", expId=exp_id)

    def partes(self, exp_id: str) -> list[dict]:
        return list(self.paginar(lambda p, s: self.get("expedientes/partes", expId=exp_id, page=p, size=s)))

    def relacionados(self, exp_id: str) -> list[dict]:
        data = self.get("expedientes/relacionados", expId=exp_id, page=0, size=50)
        return data if isinstance(data, list) else (data or {}).get("content", [])

    def movimientos_pagina(self, exp_id: str, page: int = 0, size: int = 50) -> dict:
        return self.get("expedientes/movimientos", expId=exp_id, page=page, size=size)

    def actuaciones_pagina(self, exp_id: str, page: int = 0, size: int = 50,
                           despachos=True, escritos=True, cedulas=True) -> dict:
        filtro = {"cedulas": cedulas, "escritos": escritos, "despachos": despachos, "expId": exp_id}
        return self.get("expedientes/actuaciones", filtro=json.dumps(filtro), page=page, size=size)

    def mis_escritos(self, exp_id: str) -> list[dict]:
        return list(self.paginar(lambda p, s: self.get("expedientes/escritos", expId=exp_id, page=p, size=s)))

    def mis_cedulas(self, exp_id: str) -> list[dict]:
        return list(self.paginar(lambda p, s: self.get("cedula/getMisCedulas", expId=exp_id, page=p, size=s)))

    # -- documentos --------------------------------------------------------------
    def actuacion_pdf(self, act_id: str, org: str, exp_id: str) -> bytes:
        return self._request("GET", "expedientes/actuaciones/pdf",
                             params={"actId": act_id, "org": org, "expId": exp_id}, binario=True)

    # -- vistas transversales ---------------------------------------------------
    def lista_diaria_pagina(self, desde_ms: int, page: int = 0, size: int = 50, solo_mias: bool = True) -> dict:
        filtro = {"fechaDesde": desde_ms, "lDiariaFechaDefault": False}
        return self._request("POST", "expedientes/listaDespacho", body={
            "orden": "actual", "filter": json.dumps(filtro), "tipoBusqueda": "DES",
            "page": page, "size": size, "causas": "1" if solo_mias else "0",
        })

    def vistas(self) -> list[dict]:
        f = json.dumps({"orden": "actual", "causas": "0"})
        return list(self.paginar(lambda p, s: self.get("expedientes/listadoVistas", filtro=f, page=p, size=s)))

    def notas(self, desde_ms: int, hasta_ms: int) -> list[dict]:
        f = json.dumps({"orden": "actual", "causas": "1", "fechaDesde": desde_ms, "fechaHasta": hasta_ms})
        return list(self.paginar(lambda p, s: self.get("expedientes/listadoMovimientos", filtro=f, page=p, size=s)))
