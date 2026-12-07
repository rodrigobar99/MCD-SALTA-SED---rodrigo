"""Base local SQLite: causas, actuaciones y textos de documentos."""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=-3))  # America/Argentina/Salta (sin horario de verano)

ESQUEMA = """
CREATE TABLE IF NOT EXISTS causas (
  exp_id TEXT PRIMARY KEY,
  cuij TEXT, tipo TEXT, numero INTEGER, anio INTEGER,
  caratula TEXT, estado TEXT, es_privado INTEGER,
  juez TEXT, organismo TEXT, org_cod TEXT, fuero TEXT, dependencia TEXT,
  fecha_inicio INTEGER, ultimo_movimiento INTEGER, tiene_sentencia INTEGER,
  ultima_accion_fecha INTEGER, ultima_accion_tipo TEXT,
  es_mia INTEGER DEFAULT 1,
  sync_detalle INTEGER, sync_actuaciones INTEGER
);
CREATE INDEX IF NOT EXISTS ix_causas_cuij ON causas(cuij);
CREATE TABLE IF NOT EXISTS actuaciones (
  act_id TEXT PRIMARY KEY,
  exp_id TEXT NOT NULL,
  numero INTEGER, tipo TEXT, titulo TEXT,
  es_despacho INTEGER, es_escrito INTEGER, es_cedula INTEGER,
  firmantes TEXT, organismo TEXT,
  fecha_firma INTEGER, fecha_publicacion INTEGER, fecha_pub INTEGER,
  posee_adjunto INTEGER,
  visto_por_primera_vez INTEGER
);
CREATE INDEX IF NOT EXISTS ix_act_exp ON actuaciones(exp_id, fecha_firma);
CREATE TABLE IF NOT EXISTS documentos (
  act_id TEXT PRIMARY KEY, exp_id TEXT, texto TEXT, paginas INTEGER, descargado INTEGER
);
CREATE TABLE IF NOT EXISTS meta (clave TEXT PRIMARY KEY, valor TEXT);
"""


def ruta_db() -> Path:
    if os.environ.get("SED_DB"):
        return Path(os.environ["SED_DB"])
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    return base / "sed-mcp" / "sed.db"


def ms_a_fecha(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, TZ).strftime("%d/%m/%Y")


def ms_a_fecha_hora(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, TZ).strftime("%d/%m/%Y %H:%M")


def ms_a_date(ms: int | None) -> date | None:
    return datetime.fromtimestamp(ms / 1000, TZ).date() if ms else None


def fecha_a_ms(texto: str) -> int:
    """Acepta DD/MM/AAAA o AAAA-MM-DD."""
    texto = texto.strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            d = datetime.strptime(texto, fmt).replace(tzinfo=TZ)
            return int(d.timestamp() * 1000)
        except ValueError:
            pass
    raise ValueError(f"Fecha inválida: {texto!r} (usá DD/MM/AAAA)")


def ahora_ms() -> int:
    return int(time.time() * 1000)


