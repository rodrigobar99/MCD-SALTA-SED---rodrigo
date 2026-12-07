"""Lógica de negocio: sincronización, clasificación, inactividad y días hábiles."""
from __future__ import annotations

import io
import json
import logging
import os
import re
import time
import unicodedata
from datetime import date, timedelta
from pathlib import Path

from .client import SedClient
from .store import Store, ahora_ms, ms_a_date, ms_a_fecha, ruta_db

log = logging.getLogger("sed_mcp.servicio")

RE_RESOLUCION = re.compile(r"SENTENCIA|INTERLOCUTORI|\bA\.?\s?I\.?\s?N|RESUELV|HOMOLOG|REGULA\s+HONORARIOS|APRUEBA\s+PLANILLA|DECLARA", re.I)
# Despachos de trámite que mencionan una resolución sin serlo ("LLAMADO DE AUTOS PARA SENTENCIA").
RE_TRAMITE = re.compile(r"AUTOS?\s+PARA|PASEN|LLAMA|SOLICITA|PREVIO|VISTA\s+AL", re.I)
RE_EXPID =re.compile(r"^\d{18,24}$")
RE_CUIJ = re.compile(r"^\d{2}-\d{8}-\d$")


# --------------------------------------------------------------------------- utilidades
def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z ]", " ", s)


def _tokens(s: str) -> set[str]:
    return {t for t in _norm(s).split() if len(t) > 2}


def clasificar(a) -> str:
    """resolucion | providencia | escrito | cedula"""
    if a["es_cedula"]:
        return "cedula"
    if a["es_escrito"]:
        return "escrito"
    tipo = (a["tipo"] or "").upper()
    titulo = a["titulo"] or ""
    if tipo == "RESOLUCION" or (RE_RESOLUCION.search(titulo) and not RE_TRAMITE.search(titulo)):
        return "resolucion"
    return "providencia"


# --------------------------------------------------------------------------- días hábiles
FERIADOS_FIJOS = ["01-01", "03-24", "04-02", "05-01", "05-25", "06-17", "06-20", "07-09", "12-08", "12-25"]


def _config_feriados() -> dict:
    p = ruta_db().parent / "feriados.json"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({
            "_ayuda": "Editá este archivo: feriados móviles (AAAA-MM-DD), días inhábiles por acordada y la feria de julio de cada año.",
            "feriados_fijos_MM-DD": FERIADOS_FIJOS,
            "feriados_extra": [],
            "ferias": [{"desde": "2026-01-01", "hasta": "2026-01-31"}, {"desde": "2027-01-01", "hasta": "2027-01-31"}],
            "feria_enero_completa": True,
        }, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"feriados_fijos_MM-DD": FERIADOS_FIJOS, "feriados_extra": [], "ferias": [], "feria_enero_completa": True}


def es_habil(d: date, cfg: dict | None = None) -> bool:
    cfg = cfg or _config_feriados()
    if d.weekday() >= 5:
        return False
    if cfg.get("feria_enero_completa", True) and d.month == 1:
        return False
    if d.strftime("%m-%d") in cfg.get("feriados_fijos_MM-DD", FERIADOS_FIJOS):
        return False
    if d.isoformat() in cfg.get("feriados_extra", []):
        return False
    for f in cfg.get("ferias", []):
        if f["desde"] <= d.isoformat() <= f["hasta"]:
            return False
    return True


def dias_habiles_entre(desde: date, hasta: date) -> int:
    cfg = _config_feriados()
    n, d = 0, desde + timedelta(days=1)
    while d <= hasta:
        n += es_habil(d, cfg)
        d += timedelta(days=1)
    return n


