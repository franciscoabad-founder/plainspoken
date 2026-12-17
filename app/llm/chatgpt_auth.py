"""
Plainspoken - "Sign in with ChatGPT" (SIWC) para usar el plan ChatGPT del usuario.

Flujo oficial de OpenAI para apps open-source/locales (ChatGPT plan usage):
https://developers.openai.com/siwc/token-sharing-open-source

Resumen de lo que implementa este modulo (cada punto sale de la doc):
- OAuth authorization code + PKCE S256 + state + nonce, en el navegador del
  sistema, con un listener loopback en http://127.0.0.1:<puerto>/auth/callback
  (127.0.0.1, nunca "localhost"). El listener vive SOLO durante el login.
- Primer login: client_id=dynamic_agent_client + agent_name_hint="Plainspoken"
  + ext_agent_host_id (urn:uuid estable por maquina). El callback devuelve un
  client_id propio (registro del usuario) que se guarda y se reusa siempre:
  dynamic_agent_client NO sirve para el intercambio de tokens.
- Tokens en %APPDATA%\\Plainspoken\\chatgpt_auth.json (fuera del repo),
  escritura atomica tmp + os.replace. NUNCA se loguean tokens ni la URL de
  authorize (lleva id_token_hint).
- Refresh: access token 1h, refresh token 30 dias rotativo. Se refresca si
  faltan <5 min, serializado con un lock; se guarda SIEMPRE el refresh nuevo.
  Errores terminales (invalid_grant y familia) borran los tokens y dejan el
  estado en "requiere login". Errores de red NO borran nada.
- Sin el scope chatgpt.tokens.use.direct no se hace inferencia aunque el login
  haya salido bien (plan usage deshabilitado).

NO se reusa el client_id de Codex CLI ni de ningun otro cliente.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import uuid
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

logger = logging.getLogger(__name__)

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
DISCOVERY_URL = "https://auth.openai.com/.well-known/openid-configuration"
RESOURCE = "https://api.openai.com/v1"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
REGISTRATION_CLIENT_ID = "dynamic_agent_client"
AGENT_NAME = "Plainspoken"
CALLBACK_PATH = "/auth/callback"
DEFAULT_PORT = 1455
LOGIN_TIMEOUT_SECONDS = 300
REFRESH_MARGIN_SECONDS = 300

# Codigos de error de refresh que significan "este refresh token ya no sirve":
# hay que limpiar y volver a hacer OAuth con el client_id guardado.
TERMINAL_REFRESH_ERRORS = {
    "invalid_grant", "invalid_refresh_token", "token_expired",
    "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused",
}


def _default_auth_dir() -> Path:
    override = os.environ.get("PLAINSPOKEN_DATA_DIR", "").strip()
    if override:
        return Path(override)
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        return Path(appdata) / "Plainspoken"
    return Path.home() / ".plainspoken"


# Los tests lo apuntan a un tmp_path (ver tests/conftest.py).
AUTH_DIR: Path = _default_auth_dir()

_lock = threading.RLock()
_login_state: dict = {"in_progress": False, "error": None, "thread": None}

# Inyectable desde los tests (httpx.MockTransport). None = red real.
_transport: httpx.BaseTransport | None = None


class ChatGPTAuthError(RuntimeError):
    pass


class ChatGPTNotLoggedIn(ChatGPTAuthError):
    """No hay sesion utilizable: hay que (re)conectar con ChatGPT."""


# ---------------------------------------------------------------------------
# Helpers puros (testeables)
# ---------------------------------------------------------------------------
def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def generate_pkce() -> tuple[str, str]:
    """(verifier, challenge S256). Verifier de 86 chars (RFC 7636: 43-128)."""
    verifier = secrets.token_urlsafe(64)
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def _decode_jwt_payload(token: str) -> dict:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
    except Exception:
        return {}


def _http() -> httpx.Client:
    return httpx.Client(timeout=30.0, transport=_transport)


def _now() -> float:
    return time.time()


# ---------------------------------------------------------------------------
# Store en disco
# ---------------------------------------------------------------------------
def _auth_file() -> Path:
    return AUTH_DIR / "chatgpt_auth.json"


def _host_file() -> Path:
    return AUTH_DIR / "chatgpt_host.json"


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, 0o600)  # en Windows solo afecta read-only; best effort
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _read_json(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.warning("ChatGPT: no se pudo leer %s (%s)", path.name, type(e).__name__)
        return {}


def load_record() -> dict:
    with _lock:
        return _read_json(_auth_file())


def save_record(record: dict) -> None:
    with _lock:
        record = dict(record)
        record["saved_at"] = datetime.now(timezone.utc).isoformat()
        _atomic_write_json(_auth_file(), record)


def get_host_id() -> str:
    """ext_agent_host_id estable y opaco por maquina (urn:uuid v4, aceptado por
    la doc). Se genera una vez y se persiste; nunca deriva de datos del usuario."""
    with _lock:
        data = _read_json(_host_file())
        host_id = data.get("ext_agent_host_id")
        if not host_id:
            host_id = f"urn:uuid:{uuid.uuid4()}"
            _atomic_write_json(_host_file(), {"ext_agent_host_id": host_id})
        return host_id


def _scopes_from(value) -> list[str]:
    if isinstance(value, list):
        return [str(s) for s in value]
    return [s for s in str(value or "").split() if s]


def _clear_tokens(record: dict, needs_login: bool) -> dict:
    """Saca los tokens pero conserva el registro (client_id, host id, sujeto):
    revocar o perder la sesion no borra el cliente registrado."""
    for k in ("access_token", "refresh_token", "id_token", "expires_at", "expires_in", "scopes"):
        record.pop(k, None)
    record["needs_login"] = needs_login
    return record


# ---------------------------------------------------------------------------
# Tokens: intercambio, refresh, acceso
# ---------------------------------------------------------------------------
def _apply_token_response(record: dict, data: dict, fallback_scope: str = "") -> dict:
    """Reemplaza access token, expiracion, scopes y refresh rotativo JUNTOS."""
    record["access_token"] = data["access_token"]
    if data.get("refresh_token"):
        record["refresh_token"] = data["refresh_token"]
    if data.get("id_token"):
        record["id_token"] = data["id_token"]
    record["token_type"] = data.get("token_type") or "Bearer"
    expires_in = int(data.get("expires_in") or 3600)
    record["expires_in"] = expires_in
    record["expires_at"] = _now() + expires_in
    scope = data.get("scope") or fallback_scope
    if not scope:
        scope = _decode_jwt_payload(data["access_token"]).get("scope", "")
    if scope:
        record["scopes"] = _scopes_from(scope)
    record["needs_login"] = False
    return record


def _error_code(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except Exception:
        return ""
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or err.get("type") or "")
    return str(err or "")


def _refresh_locked(record: dict) -> dict:
    client_id = record.get("client_id")
    refresh_token = record.get("refresh_token")
    if not client_id or not refresh_token:
        raise ChatGPTNotLoggedIn("No hay sesion de ChatGPT: conecta tu cuenta en Settings")
    form = {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "refresh_token": refresh_token,
        "resource": RESOURCE,
        # scope omitido a proposito: la doc pide omitirlo para conservar el grant.
    }
    with _http() as client:
        resp = client.post(TOKEN_URL, data=form)
    if resp.status_code == 200:
        record = _apply_token_response(record, resp.json())
        save_record(record)
        logger.info("ChatGPT: access token renovado")
        return record
    code = _error_code(resp)
    if code in TERMINAL_REFRESH_ERRORS:
        logger.warning("ChatGPT: refresh rechazado (%s), se requiere volver a conectar", code)
        save_record(_clear_tokens(record, needs_login=True))
        raise ChatGPTNotLoggedIn("La sesion de ChatGPT expiro o fue revocada: volve a conectar")
    if code == "invalid_client":
        raise ChatGPTAuthError("ChatGPT rechazo el cliente registrado (invalid_client)")
    # 5xx / otros: transitorio, se conservan las credenciales.
    raise ChatGPTAuthError(f"No se pudo renovar el token de ChatGPT (HTTP {resp.status_code})")


def get_access_token() -> str:
    """Access token vigente (refresca si faltan <5 min). Lanza
    ChatGPTNotLoggedIn si no hay sesion o falta el scope de plan."""
    with _lock:
        record = load_record()
        if not record.get("access_token") and not record.get("refresh_token"):
            raise ChatGPTNotLoggedIn("No hay sesion de ChatGPT: conecta tu cuenta en Settings")
        if PLAN_SCOPE not in record.get("scopes", []):
            raise ChatGPTNotLoggedIn(
                "La cuenta de ChatGPT no autorizo el uso del plan (falta chatgpt.tokens.use.direct)"
            )
        expires_at = float(record.get("expires_at") or 0)
        if not record.get("access_token") or expires_at - _now() < REFRESH_MARGIN_SECONDS:
            record = _refresh_locked(record)
            if PLAN_SCOPE not in record.get("scopes", []):
                raise ChatGPTNotLoggedIn("El token renovado no incluye el uso del plan de ChatGPT")
        return record["access_token"]


def force_refresh() -> str:
    """Refresca aunque el token parezca vigente (tras un 401 de la API)."""
    with _lock:
        record = _refresh_locked(load_record())
        return record["access_token"]


def mark_needs_login() -> None:
    with _lock:
        record = load_record()
        if record:
            save_record(_clear_tokens(record, needs_login=True))


# ---------------------------------------------------------------------------
# ID token
# ---------------------------------------------------------------------------
def _discovery() -> dict:
    with _http() as client:
        resp = client.get(DISCOVERY_URL)
        resp.raise_for_status()
        return resp.json()


def _verify_signature(id_token: str) -> dict:
    """Verifica la firma del id_token contra el JWKS publicado por OpenAI y
    devuelve los claims. Los claims (iss/aud/exp/nonce) se chequean aparte en
    verify_id_token(). Los tests reemplazan esta funcion (sin red)."""
    try:
        import jwt  # PyJWT[crypto]
    except ImportError:
        logger.warning("ChatGPT: PyJWT no instalado, id_token validado sin firma")
        return _decode_jwt_payload(id_token)
    jwks_uri = _discovery().get("jwks_uri")
    if not jwks_uri:
        raise ChatGPTAuthError("La configuracion OpenID de OpenAI no trae jwks_uri")
    # El JWKS se baja con httpx (certifi), no con jwt.PyJWKClient: ese usa
    # urllib + el store de certificados del sistema, y en la maquina de
    # el usuario ese store tiene un CA vencido -> CERTIFICATE_VERIFY_FAILED y
    # el login fallaba al final (17-oct-2026).
    with _http() as client:
        resp = client.get(jwks_uri)
        resp.raise_for_status()
        jwk_set = jwt.PyJWKSet.from_dict(resp.json())
    header = jwt.get_unverified_header(id_token)
    kid = header.get("kid")
    signing_key = next((k for k in jwk_set.keys if k.key_id == kid), None)
    if signing_key is None:
        raise ChatGPTAuthError(f"id_token firmado con una llave desconocida (kid={kid})")
    header_alg = header.get("alg", "RS256")
    if header_alg not in ("RS256", "ES256", "PS256"):
        raise ChatGPTAuthError(f"id_token con algoritmo no permitido: {header_alg}")
    # aud/iss/exp se validan abajo, a mano, igual con o sin PyJWT.
    return jwt.decode(id_token, signing_key.key, algorithms=[header_alg],
                      options={"verify_aud": False, "verify_exp": False})


def verify_id_token(id_token: str, client_id: str, nonce: str) -> dict:
    """Valida firma (JWKS de OpenAI), issuer, audience = client_id emitido,
    expiracion y nonce del intento. Devuelve los claims."""
    if not id_token:
        raise ChatGPTAuthError("La respuesta de tokens no trajo id_token")
    try:
        claims = _verify_signature(id_token)
    except ChatGPTAuthError:
        raise
    except Exception as e:
        raise ChatGPTAuthError(f"id_token con firma invalida ({type(e).__name__})") from e
    if claims.get("iss") != ISSUER:
        raise ChatGPTAuthError("id_token con issuer inesperado")
    aud = claims.get("aud")
    auds = aud if isinstance(aud, list) else [aud]
    if client_id not in auds:
        raise ChatGPTAuthError("id_token con audience distinta al client_id emitido")
    if float(claims.get("exp") or 0) + 60 < _now():
        raise ChatGPTAuthError("id_token expirado")
    if not hmac.compare_digest(str(claims.get("nonce") or ""), nonce):
        raise ChatGPTAuthError("id_token con nonce invalido")
    if not claims.get("sub"):
        raise ChatGPTAuthError("id_token sin sub")
    return claims


# ---------------------------------------------------------------------------
# Login (navegador + listener loopback)
# ---------------------------------------------------------------------------
_DONE_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'><title>Plainspoken</title></head>"
    "<body style='font-family:system-ui;padding:40px'><h2>{title}</h2><p>{body}</p></body></html>"
)


def _make_server(result: dict) -> HTTPServer:
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != CALLBACK_PATH:
                self.send_response(404)
                self.end_headers()
                return
            result["params"] = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            ok = "code" in result["params"] and "error" not in result["params"]
            html = _DONE_HTML.format(
                title="Listo" if ok else "No se completo la conexion",
                body=("Plainspoken ya esta conectado con tu ChatGPT. Podes cerrar esta pestana."
                      if ok else "Volve a Plainspoken e intenta de nuevo."),
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

        def log_message(self, *args):  # silencio: la query trae el code
            pass

    try:
        return HTTPServer(("127.0.0.1", DEFAULT_PORT), _Handler)
    except OSError:
        # Puerto ocupado: la doc permite otro puerto mientras esquema, host y
        # path no cambien. Se usa el mismo redirect_uri en el intercambio.
        return HTTPServer(("127.0.0.1", 0), _Handler)


def build_authorize_url(*, client_id: str, is_new: bool, host_id: str, redirect_uri: str,
                        state: str, nonce: str, challenge: str, id_token_hint: str = "") -> str:
    params = {
        "client_id": client_id,
        "ext_agent_host_id": host_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": SCOPES,
        "resource": RESOURCE,
        "state": state,
        "nonce": nonce,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    }
    if is_new:
        params["agent_name_hint"] = AGENT_NAME
    elif id_token_hint:
        params["id_token_hint"] = id_token_hint
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def complete_login(params: dict, *, state: str, nonce: str, verifier: str,
                   redirect_uri: str, pending_client_id: str | None, host_id: str) -> dict:
    """Valida el callback, intercambia el code y guarda la sesion. Separado del
    listener para poder testearlo sin red ni navegador."""
    if not hmac.compare_digest(str(params.get("state") or ""), state):
        raise ChatGPTAuthError("state invalido en el callback (posible CSRF), login descartado")
    if params.get("error"):
        if params["error"] == "access_denied":
            raise ChatGPTAuthError("Cancelaste la conexion con ChatGPT")
        raise ChatGPTAuthError(f"ChatGPT devolvio error: {params['error']}")
    code = params.get("code")
    if not code:
        raise ChatGPTAuthError("El callback no trajo code")

    issued = params.get("client_id")
    if pending_client_id:
        if issued and issued != pending_client_id:
            raise ChatGPTAuthError("El callback devolvio un client_id distinto al registrado")
        client_id = pending_client_id
    else:
        if not issued:
            raise ChatGPTAuthError("Registro incompleto: el callback no trajo el client_id emitido")
        client_id = issued

    record = load_record()
    previous_subject = record.get("subject") if record.get("client_id") == client_id else None
    # La doc guarda el client_id emitido ANTES del intercambio: si el code
    # vence, el siguiente intento lo reusa en vez de registrar otro cliente.
    record.update({"client_id": client_id, "ext_agent_host_id": host_id, "issuer": ISSUER})
    save_record(record)

    form = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": redirect_uri,
        "resource": RESOURCE,
    }
    with _http() as client:
        resp = client.post(TOKEN_URL, data=form)
    if resp.status_code != 200:
        err = _error_code(resp)
        raise ChatGPTAuthError(
            f"Fallo el intercambio del code ({err or 'HTTP ' + str(resp.status_code)}); intenta de nuevo"
        )
    data = resp.json()
    claims = verify_id_token(data.get("id_token") or "", client_id, nonce)
    subject = claims.get("sub")
    if previous_subject and subject != previous_subject:
        raise ChatGPTAuthError("La cuenta elegida no coincide con la registrada en este cliente")

    record = _apply_token_response(record, data, fallback_scope=params.get("scope", ""))
    record["subject"] = subject
    record["email"] = claims.get("email") or record.get("email") or ""
    save_record(record)
    if PLAN_SCOPE not in record.get("scopes", []):
        logger.warning("ChatGPT: login OK pero sin %s; el plan no se va a usar", PLAN_SCOPE)
    else:
        logger.info("ChatGPT: conectado (plan habilitado)")
    return record


def _login_worker() -> None:
    try:
        record = load_record()
        host_id = get_host_id()
        pending_client_id = record.get("client_id") or None
        is_new = pending_client_id is None
        verifier, challenge = generate_pkce()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)

        result: dict = {}
        server = _make_server(result)
        server.timeout = 1.0
        port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{port}{CALLBACK_PATH}"
        try:
            url = build_authorize_url(
                client_id=pending_client_id or REGISTRATION_CLIENT_ID, is_new=is_new,
                host_id=host_id, redirect_uri=redirect_uri, state=state, nonce=nonce,
                challenge=challenge, id_token_hint=record.get("id_token") or "",
            )
            logger.info("ChatGPT: abriendo el navegador para conectar (puerto %s)", port)
            webbrowser.open(url)
            deadline = _now() + LOGIN_TIMEOUT_SECONDS
            while "params" not in result and _now() < deadline:
                server.handle_request()
        finally:
            server.server_close()
        if "params" not in result:
            raise ChatGPTAuthError("Se agoto el tiempo (5 min) esperando la conexion con ChatGPT")
        complete_login(result["params"], state=state, nonce=nonce, verifier=verifier,
                       redirect_uri=redirect_uri, pending_client_id=pending_client_id,
                       host_id=host_id)
        _login_state["error"] = None
    except Exception as e:
        logger.warning("ChatGPT: login fallido: %s", e)
        _login_state["error"] = str(e)
    finally:
        _login_state["in_progress"] = False


def start_login() -> dict:
    """Arranca el login en background (idempotente si ya hay uno en curso)."""
    with _lock:
        if _login_state["in_progress"]:
            return {"started": True, "already_running": True}
        _login_state.update({"in_progress": True, "error": None})
        t = threading.Thread(target=_login_worker, name="chatgpt-login", daemon=True)
        _login_state["thread"] = t
        t.start()
        return {"started": True}


def logout() -> dict:
    """Revoca el refresh token (si se puede) y borra los tokens locales.
    El cliente registrado se conserva para el proximo login."""
    with _lock:
        record = load_record()
        refresh_token = record.get("refresh_token")
        revoked = False
        if refresh_token and record.get("client_id"):
            try:
                endpoint = _discovery().get("revocation_endpoint")
                if endpoint:
                    with _http() as client:
                        resp = client.post(endpoint, data={
                            "token": refresh_token,
                            "token_type_hint": "refresh_token",
                            "client_id": record["client_id"],
                        })
                    revoked = resp.status_code == 200
            except Exception as e:
                logger.warning("ChatGPT: no se pudo confirmar la revocacion (%s)", type(e).__name__)
        if record:
            save_record(_clear_tokens(record, needs_login=False))
        return {"ok": True, "revoked": revoked}


def status() -> dict:
    record = load_record()
    scopes = record.get("scopes", []) if record.get("access_token") or record.get("refresh_token") else []
    logged_in = bool(record.get("refresh_token") or record.get("access_token"))
    return {
        "logged_in": logged_in,
        "plan_enabled": logged_in and PLAN_SCOPE in scopes,
        "needs_login": bool(record.get("needs_login")),
        "email": (record.get("email") or "") if logged_in else "",
        "scopes": scopes,
        "expires_at": record.get("expires_at") if logged_in else None,
        "client_registered": bool(record.get("client_id")),
        "login_in_progress": bool(_login_state["in_progress"]),
        "login_error": _login_state["error"],
    }
