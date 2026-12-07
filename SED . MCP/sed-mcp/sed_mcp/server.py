"""Servidor MCP del SED (Poder Judicial de Salta). Solo lectura."""
from __future__ import annotations

import logging
import sys
from datetime import date, timedelta

try:  # mcp >= 2
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

from .servicio import Servicio, clasificar
from .store import ahora_ms, fecha_a_ms, ms_a_fecha, ms_a_fecha_hora

logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

INSTRUCCIONES = """\
Consulta de solo lectura del Sistema de Expediente Digital (SED) del Poder Judicial de Salta,
con la cuenta del abogado. Los datos se guardan en una base local que se actualiza con `sincronizar`.
- Antes de responder sobre toda la cartera, llamá a `sincronizar` (modo auto) si la última
  sincronización tiene más de un día (lo dice `estado`).
- Una causa se identifica por CUIJ (17-00737170-0), número (737170 o 737170/21) o parte de la carátula.
- "clase" de actuación: resolucion (sentencias, autos interlocutorios, RESOLUCION), providencia
  (decretos y despachos de trámite), escrito (presentaciones; propio=true si las firmó el usuario), cedula.
- La inactividad en días hábiles es aproximada (fines de semana, feria de enero, feriados de feriados.json).
  Para caducidad de instancia, el cómputo definitivo lo hace el abogado.
- Hay causas reservadas (violencia, familia): no repitas datos personales de las partes si no hace falta.
"""

mcp = _Server("sed-salta", instructions=INSTRUCCIONES)
_svc: Servicio | None = None


def svc() -> Servicio:
    global _svc
    if _svc is None:
        _svc = Servicio()
    return _svc


def _asegurar_detalle(exp_id: str, max_edad_h: float = 12) -> None:
    r = svc().store.q("SELECT sync_detalle, sync_actuaciones FROM causas WHERE exp_id=?", (exp_id,))
    edad_limite = ahora_ms() - max_edad_h * 3600_000
    if not r or not r[0]["sync_detalle"] or r[0]["sync_detalle"] < edad_limite or not r[0]["sync_actuaciones"]:
        svc().sync_causa(exp_id)


# ------------------------------------------------------------------------------ herramientas
@mcp.tool()
def estado() -> dict:
    """Estado de la base local: causas guardadas, última sincronización y usuario."""
    s = svc().store
    n = s.q("SELECT COUNT(*) n, SUM(sync_actuaciones IS NOT NULL) sinc FROM causas WHERE es_mia=1")[0]
    ok = s.get_meta("sync_ok")
    return {
        "usuario": svc().nombre_usuario() or "(se conoce tras el primer login)",
        "causas_en_base": n["n"], "causas_sincronizadas": n["sinc"] or 0,
        "ultima_sincronizacion_completa": ms_a_fecha_hora(int(ok)) if ok else None,
        "actuaciones_en_base": s.q("SELECT COUNT(*) n FROM actuaciones")[0]["n"],
        "base_de_datos": str(s.path),
    }


@mcp.tool()
def sincronizar(modo: str = "auto", presupuesto_segundos: int = 240) -> dict:
    """Actualiza la base local desde el SED.
    modo="auto": causas nuevas, nunca leídas o con publicaciones en la Lista Diaria desde la última vez.
    modo="completo": relee todas las causas (lento: ~4 consultas por causa).
    Si devuelve pendientes > 0, volvé a llamarla."""
    if modo not in ("auto", "completo"):
        raise ValueError("modo debe ser 'auto' o 'completo'")
    return svc().sincronizar(modo, presupuesto_seg=max(30, min(presupuesto_segundos, 600)))


@mcp.tool()
def listar_causas(estado: str | None = None, texto: str | None = None, fuero: str | None = None,
                  solo_reservadas: bool = False, limite: int = 50) -> dict:
    """Lista tus causas desde la base local. Filtros opcionales: estado (EN TRAMITE, ARCHIVO,
    ARCHIVADO, MIGRACION...), texto (en carátula, CUIJ o juzgado), fuero, solo_reservadas."""
    sql, p = "SELECT * FROM causas WHERE es_mia=1", []
    if estado:
        sql += " AND UPPER(estado) LIKE ?"; p.append(f"%{estado.upper()}%")
    if texto:
        sql += " AND (caratula LIKE ? OR cuij LIKE ? OR organismo LIKE ?)"; p += [f"%{texto}%"] * 3
    if fuero:
        sql += " AND fuero LIKE ?"; p.append(f"%{fuero}%")
    if solo_reservadas:
        sql += " AND es_privado=1"
    rows = svc().store.q(sql + " ORDER BY COALESCE(ultimo_movimiento,0) DESC", p)
    return {"total": len(rows), "causas": [svc().causa_dict(r) for r in rows[:limite]]}