# --------------------------------------------------------------------------- servicio
class Servicio:
    def __init__(self, client: SedClient | None = None, store: Store | None = None):
        self._client = client
        self.store = store or Store()

    @property
    def client(self) -> SedClient:
        if self._client is None:
            self._client = SedClient()
        return self._client

    # -- usuario -----------------------------------------------------------------
    def nombre_usuario(self) -> str:
        n = os.environ.get("SED_NOMBRE") or self.store.get_meta("nombre_usuario") or ""
        if not n and self._client is not None and self._client.auth.claims:
            n = self._client.auth.nombre_usuario
            if n:
                self.store.set_meta("nombre_usuario", n)
        return n

    def es_propio(self, firmantes: str | None) -> bool:
        yo = _tokens(self.nombre_usuario())
        if not yo or not firmantes:
            return False
        return len(yo & _tokens(firmantes)) >= min(3, len(yo))

    # -- resolver causa ------------------------------------------------------------
    def resolver(self, causa: str) -> str:
        """Acepta expId, CUIJ, número (ej. 737170 o 737170/21) o parte de la carátula."""
        c = causa.strip()
        if RE_EXPID.match(c):
            return c
        if RE_CUIJ.match(c):
            r = self.store.q("SELECT exp_id FROM causas WHERE cuij=?", (c,))
            if r:
                return r[0]["exp_id"]
        m = re.match(r"^(?:[A-Za-z]{2,4}\s*)?(\d{3,8})(?:\s*/\s*(\d{1,4}))?$", c)
        if m:
            num, anio = int(m.group(1)), m.group(2)
            sql, p = "SELECT exp_id FROM causas WHERE numero=?", [num]
            if anio:
                sql += " AND anio=?"
                p.append(int(anio) % 100 if len(anio) == 4 else int(anio))
            r = self.store.q(sql, p)
            if len(r) == 1:
                return r[0]["exp_id"]
        if not m and not RE_CUIJ.match(c):
            r = self.store.q("SELECT exp_id FROM causas WHERE caratula LIKE ? ORDER BY es_mia DESC", (f"%{c}%",))
            if len(r) == 1:
                return r[0]["exp_id"]
            if len(r) > 1:
                raise ValueError(f"'{causa}' coincide con {len(r)} causas; usá el número o el CUIJ.")
        res = self.client.buscar(m.group(1) if m else c)
        if len(res) == 1:
            self.store.upsert_causa_lista(res[0], es_mia=False)
            return res[0]["expId"]
        if not res:
            raise ValueError(f"No encontré la causa '{causa}'.")
        raise ValueError(f"'{causa}' coincide con {len(res)} causas; usá el CUIJ.")

    # -- sincronización ------------------------------------------------------------
    def sync_lista(self) -> int:
        n = 0
        for item in self.client.mis_causas():
            self.store.upsert_causa_lista(item, es_mia=True)
            n += 1
        self.store.set_meta("sync_lista", str(ahora_ms()))
        return n

    def sync_detalle(self, exp_id: str) -> None:
        enc = self.client.encabezado(exp_id)
        ficha = self.client.ficha(exp_id)
        try:
            ult = self.client.ultima_accion(exp_id)
        except Exception:
            ult = None
        self.store.upsert_detalle(exp_id, enc or {}, ficha or {}, ult)
        self.nombre_usuario()

    def sync_actuaciones(self, exp_id: str, completo: bool = False) -> int:
        conocidos = set() if completo else self.store.act_ids_conocidos(exp_id)
        nuevas = 0
        for page in range(100):
            data = self.client.actuaciones_pagina(exp_id, page=page, size=50)
            items = (data or {}).get("content") or []
            nuevas += self.store.upsert_actuaciones(exp_id, items)
            ids = {str(a["actId"]) for a in items}
            if not items or data.get("last", True) or (conocidos and ids <= conocidos):
                break
        self.store.marcar_sync_actuaciones(exp_id)
        return nuevas

    def sync_causa(self, exp_id: str, completo: bool = False) -> int:
        self.sync_detalle(exp_id)
        return self.sync_actuaciones(exp_id, completo=completo)

    def causas_con_novedades(self, desde_ms: int) -> set[str]:
        ids: set[str] = set()
        for page in range(40):
            data = self.client.lista_diaria_pagina(desde_ms, page=page, size=50)
            items = (data or {}).get("content") or []
            ids |= {str(a.get("preExpId")) for a in items if a.get("preExpId")}
            if not items or data.get("last", True):
                break
        return ids

    def sincronizar(self, modo: str = "auto", presupuesto_seg: float = 240) -> dict:
        """modo: auto (nuevas + con novedades + nunca sincronizadas) | completo (todas)."""
        t0 = time.monotonic()
        total = self.sync_lista()
        ultimo = int(self.store.get_meta("sync_ok", "0") or 0)
        if modo == "completo":
            pendientes = [r["exp_id"] for r in self.store.q(
                "SELECT exp_id FROM causas WHERE es_mia=1 ORDER BY COALESCE(sync_actuaciones,0)")]
        else:
            nunca = [r["exp_id"] for r in self.store.q(
                "SELECT exp_id FROM causas WHERE es_mia=1 AND sync_actuaciones IS NULL")]
            novedades: set[str] = set()
            if ultimo:
                try:
                    novedades = self.causas_con_novedades(ultimo - 3 * 86400_000)
                except Exception as e:
                    log.warning("no pude leer la lista diaria: %s", e)
            pendientes = list(dict.fromkeys(nunca + sorted(novedades)))
        hechas, nuevas, errores = 0, 0, []
        inicio_ciclo = ahora_ms()
        for exp_id in pendientes:
            if time.monotonic() - t0 > presupuesto_seg:
                break
            try:
                nuevas += self.sync_causa(exp_id)
                hechas += 1
            except Exception as e:
                errores.append(f"{exp_id}: {e}")
        restantes = len(pendientes) - hechas - len(errores)
        if restantes <= 0 and not errores:
            self.store.set_meta("sync_ok", str(inicio_ciclo))
        return {
            "causas_en_mis_causas": total,
            "causas_actualizadas": hechas,
            "actuaciones_nuevas": nuevas,
            "pendientes": max(restantes, 0),
            "errores": errores[:10],
            "segundos": round(time.monotonic() - t0, 1),
            "nota": "Quedan causas pendientes: volvé a llamar a sincronizar." if restantes > 0 else "Sincronización al día.",
        }

    # -- consultas sobre la base local ------------------------------------------------
    def causa_dict(self, r, ocultar_reservadas: bool | None = None) -> dict:
        if ocultar_reservadas is None:
            ocultar_reservadas = os.environ.get("SED_OCULTAR_RESERVADAS", "0") == "1"
        car = r["caratula"]
        if ocultar_reservadas and r["es_privado"]:
            car = "[causa reservada]"
        return {
            "expediente": f"{r['tipo'] or ''} {r['numero'] or ''}/{r['anio'] or ''}".strip(),
            "cuij": r["cuij"], "caratula": car, "estado": r["estado"],
            "reservada": bool(r["es_privado"]), "juzgado": r["organismo"], "juez": r["juez"],
            "ubicacion": r["dependencia"], "fecha_inicio": ms_a_fecha(r["fecha_inicio"]),
            "ultimo_movimiento": ms_a_fecha(r["ultimo_movimiento"]),
            "tiene_sentencia": bool(r["tiene_sentencia"]) if r["tiene_sentencia"] is not None else None,
            "exp_id": r["exp_id"],
        }

    def act_dict(self, a) -> dict:
        clase = clasificar(a)
        return {
            "act_id": a["act_id"], "fecha": ms_a_fecha(a["fecha_firma"] or a["fecha_pub"]),
            "publicada": ms_a_fecha(a["fecha_pub"]), "clase": clase,
            "propio": clase == "escrito" and self.es_propio(a["firmantes"]),
            "tipo_sed": a["tipo"], "titulo": a["titulo"], "firmantes": a["firmantes"],
            "adjuntos": bool(a["posee_adjunto"]), "numero": a["numero"],
        }

    def inactividad(self, exp_id: str, hoy: date | None = None) -> dict:
        hoy = hoy or date.today()
        c = self.store.q("SELECT * FROM causas WHERE exp_id=?", (exp_id,))[0]
        acts = self.store.q("SELECT * FROM actuaciones WHERE exp_id=?", (exp_id,))

        def ultimo(pred):
            fechas = [a["fecha_firma"] or a["fecha_pub"] for a in acts if pred(a)]
            return max(fechas) if fechas else None

        ult_acto = ultimo(lambda a: True)
        ult_propio = ultimo(lambda a: a["es_escrito"] and self.es_propio(a["firmantes"]))
        ult_desp = ultimo(lambda a: a["es_despacho"])
        ult_res = ultimo(lambda a: clasificar(a) == "resolucion")
        if ult_acto:
            base, referencia = ult_acto, "ultimo_acto_procesal"
        elif c["ultimo_movimiento"]:
            base, referencia = c["ultimo_movimiento"], "ultimo_movimiento_interno (la causa no tiene actuaciones en el SED)"
        else:
            base, referencia = c["fecha_inicio"], "fecha_inicio (la causa no tiene actuaciones en el SED)"
        ref = ms_a_date(base)
        return {
            "referencia_del_computo": referencia,
            "ultimo_acto_procesal": ms_a_fecha(ult_acto),
            "dias_corridos_sin_actos": (hoy - ref).days if ref else None,
            "dias_habiles_sin_actos_aprox": dias_habiles_entre(ref, hoy) if ref else None,
            "ultimo_escrito_propio": ms_a_fecha(ult_propio),
            "ultimo_despacho": ms_a_fecha(ult_desp),
            "ultima_resolucion": ms_a_fecha(ult_res),
            "ultimo_movimiento_interno": ms_a_fecha(c["ultimo_movimiento"]),
        }

    # -- documentos ------------------------------------------------------------------
    def texto_documento(self, exp_id: str, act_id: str) -> tuple[str, int]:
        cache = self.store.get_texto(act_id)
        if cache:
            return cache["texto"], cache["paginas"]
        r = self.store.q("SELECT organismo FROM actuaciones WHERE act_id=?", (act_id,))
        org = (r[0]["organismo"] or "").split("|")[0].strip() if r else ""
        if not org:
            c = self.store.q("SELECT org_cod FROM causas WHERE exp_id=?", (exp_id,))
            org = c[0]["org_cod"] if c else ""
        pdf = self.client.actuacion_pdf(act_id, org, exp_id)
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf))
        texto = "\n".join((p.extract_text() or "") for p in reader.pages).strip()
        if not texto:
            texto = "[El PDF no tiene texto seleccionable: probablemente es un escaneo y requiere OCR.]"
        self.store.set_texto(act_id, exp_id, texto, len(reader.pages))
        return texto, len(reader.pages)