class Store:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else ruta_db()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(ESQUEMA)

    def q(self, sql: str, params=()) -> list[sqlite3.Row]:
        with self._lock:
            return self.db.execute(sql, params).fetchall()

    def ex(self, sql: str, params=()) -> None:
        with self._lock:
            self.db.execute(sql, params)
            self.db.commit()

    def exmany(self, sql: str, rows) -> None:
        with self._lock:
            self.db.executemany(sql, rows)
            self.db.commit()

    # -- meta ----------------------------------------------------------------
    def get_meta(self, clave: str, defecto: str | None = None) -> str | None:
        r = self.q("SELECT valor FROM meta WHERE clave=?", (clave,))
        return r[0]["valor"] if r else defecto

    def set_meta(self, clave: str, valor: str) -> None:
        self.ex("INSERT INTO meta(clave,valor) VALUES(?,?) ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor",
                (clave, valor))

    # -- causas ---------------------------------------------------------------
    def upsert_causa_lista(self, item: dict, es_mia: bool = True) -> None:
        self.ex(
            """INSERT INTO causas(exp_id, caratula, org_cod, es_mia) VALUES(?,?,?,?)
               ON CONFLICT(exp_id) DO UPDATE SET caratula=excluded.caratula, org_cod=excluded.org_cod,
               es_mia=MAX(causas.es_mia, excluded.es_mia)""",
            (item["expId"], item.get("caratula"), item.get("codigoOrganismoRadActual"), int(es_mia)),
        )

    def upsert_detalle(self, exp_id: str, enc: dict, ficha: dict, ult: dict | None) -> None:
        ua = (ult or {}).get("ultimaAccion") or {}
        self.ex(
            """INSERT INTO causas(exp_id) VALUES(?) ON CONFLICT(exp_id) DO NOTHING""", (exp_id,))
        self.ex(
            """UPDATE causas SET cuij=?, tipo=?, numero=?, anio=?, caratula=COALESCE(?,caratula), estado=?,
               es_privado=?, juez=?, organismo=?, org_cod=COALESCE(?,org_cod), fuero=?, dependencia=?,
               fecha_inicio=?, ultimo_movimiento=?, tiene_sentencia=?, ultima_accion_fecha=?,
               ultima_accion_tipo=?, sync_detalle=? WHERE exp_id=?""",
            (
                enc.get("cuij"), enc.get("tipoExpediente"), enc.get("numero"), enc.get("anio"),
                enc.get("caratula"), enc.get("estadoAdministrativo"), enc.get("esPrivado"),
                enc.get("jueztramite"), enc.get("organismoRadActual"), enc.get("codigoOrganismoRadActual"),
                enc.get("fuero"), ((ficha.get("ubicacion") or {}).get("dependencia") or "").strip() or None,
                ficha.get("fechaInicio"), ficha.get("ultimoMovimiento"), ficha.get("tieneSentencia"),
                ua.get("fecha"), ua.get("tipo"), ahora_ms(), exp_id,
            ),
        )

    def upsert_actuaciones(self, exp_id: str, items: list[dict]) -> int:
        """Inserta/actualiza actuaciones. Devuelve cuántas eran nuevas."""
        if not items:
            return 0
        ids = [str(a["actId"]) for a in items]
        marks = ",".join("?" * len(ids))
        existentes = {r["act_id"] for r in self.q(f"SELECT act_id FROM actuaciones WHERE act_id IN ({marks})", ids)}
        now = ahora_ms()
        self.exmany(
            """INSERT INTO actuaciones(act_id, exp_id, numero, tipo, titulo, es_despacho, es_escrito, es_cedula,
               firmantes, organismo, fecha_firma, fecha_publicacion, fecha_pub, posee_adjunto, visto_por_primera_vez)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(act_id) DO UPDATE SET tipo=excluded.tipo, titulo=excluded.titulo,
               firmantes=excluded.firmantes, fecha_pub=excluded.fecha_pub,
               fecha_publicacion=excluded.fecha_publicacion, posee_adjunto=excluded.posee_adjunto""",
            [
                (
                    str(a["actId"]), exp_id, a.get("numero"), a.get("tipo"), (a.get("titulo") or "").strip(),
                    a.get("esDespacho"), a.get("esEscrito"), a.get("esCedula"), a.get("firmantes"),
                    a.get("organismo"), a.get("fechaFirma"), a.get("fechaPublicacion"), a.get("fechaPub"),
                    a.get("poseeAdjunto"), now,
                )
                for a in items
            ],
        )
        return len(set(ids) - existentes)

    def act_ids_conocidos(self, exp_id: str) -> set[str]:
        return {r["act_id"] for r in self.q("SELECT act_id FROM actuaciones WHERE exp_id=?", (exp_id,))}

    def marcar_sync_actuaciones(self, exp_id: str) -> None:
        self.ex("UPDATE causas SET sync_actuaciones=? WHERE exp_id=?", (ahora_ms(), exp_id))

    # -- documentos -------------------------------------------------------------
    def get_texto(self, act_id: str) -> sqlite3.Row | None:
        r = self.q("SELECT * FROM documentos WHERE act_id=?", (act_id,))
        return r[0] if r else None

    def set_texto(self, act_id: str, exp_id: str, texto: str, paginas: int) -> None:
        self.ex("INSERT OR REPLACE INTO documentos VALUES(?,?,?,?,?)", (act_id, exp_id, texto, paginas, ahora_ms()))
