"""Pruebas sin conexión: un cliente falso imita las respuestas reales del SED (datos ficticios)."""
from datetime import date

import pytest

from sed_mcp import auth, client
from sed_mcp.servicio import Servicio, clasificar, dias_habiles_entre
from sed_mcp.store import Store, fecha_a_ms

EXP = "172132007371700021000"
D = lambda s: fecha_a_ms(s) + 12 * 3600_000  # mediodía del día


def act(i, tipo, titulo, fecha, desp=0, esc=0, ced=0, firm="JUEZ, ANA"):
    return {"actId": str(i), "numero": i, "tipo": tipo, "titulo": titulo, "esDespacho": desp, "esEscrito": esc,
            "esCedula": ced, "firmantes": firm, "organismo": "CC0109 | JUZGADO CIVIL 9", "fechaFirma": D(fecha),
            "fechaPub": D(fecha), "fechaPublicacion": D(fecha), "poseeAdjunto": 0, "estadoNotificacion": "NO LEÍDA"}


ACTS = [
    act(5, "RESOLUCION", "NO HA LUGAR- INEXISTENCIA", "06/11/2026", desp=1),
    act(4, "DECRETO", "TP/LLAMADO DE AUTOS PARA INTERLOCUTORIO", "29/09/2026", desp=1),
    act(3, "ESCRITOS", "CONTESTA TRASLADO", "05/08/2026", esc=1, firm="Juan Pedro Perez Gomez"),
    act(2, "ESCRITOS", "FISCAL - DICTAMEN", "04/08/2026", esc=1, firm="FISCALIA CIVIL 2"),
    act(1, "CEDULA", "CEDULA EXTERNA", "27/07/2026", ced=1),
]


class FakeAuth:
    claims = {"name": "Juan Pedro Perez Gomez"}
    nombre_usuario = "Juan Pedro Perez Gomez"

    def bearer(self, forzar=False):
        return "x"


class FakeClient:
    def __init__(self):
        self.auth = FakeAuth()
        self.llamadas = []

    def mis_causas(self):
        yield {"expId": EXP, "caratula": "PEREZ C/ LOPEZ S/ DAÑOS", "codigoOrganismoRadActual": "CC0109"}
        yield {"expId": "999", "caratula": "OTRA C/ OTRO S/ ALIMENTOS", "codigoOrganismoRadActual": "CF0102"}

    def buscar(self, ident):
        return [{"expId": EXP, "caratula": "PEREZ C/ LOPEZ S/ DAÑOS"}]

    def encabezado(self, e):
        if e == "999":
            return {"cuij": "17-00000999-0", "tipoExpediente": "EXP", "numero": 999, "anio": 20,
                    "estadoAdministrativo": "EN TRAMITE", "esPrivado": 1, "organismoRadActual": "FAMILIA 2"}
        return {"cuij": "17-00737170-0", "tipoExpediente": "EXP", "numero": 737170, "anio": 21,
                "caratula": "PEREZ C/ LOPEZ S/ DAÑOS", "estadoAdministrativo": "EN TRAMITE", "esPrivado": 0,
                "jueztramite": "JUEZ, ANA", "organismoRadActual": "JUZGADO CIVIL 9", "codigoOrganismoRadActual": "CC0109",
                "fuero": "Civil y Comercial"}

    def ficha(self, e):
        return {"fechaInicio": D("31/05/2021"), "ultimoMovimiento": D("10/11/2026"), "tieneSentencia": 0,
                "ubicacion": {"dependencia": "MESA DE ENTRADAS\r\n"}}

    def ultima_accion(self, e):
        return {"ultimaAccion": {"fecha": D("06/11/2026"), "tipo": "PUBLICACION DE LISTA"}}

    def actuaciones_pagina(self, e, page=0, size=50, **k):
        self.llamadas.append((e, page))
        items = ACTS if e == EXP else [act(100, "DECRETO", "PROVEIDO", "02/01/2025", desp=1)]
        return {"content": items if page == 0 else [], "last": True}

    def lista_diaria_pagina(self, desde, page=0, size=50, solo_mias=True):
        return {"content": [{"preExpId": EXP}], "last": True}