@mcp.tool()
def buscar_causa(identificador: str) -> dict:
    """Busca una causa en el SED (no solo las tuyas) por número, CUIJ o carátula y devuelve su ficha."""
    exp_id = svc().resolver(identificador)
    _asegurar_detalle(exp_id)
    return ficha_causa(exp_id)


@mcp.tool()
def ficha_causa(causa: str, incluir_partes: bool = False) -> dict:
    """Ficha de una causa: datos, estado, juez, ubicación, inactividad y últimas 5 actuaciones."""
    s = svc()
    exp_id = s.resolver(causa)
    _asegurar_detalle(exp_id)
    c = s.store.q("SELECT * FROM causas WHERE exp_id=?", (exp_id,))[0]
    acts = s.store.q("SELECT * FROM actuaciones WHERE exp_id=? ORDER BY COALESCE(fecha_firma,fecha_pub) DESC LIMIT 5", (exp_id,))
    out = s.causa_dict(c) | {"inactividad": s.inactividad(exp_id), "ultimas_actuaciones": [s.act_dict(a) for a in acts]}
    if incluir_partes:
        out["partes"] = [
            {"nombre": p.get("nombreApellido"), "vinculo": p.get("vinculo"),
             "representantes": [f"{r.get('nombreApellido')} ({r.get('vinculo')})" for r in p.get("representantes") or []]}
            for p in s.client.partes(exp_id)
        ]
    return out


@mcp.tool()
def actuaciones(causa: str, clase: str = "todas", desde: str | None = None, limite: int = 30) -> dict:
    """Actuaciones de una causa, de la más nueva a la más vieja.
    clase: todas | resolucion | providencia | escrito | escrito_propio | cedula. desde: DD/MM/AAAA."""
    s = svc()
    exp_id = s.resolver(causa)
    _asegurar_detalle(exp_id, max_edad_h=2)
    rows = s.store.q("SELECT * FROM actuaciones WHERE exp_id=? ORDER BY COALESCE(fecha_firma,fecha_pub) DESC", (exp_id,))
    if desde:
        lim = fecha_a_ms(desde)
        rows = [a for a in rows if (a["fecha_firma"] or a["fecha_pub"] or 0) >= lim]
    items = [s.act_dict(a) for a in rows]
    if clase == "escrito_propio":
        items = [a for a in items if a["propio"]]
    elif clase != "todas":
        items = [a for a in items if a["clase"] == clase]
    return {"causa": s.causa_dict(s.store.q("SELECT * FROM causas WHERE exp_id=?", (exp_id,))[0])["expediente"],
            "total": len(items), "actuaciones": items[:limite]}


def _transversal(clase: str, dias: int, causa: str | None, solo_propios: bool, limite: int) -> dict:
    s = svc()
    lim = ahora_ms() - dias * 86400_000
    sql = """SELECT a.*, c.caratula, c.cuij, c.tipo AS ctipo, c.numero AS cnum, c.anio AS canio, c.es_privado
             FROM actuaciones a JOIN causas c USING(exp_id)
             WHERE COALESCE(a.fecha_firma,a.fecha_pub) >= ?"""
    p: list = [lim]
    if causa:
        sql += " AND a.exp_id=?"; p.append(s.resolver(causa))
    rows = s.store.q(sql + " ORDER BY COALESCE(a.fecha_firma,a.fecha_pub) DESC", p)
    out = []
    for a in rows:
        d = s.act_dict(a)
        if d["clase"] != clase or (solo_propios and not d["propio"]):
            continue
        d["expediente"] = f"{a['ctipo'] or ''} {a['cnum'] or ''}/{a['canio'] or ''}".strip()
        d["caratula"] = a["caratula"]
        out.append(d)
    return {"desde": ms_a_fecha(lim), "total": len(out), "items": out[:limite],
            "aviso": "Datos de la base local; si hace más de un día que no sincronizás, llamá a sincronizar."}


