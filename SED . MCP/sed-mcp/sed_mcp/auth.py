"""Login en el SED (Keycloak realm `iol`, cliente público `iol-ui`).

Estrategia:
1. grant_type=password (si el cliente lo tiene habilitado).
2. Si no, flujo authorization_code + PKCE completando el formulario HTML de Keycloak.
El access token dura ~10 minutos; se renueva con refresh_token antes de vencer.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import logging
import os
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

log = logging.getLogger("sed_mcp.auth")

BASE = "https://plataforma.justiciasalta.gov.ar"
REALM_URL = f"{BASE}/auth/realms/iol/protocol/openid-connect"
TOKEN_URL = f"{REALM_URL}/token"
AUTH_URL = f"{REALM_URL}/auth"
CLIENT_ID = "iol-ui"
REDIRECT_URI = f"{BASE}/iol-ui/u/inicio"
USER_AGENT = "sed-mcp/0.1 (consulta de solo lectura)"
KEYRING_SERVICE = "sed-mcp-salta"


class AuthError(RuntimeError):
    pass


def cargar_credenciales() -> tuple[str, str]:
    """Devuelve (cuit, contraseña) desde variables de entorno o el Administrador de credenciales."""
    cuit = os.environ.get("SED_CUIT", "").strip()
    pwd = os.environ.get("SED_PASSWORD", "")
    if cuit and pwd:
        return cuit, pwd
    try:
        import keyring

        cuit = cuit or (keyring.get_password(KEYRING_SERVICE, "cuit") or "")
        if cuit:
            pwd = pwd or (keyring.get_password(KEYRING_SERVICE, cuit) or "")
    except Exception as e:  # keyring no disponible
        log.debug("keyring no disponible: %s", e)
    if not cuit or not pwd:
        raise AuthError(
            "Faltan credenciales del SED. Ejecutá `python -m sed_mcp credenciales` "
            "o definí SED_CUIT y SED_PASSWORD."
        )
    return cuit, pwd


def guardar_credenciales(cuit: str, pwd: str) -> None:
    import keyring

    keyring.set_password(KEYRING_SERVICE, "cuit", cuit)
    keyring.set_password(KEYRING_SERVICE, cuit, pwd)


def _jwt_claims(token: str) -> dict:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception:
        return {}


class KeycloakAuth:
    def __init__(self, cuit: str | None = None, password: str | None = None, timeout: float = 30):
        self._cuit = cuit
        self._pwd = password
        self._timeout = timeout
        self._lock = threading.Lock()
        self._access: str | None = None
        self._access_exp = 0.0
        self._refresh: str | None = None
        self._refresh_exp = 0.0
        self.claims: dict = {}

    # -- API pública -------------------------------------------------------
    def bearer(self, forzar: bool = False) -> str:
        with self._lock:
            ahora = time.time()
            if not forzar and self._access and ahora < self._access_exp - 45:
                return self._access
            if not forzar and self._refresh and ahora < self._refresh_exp - 30:
                try:
                    self._token_request({"grant_type": "refresh_token", "refresh_token": self._refresh})
                    return self._access  # type: ignore[return-value]
                except AuthError as e:
                    log.info("refresh falló, re-login: %s", e)
            self._login()
            return self._access  # type: ignore[return-value]

    @property
    def nombre_usuario(self) -> str:
        c = self.claims
        return c.get("name") or " ".join(x for x in (c.get("given_name"), c.get("family_name")) if x)

    # -- internos ----------------------------------------------------------
    def _creds(self) -> tuple[str, str]:
        if self._cuit and self._pwd:
            return self._cuit, self._pwd
        self._cuit, self._pwd = cargar_credenciales()
        return self._cuit, self._pwd

    def _store(self, data: dict) -> None:
        ahora = time.time()
        self._access = data["access_token"]
        self._access_exp = ahora + float(data.get("expires_in", 300))
        self._refresh = data.get("refresh_token")
        self._refresh_exp = ahora + float(data.get("refresh_expires_in", 1800) or 1800)
        self.claims = _jwt_claims(self._access)

    def _token_request(self, form: dict) -> None:
        form = {"client_id": CLIENT_ID, **form}
        r = httpx.post(TOKEN_URL, data=form, timeout=self._timeout, headers={"User-Agent": USER_AGENT})
        if r.status_code != 200:
            try:
                err = r.json()
            except Exception:
                err = {"error": r.text[:200]}
            raise AuthError(f"{err.get('error')}: {err.get('error_description', '')}".strip())
        self._store(r.json())

    def _login(self) -> None:
        cuit, pwd = self._creds()
        try:
            self._token_request({"grant_type": "password", "username": cuit, "password": pwd, "scope": "openid"})
            log.info("login por password grant OK")
            return
        except AuthError as e:
            msg = str(e)
            if "invalid_grant" in msg and "credentials" in msg.lower():
                raise AuthError("CUIT o contraseña incorrectos.") from e
            log.info("password grant no disponible (%s); uso formulario", msg)
        self._login_formulario(cuit, pwd)

    def _login_formulario(self, cuit: str, pwd: str) -> None:
        verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        params = {
            "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            "response_mode": "query",
            "scope": "openid",
            "state": secrets.token_urlsafe(16),
            "nonce": secrets.token_urlsafe(16),
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        with httpx.Client(follow_redirects=False, timeout=self._timeout, headers={"User-Agent": USER_AGENT}) as c:
            r = c.get(AUTH_URL, params=params)
            for _ in range(5):
                if r.status_code in (301, 302, 303) and "code=" not in r.headers.get("location", ""):
                    r = c.get(urljoin(str(r.url), r.headers["location"]))
                else:
                    break
            if r.status_code != 200:
                raise AuthError(f"Keycloak respondió {r.status_code} al pedir el formulario de login.")
            action, datos, campo_user, campo_pwd = _parse_form(r.text)
            if not action:
                raise AuthError("No encontré el formulario de login de Keycloak (¿cambió la página?).")
            datos[campo_user] = cuit
            datos[campo_pwd] = pwd
            r = c.post(urljoin(str(r.url), action), data=datos)
            loc = r.headers.get("location", "")
            if r.status_code not in (301, 302, 303) or "code=" not in loc:
                raise AuthError(f"Login rechazado (HTTP {r.status_code}): {_mensaje_error(r.text or '')}")
            q = parse_qs(urlparse(loc).query) or parse_qs(urlparse(loc).fragment)
            code = q["code"][0]
        self._token_request({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier,
        })
        log.info("login por formulario OK")


def _mensaje_error(page: str) -> str:
    """Extrae el mensaje visible de error de la página de Keycloak."""
    for pat in (
        r'class="[^"]*(?:kc-feedback-text|alert|error|feedback)[^"]*"[^>]*>(.*?)</(?:span|div|p)>',
        r'id="input-error[^"]*"[^>]*>(.*?)</',
    ):
        for m in re.finditer(pat, page, re.S | re.I):
            txt = html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))
            txt = re.sub(r"\s+", " ", txt).strip()
            if len(txt) > 3:
                return txt
    titulo = re.search(r"<title>(.*?)</title>", page, re.S | re.I)
    return "sin mensaje visible" + (f" (página: {titulo.group(1).strip()})" if titulo else "")


def _parse_form(page: str) -> tuple[str | None, dict, str, str]:
    """Devuelve (action, campos_ocultos, nombre_campo_usuario, nombre_campo_contraseña)."""
    m = re.search(r'<form[^>]*id="kc-form-login"[^>]*>(.*?)</form>', page, re.S | re.I) or re.search(
        r"<form[^>]*>(.*?)</form>", page, re.S | re.I
    )
    if not m:
        return None, {}, "username", "password"
    form_tag = page[m.start(): page.index(">", m.start()) + 1]
    act = re.search(r'action="([^"]+)"', form_tag)
    ocultos: dict[str, str] = {}
    campo_user, campo_pwd = "", ""
    for inp in re.finditer(r"<input[^>]*>", m.group(1), re.I):
        tag = inp.group(0)
        name = re.search(r'name="([^"]+)"', tag)
        if not name:
            continue
        tipo_m = re.search(r'type="([^"]+)"', tag)
        tipo = tipo_m.group(1).lower() if tipo_m else "text"
        if tipo == "hidden":
            val = re.search(r'value="([^"]*)"', tag)
            ocultos[name.group(1)] = html.unescape(val.group(1)) if val else ""
        elif tipo == "password" and not campo_pwd:
            campo_pwd = name.group(1)
        elif tipo in ("text", "email", "tel", "number") and not campo_user:
            campo_user = name.group(1)
    return (
        html.unescape(act.group(1)) if act else None,
        ocultos,
        campo_user or "username",
        campo_pwd or "password",
    )