@pytest.fixture
def svc(tmp_path, monkeypatch):
    monkeypatch.setenv("SED_DB", str(tmp_path / "t.db"))
    return Servicio(client=FakeClient(), store=Store(tmp_path / "t.db"))


def test_sync_y_resolver(svc):
    r = svc.sincronizar("auto")
    assert r["causas_en_mis_causas"] == 2 and r["causas_actualizadas"] == 2 and r["pendientes"] == 0
    assert r["actuaciones_nuevas"] == 6
    assert svc.resolver("17-00737170-0") == EXP
    assert svc.resolver("737170/21") == EXP
    assert svc.resolver("737170") == EXP
    assert svc.resolver("LOPEZ") == EXP
    # segunda vez: incremental, usa la lista diaria
    r2 = svc.sincronizar("auto")
    assert r2["actuaciones_nuevas"] == 0 and r2["causas_actualizadas"] == 1


def test_clasificacion_y_propios(svc):
    svc.sincronizar("auto")
    rows = {a["act_id"]: svc.act_dict(a) for a in svc.store.q("SELECT * FROM actuaciones")}
    assert rows["5"]["clase"] == "resolucion"
    assert rows["4"]["clase"] == "providencia"
    assert rows["3"]["clase"] == "escrito" and rows["3"]["propio"] is True
    assert rows["2"]["propio"] is False
    assert rows["1"]["clase"] == "cedula"


def test_inactividad(svc):
    svc.sincronizar("auto")
    inc = svc.inactividad(EXP, hoy=date(2026, 11, 9))
    assert inc["ultimo_acto_procesal"] == "06/11/2026"
    assert inc["dias_corridos_sin_actos"] == 3
    assert inc["ultimo_escrito_propio"] == "05/08/2026"
    assert inc["ultima_resolucion"] == "06/11/2026"
    assert inc["ultimo_movimiento_interno"] == "10/11/2026"


def test_dias_habiles(tmp_path, monkeypatch):
    monkeypatch.setenv("SED_DB", str(tmp_path / "t.db"))
    # viernes 6/11/2026 -> lunes 9/11/2026: 1 día hábil
    assert dias_habiles_entre(date(2026, 11, 6), date(2026, 11, 9)) == 1
    # enero es feria
    assert dias_habiles_entre(date(2026, 12, 31), date(2027, 2, 1)) == 1


def test_cliente_bloquea_escrituras():
    c = client.SedClient(auth=FakeAuth(), pausa=0)
    with pytest.raises(client.SedError, match="no permitido"):
        c._request("GET", "escrito/firmarEscrito")
    with pytest.raises(client.SedError, match="no permitido"):
        c._request("POST", "novedad/marcarLeida")


def test_parse_form_keycloak():
    page = """<html><form id="kc-form-login" onsubmit="" action="https://x/auth/realms/iol/login-actions/authenticate?session_code=a&amp;execution=b" method="post">
    <input tabindex="1" id="username" class="pf" name="username" value="" type="text" autofocus>
    <input id="password" name="password" type="password">
    <input type="hidden" id="id-hidden-input" name="credentialId" value="">
    <input type="submit" name="login" value="INGRESAR"></form></html>"""
    action, ocultos, u, p = auth._parse_form(page)
    assert action.endswith("session_code=a&execution=b")
    assert (u, p) == ("username", "password") and ocultos == {"credentialId": ""}


def test_herramientas_registradas():
    import asyncio
    from sed_mcp import server

    tools = asyncio.run(server.mcp.list_tools())
    nombres = {t.name for t in tools}
    assert {"sincronizar", "listar_causas", "ficha_causa", "actuaciones", "ultimas_presentaciones", "resoluciones",
            "causas_sin_movimiento", "lista_diaria", "movimientos", "leer_documento", "resumen_cartera"} <= nombres