@mcp.tool()
def ultimas_presentaciones(dias: int = 30, causa: str | None = None, solo_propias: bool = True, limite: int = 50) -> dict:
    """Escritos presentados en los últimos N días (por defecto solo los tuyos), en todas tus causas o en una."""
    return _transversal("escrito", dias, causa, solo_propias, limite)


@mcp.tool()
def resoluciones(dias: int = 30, causa: str | None = None, incluir_providencias: bool = False, limite: int = 50) -> dict:
    """Resoluciones (sentencias, autos interlocutorios) de los últimos N días. Con incluir_providencias
    también trae decretos y despachos de mero trámite."""
    r = _transversal("resolucion", dias, causa, False, limite)
    if incluir_providencias:
        p = _transversal("providencia", dias, causa, False, limite)
        r["items"] = sorted(r["items"] + p["items"], key=lambda x: x["fecha"][6:] + x["fecha"][3:5] + x["fecha"][:2], reverse=True)[:limite]
        r["total"] += p["total"]
    return r


@mcp.tool()
def causas_sin_movimiento(dias_minimos: int = 90, estado: str = "EN TRAMITE", limite: int = 50) -> dict:
    """Causas sin actos procesales (escritos, despachos, cédulas) hace al menos N días corridos,
    ordenadas de la más quieta a la menos. Muestra también último escrito propio, último despacho
    y último movimiento interno (pases de mesa/casilla, que no impulsan el proceso)."""
    s = svc()
    rows = s.store.q("SELECT * FROM causas WHERE es_mia=1 AND sync_actuaciones IS NOT NULL AND UPPER(COALESCE(estado,'')) LIKE ?",
                     (f"%{estado.upper()}%",))
    out = []
    for c in rows:
        inc = s.inactividad(c["exp_id"])
        if inc["dias_corridos_sin_actos"] is None or inc["dias_corridos_sin_actos"] >= dias_minimos:
            d = s.causa_dict(c)
            out.append({k: d[k] for k in ("expediente", "cuij", "caratula", "juzgado", "estado")} | inc)
    out.sort(key=lambda x: -(x["dias_corridos_sin_actos"] if x["dias_corridos_sin_actos"] is not None else 10**6))
    sin_sync = s.store.q("SELECT COUNT(*) n FROM causas WHERE es_mia=1 AND sync_actuaciones IS NULL")[0]["n"]
    return {"total": len(out), "causas": out[:limite],
            "causas_sin_sincronizar": sin_sync,
            "aviso": "Días hábiles aproximados. Plazos de caducidad (art. 310 CPCC Salta) a verificar por el abogado."}


@mcp.tool()
def lista_diaria(desde: str | None = None, limite: int = 100) -> dict:
    """Publicaciones de la Lista Diaria en tus causas desde una fecha (DD/MM/AAAA; por defecto, ayer).
    Consulta en vivo al SED."""
    s = svc()
    desde_ms = fecha_a_ms(desde) if desde else fecha_a_ms((date.today() - timedelta(days=1)).strftime("%d/%m/%Y"))
    items = []
    for page in range(20):
        data = s.client.lista_diaria_pagina(desde_ms, page=page, size=50)
        cont = (data or {}).get("content") or []
        items += cont
        if not cont or data.get("last", True) or len(items) >= limite:
            break
    out = []
    for a in items[:limite]:
        exp = str(a.get("preExpId"))
        c = s.store.q("SELECT caratula, cuij FROM causas WHERE exp_id=?", (exp,))
        row = {"es_cedula": 0, "es_escrito": 0, "tipo": a.get("tipo"), "titulo": a.get("titulo"), "es_despacho": 1}
        out.append({
            "publicada": ms_a_fecha(a.get("fechaPub")), "firmada": ms_a_fecha(a.get("fechaFirma")),
            "titulo": (a.get("titulo") or "").strip(), "clase_estimada": clasificar(row),
            "firmantes": a.get("firmantes"), "juzgado": a.get("organismo"),
            "cuij": a.get("cuij") or (c[0]["cuij"] if c else None),
            "caratula": c[0]["caratula"] if c else None, "act_id": a.get("actId"), "exp_id": exp,
        })
    return {"desde": ms_a_fecha(desde_ms), "total": len(out), "publicaciones": out}


@mcp.tool()
def movimientos(causa: str, limite: int = 20) -> dict:
    """Movimientos internos de una causa (pases entre mesa de entradas, secretaría, despacho, lista). En vivo."""
    s = svc()
    exp_id = s.resolver(causa)
    data = s.client.movimientos_pagina(exp_id, 0, min(limite, 50))
    return {"total": (data or {}).get("totalElements"), "movimientos": [
        {"fecha": ms_a_fecha_hora(m.get("fecha")), "descripcion": m.get("descripcion"), "motivo": m.get("motivo"),
         "origen": m.get("origenDescr", "").replace("\r\n", " "), "destino": m.get("destinoDescr", "").replace("\r\n", " "),
         "dias": m.get("tiempo")}
        for m in (data or {}).get("content", [])
    ]}


@mcp.tool()
def mis_escritos_y_cedulas(causa: str) -> dict:
    """Estado de tus escritos (enviado, cargo, aceptado/observado) y de tus cédulas en una causa. En vivo."""
    s = svc()
    exp_id = s.resolver(causa)
    return {
        "escritos": [{k: e.get(k) for k in ("numero", "titulo", "estado", "envio", "cargo", "escritoObsJuzgado")}
                     for e in s.client.mis_escritos(exp_id)],
        "cedulas": [{k: c.get(k) for k in ("numero", "titulo", "estadoCedulaDescripcion", "presenta", "fechaLectura", "electronica")}
                    for c in s.client.mis_cedulas(exp_id)],
    }


@mcp.tool()
def vistas_y_prestamos() -> dict:
    """Préstamos y vistas a organismos externos registrados a tu nombre. En vivo."""
    s = svc()
    out = []
    for v in s.client.vistas():
        c = s.store.q("SELECT caratula, cuij FROM causas WHERE exp_id=?", (str(v.get("preExpId")),))
        out.append({"fecha": ms_a_fecha(v.get("fecha")), "descripcion": v.get("descripcion"),
                    "cuij": c[0]["cuij"] if c else None, "caratula": c[0]["caratula"] if c else None,
                    "exp_id": v.get("preExpId")})
    return {"total": len(out), "vistas": out}


@mcp.tool()
def leer_documento(causa: str, act_id: str, max_caracteres: int = 15000, desde_caracter: int = 0) -> dict:
    """Descarga el PDF de una actuación y devuelve su texto (queda guardado en la base local).
    Usá desde_caracter para leer documentos largos por partes."""
    s = svc()
    exp_id = s.resolver(causa)
    texto, paginas = s.texto_documento(exp_id, str(act_id))
    fin = desde_caracter + max_caracteres
    return {"act_id": act_id, "paginas": paginas, "largo_total": len(texto),
            "texto": texto[desde_caracter:fin], "continua": fin < len(texto)}


@mcp.tool()
def resumen_cartera() -> dict:
    """Totales de la cartera: por estado, fuero y juzgado, más actividad de los últimos 30 días."""
    s = svc().store
    agrupar = lambda col: {r["k"] or "(sin dato)": r["n"] for r in s.q(
        f"SELECT {col} k, COUNT(*) n FROM causas WHERE es_mia=1 GROUP BY {col} ORDER BY n DESC")}
    lim = ahora_ms() - 30 * 86400_000
    acts = s.q("SELECT * FROM actuaciones WHERE COALESCE(fecha_firma,fecha_pub)>=?", (lim,))
    por_clase: dict[str, int] = {}
    for a in acts:
        k = clasificar(a)
        por_clase[k] = por_clase.get(k, 0) + 1
    return {"por_estado": agrupar("estado"), "por_fuero": agrupar("fuero"),
            "por_juzgado": dict(list(agrupar("organismo").items())[:15]),
            "reservadas": s.q("SELECT COUNT(*) n FROM causas WHERE es_mia=1 AND es_privado=1")[0]["n"],
            "actuaciones_ultimos_30_dias": por_clase}


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
