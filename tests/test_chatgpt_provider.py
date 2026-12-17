"""Tests del proveedor "chatgpt" (Sign in with ChatGPT, plan del usuario).

Nunca pegan a la red: todo HTTP pasa por httpx.MockTransport (tests/conftest.py
bloquea la red por default y aisla el store de tokens en un tmp_path).
"""

import asyncio
import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

import config
from app.llm import available_providers, chatgpt, chatgpt_auth, get_llm_provider
from app.llm.chatgpt import ChatGPTError, ChatGPTLLM, parse_sse_lines

PLAN_SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _b64(d: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()


def _fake_jwt(claims: dict) -> str:
    return f"{_b64({'alg': 'RS256'})}.{_b64(claims)}.firma"


def _form(request: httpx.Request) -> dict:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


def _set_transport(module, handler):
    module._transport = httpx.MockTransport(handler)


def _save_session(expires_in: float = 3600, scopes: str = PLAN_SCOPES, **extra):
    record = {
        "client_id": "oaiapp_test123",
        "ext_agent_host_id": "urn:uuid:00000000-0000-4000-8000-000000000000",
        "subject": "user-abc",
        "email": "user@example.com",
        "access_token": "AT-viejo",
        "refresh_token": "RT-viejo",
        "id_token": "idt",
        "token_type": "Bearer",
        "expires_at": time.time() + expires_in,
        "scopes": scopes.split(),
    }
    record.update(extra)
    chatgpt_auth.save_record(record)
    return record


def _sse(*events) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def _config_with(monkeypatch, overrides: dict):
    original = config.get
    monkeypatch.setattr(config, "get", lambda k: overrides[k] if k in overrides else original(k))


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------
def test_chatgpt_registrado_en_el_registry():
    assert "chatgpt" in available_providers()
    assert isinstance(get_llm_provider("chatgpt"), ChatGPTLLM)


def test_llm_provider_default_sigue_siendo_local():
    assert config._DEFAULTS["llm_provider"] == "local"
    assert config._DEFAULTS["chatgpt_llm_model"] == ""
    assert config._DEFAULTS["chatgpt_fallback_provider"] == "groq"


# ---------------------------------------------------------------------------
# PKCE + URL de authorize
# ---------------------------------------------------------------------------
def test_pkce_verifier_y_challenge_s256():
    verifier, challenge = chatgpt_auth.generate_pkce()
    assert 43 <= len(verifier) <= 128
    assert set(verifier) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected
    assert "=" not in challenge
    # Cada intento es distinto
    assert chatgpt_auth.generate_pkce()[0] != verifier


def test_authorize_url_primer_registro():
    url = chatgpt_auth.build_authorize_url(
        client_id="dynamic_agent_client", is_new=True, host_id="urn:uuid:x",
        redirect_uri="http://127.0.0.1:1455/auth/callback", state="S", nonce="N", challenge="C",
        id_token_hint="no-debe-ir")
    parsed = urlparse(url)
    q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == chatgpt_auth.AUTHORIZE_URL
    assert q["client_id"] == "dynamic_agent_client"
    assert q["agent_name_hint"] == "Plainspoken"
    assert q["ext_agent_host_id"] == "urn:uuid:x"
    assert q["scope"] == PLAN_SCOPES
    assert q["resource"] == "https://api.openai.com/v1"
    assert q["code_challenge_method"] == "S256"
    assert q["redirect_uri"].startswith("http://127.0.0.1:")
    assert "id_token_hint" not in q


def test_authorize_url_reautorizacion_sin_agent_name_hint():
    url = chatgpt_auth.build_authorize_url(
        client_id="oaiapp_1", is_new=False, host_id="urn:uuid:x",
        redirect_uri="http://127.0.0.1:1455/auth/callback", state="S", nonce="N", challenge="C",
        id_token_hint="IDT")
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert q["client_id"] == "oaiapp_1"
    assert "agent_name_hint" not in q
    assert q["id_token_hint"] == "IDT"


def test_host_id_estable_y_opaco():
    a = chatgpt_auth.get_host_id()
    b = chatgpt_auth.get_host_id()
    assert a == b
    assert a.startswith("urn:uuid:")


# ---------------------------------------------------------------------------
# Callback + intercambio del code
# ---------------------------------------------------------------------------
def _ok_token_handler(seen: list, nonce: str = "N1", aud: str = "oaiapp_new"):
    def handler(request: httpx.Request):
        seen.append(request)
        return httpx.Response(200, json={
            "access_token": "AT-1", "refresh_token": "RT-1", "token_type": "Bearer",
            "expires_in": 3600, "scope": PLAN_SCOPES,
            "id_token": _fake_jwt({"iss": "https://auth.openai.com", "aud": aud, "sub": "user-abc",
                                   "email": "user@example.com", "nonce": nonce,
                                   "exp": time.time() + 600}),
        })
    return handler


def test_complete_login_state_invalido_no_intercambia(monkeypatch):
    seen = []
    _set_transport(chatgpt_auth, _ok_token_handler(seen))
    with pytest.raises(chatgpt_auth.ChatGPTAuthError, match="state"):
        chatgpt_auth.complete_login(
            {"state": "otro", "code": "c", "client_id": "oaiapp_new"}, state="S", nonce="N1",
            verifier="v", redirect_uri="http://127.0.0.1:1455/auth/callback",
            pending_client_id=None, host_id="urn:uuid:x")
    assert seen == []


def test_complete_login_registro_sin_client_id_es_incompleto():
    with pytest.raises(chatgpt_auth.ChatGPTAuthError, match="incompleto"):
        chatgpt_auth.complete_login(
            {"state": "S", "code": "c"}, state="S", nonce="N1", verifier="v",
            redirect_uri="http://127.0.0.1:1455/auth/callback", pending_client_id=None,
            host_id="urn:uuid:x")


def test_complete_login_ok_guarda_sesion(monkeypatch):
    seen = []
    _set_transport(chatgpt_auth, _ok_token_handler(seen))
    monkeypatch.setattr(chatgpt_auth, "_verify_signature", chatgpt_auth._decode_jwt_payload)
    record = chatgpt_auth.complete_login(
        {"state": "S", "code": "CODE", "client_id": "oaiapp_new"}, state="S", nonce="N1",
        verifier="VERIF", redirect_uri="http://127.0.0.1:1455/auth/callback",
        pending_client_id=None, host_id="urn:uuid:x")

    form = _form(seen[0])
    assert str(seen[0].url) == chatgpt_auth.TOKEN_URL
    assert form == {
        "grant_type": "authorization_code", "client_id": "oaiapp_new", "code": "CODE",
        "code_verifier": "VERIF", "redirect_uri": "http://127.0.0.1:1455/auth/callback",
        "resource": "https://api.openai.com/v1",
    }
    assert record["email"] == "user@example.com"
    st = chatgpt_auth.status()
    assert st["logged_in"] and st["plan_enabled"]
    assert st["email"] == "user@example.com"
    assert chatgpt_auth.load_record()["client_id"] == "oaiapp_new"


def test_complete_login_nonce_invalido_rechaza(monkeypatch):
    _set_transport(chatgpt_auth, _ok_token_handler([], nonce="OTRO"))
    monkeypatch.setattr(chatgpt_auth, "_verify_signature", chatgpt_auth._decode_jwt_payload)
    with pytest.raises(chatgpt_auth.ChatGPTAuthError, match="nonce"):
        chatgpt_auth.complete_login(
            {"state": "S", "code": "CODE", "client_id": "oaiapp_new"}, state="S", nonce="N1",
            verifier="v", redirect_uri="http://127.0.0.1:1455/auth/callback",
            pending_client_id=None, host_id="urn:uuid:x")
    assert not chatgpt_auth.status()["logged_in"]


def test_login_sin_scope_de_plan_no_habilita_inferencia(monkeypatch):
    def handler(request):
        return httpx.Response(200, json={
            "access_token": "AT", "refresh_token": "RT", "expires_in": 3600,
            "scope": "openid profile email offline_access",
            "id_token": _fake_jwt({"iss": "https://auth.openai.com", "aud": "oaiapp_new",
                                   "sub": "u", "nonce": "N1", "exp": time.time() + 600}),
        })
    _set_transport(chatgpt_auth, handler)
    monkeypatch.setattr(chatgpt_auth, "_verify_signature", chatgpt_auth._decode_jwt_payload)
    chatgpt_auth.complete_login(
        {"state": "S", "code": "c", "client_id": "oaiapp_new"}, state="S", nonce="N1",
        verifier="v", redirect_uri="http://127.0.0.1:1455/auth/callback",
        pending_client_id=None, host_id="urn:uuid:x")
    st = chatgpt_auth.status()
    assert st["logged_in"] and not st["plan_enabled"]
    with pytest.raises(chatgpt_auth.ChatGPTNotLoggedIn):
        chatgpt_auth.get_access_token()


# ---------------------------------------------------------------------------
# Store atomico
# ---------------------------------------------------------------------------
def test_store_atomico_no_deja_tmp_y_no_corrompe_si_falla(monkeypatch):
    _save_session()
    path = chatgpt_auth._auth_file()
    assert json.loads(path.read_text(encoding="utf-8"))["refresh_token"] == "RT-viejo"
    assert not list(path.parent.glob("*.tmp"))

    def boom(src, dst):
        raise OSError("disco lleno")
    monkeypatch.setattr(chatgpt_auth.os, "replace", boom)
    with pytest.raises(OSError):
        chatgpt_auth.save_record({"refresh_token": "RT-nuevo"})
    # El archivo original sigue entero
    assert json.loads(path.read_text(encoding="utf-8"))["refresh_token"] == "RT-viejo"


def test_store_vive_fuera_del_repo():
    assert config.BASE_DIR not in chatgpt_auth._default_auth_dir().parents


# ---------------------------------------------------------------------------
# Refresh
# ---------------------------------------------------------------------------
def test_token_vigente_no_refresca():
    _save_session(expires_in=3600)
    assert chatgpt_auth.get_access_token() == "AT-viejo"  # transporte bloqueado: no hubo red


def test_refresh_si_faltan_menos_de_5_min_y_rota_el_refresh_token():
    _save_session(expires_in=120)
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"access_token": "AT-nuevo", "refresh_token": "RT-nuevo",
                                         "expires_in": 3600, "scope": PLAN_SCOPES})
    _set_transport(chatgpt_auth, handler)

    assert chatgpt_auth.get_access_token() == "AT-nuevo"
    form = _form(seen[0])
    assert form == {"grant_type": "refresh_token", "client_id": "oaiapp_test123",
                    "refresh_token": "RT-viejo", "resource": "https://api.openai.com/v1"}
    assert "scope" not in form
    rec = chatgpt_auth.load_record()
    assert rec["refresh_token"] == "RT-nuevo"
    assert rec["expires_at"] > time.time() + 3000


def test_refresh_invalid_grant_borra_tokens_y_pide_login():
    _save_session(expires_in=10)
    _set_transport(chatgpt_auth, lambda r: httpx.Response(400, json={"error": "invalid_grant"}))
    with pytest.raises(chatgpt_auth.ChatGPTNotLoggedIn):
        chatgpt_auth.get_access_token()
    rec = chatgpt_auth.load_record()
    assert "refresh_token" not in rec and "access_token" not in rec
    assert rec["client_id"] == "oaiapp_test123"  # el registro se conserva
    st = chatgpt_auth.status()
    assert st["needs_login"] and not st["logged_in"]


def test_refresh_error_transitorio_conserva_credenciales():
    _save_session(expires_in=10)
    _set_transport(chatgpt_auth, lambda r: httpx.Response(502, text="bad gateway"))
    with pytest.raises(chatgpt_auth.ChatGPTAuthError):
        chatgpt_auth.get_access_token()
    assert chatgpt_auth.load_record()["refresh_token"] == "RT-viejo"


def test_sin_sesion_lanza_not_logged_in():
    with pytest.raises(chatgpt_auth.ChatGPTNotLoggedIn):
        chatgpt_auth.get_access_token()


def test_logout_revoca_y_conserva_registro():
    _save_session()
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(200, json={"revocation_endpoint": "https://auth.openai.com/oauth/revoke"})
        return httpx.Response(200)
    _set_transport(chatgpt_auth, handler)
    assert chatgpt_auth.logout() == {"ok": True, "revoked": True}
    assert _form(seen[1]) == {"token": "RT-viejo", "token_type_hint": "refresh_token",
                              "client_id": "oaiapp_test123"}
    rec = chatgpt_auth.load_record()
    assert "refresh_token" not in rec and "id_token" not in rec
    assert rec["client_id"] == "oaiapp_test123"
    assert not chatgpt_auth.status()["logged_in"]


# ---------------------------------------------------------------------------
# SSE de /v1/responses
# ---------------------------------------------------------------------------
def test_sse_junta_deltas_y_exige_completed():
    lines = _sse(
        {"type": "response.created", "response": {}},
        {"type": "response.output_text.delta", "delta": "Hola "},
        {"type": "response.output_text.delta", "delta": "mundo"},
        {"type": "response.completed", "response": {"output": []}},
    ).decode().split("\n")
    assert parse_sse_lines(lines) == "Hola mundo"


def test_sse_sin_completed_es_error():
    lines = _sse(
        {"type": "response.output_text.delta", "delta": "Hola"},
    ).decode().split("\n")
    with pytest.raises(ChatGPTError, match="response.completed"):
        parse_sse_lines(lines)


def test_sse_failed_por_limite_de_uso():
    lines = _sse(
        {"type": "response.output_text.delta", "delta": "Ho"},
        {"type": "response.failed", "response": {"error": {
            "code": "subscription_sharing_usage_limit_exceeded", "message": "limit"}}},
    ).decode().split("\n")
    with pytest.raises(ChatGPTError) as exc:
        parse_sse_lines(lines)
    assert exc.value.fallback_ok
    assert chatgpt.usage_limited()


def test_sse_incomplete_es_error():
    lines = _sse({"type": "response.incomplete",
                  "response": {"incomplete_details": {"reason": "max_output_tokens"}}}).decode().split("\n")
    with pytest.raises(ChatGPTError, match="incompleta"):
        parse_sse_lines(lines)


def test_sse_usa_output_del_completed_si_no_hubo_deltas():
    lines = _sse({"type": "response.completed", "response": {"output": [
        {"type": "message", "content": [{"type": "output_text", "text": "Texto final"}]}]}}
    ).decode().split("\n")
    assert parse_sse_lines(lines) == "Texto final"


# ---------------------------------------------------------------------------
# Provider end-to-end (mockeado)
# ---------------------------------------------------------------------------
def _responses_ok_handler(seen):
    def handler(request: httpx.Request):
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(
            {"type": "response.output_text.delta", "delta": "Minuta "},
            {"type": "response.output_text.delta", "delta": "lista"},
            {"type": "response.completed", "response": {}},
        ))
    return handler


def test_generate_manda_body_valido_para_la_ruta(monkeypatch):
    _save_session()
    _config_with(monkeypatch, {"chatgpt_llm_model": "gpt-test"})
    seen = []
    _set_transport(chatgpt, _responses_ok_handler(seen))

    out = ChatGPTLLM().generate("resumi esto", system="sos un asistente")
    assert out == "Minuta lista"
    req = seen[0]
    assert str(req.url) == "https://api.openai.com/v1/responses"
    assert req.headers["authorization"] == "Bearer AT-viejo"
    body = json.loads(req.content)
    assert body["store"] is False and body["stream"] is True
    assert body["model"] == "gpt-test"
    assert body["instructions"] == "sos un asistente"
    assert body["input"] == [{"role": "user", "content": "resumi esto"}]
    assert all(m["role"] != "system" for m in body["input"])
    assert "temperature" not in body and "max_output_tokens" not in body


def test_generate_async(monkeypatch):
    _save_session()
    _config_with(monkeypatch, {"chatgpt_llm_model": "gpt-test"})
    _set_transport(chatgpt, _responses_ok_handler([]))
    assert asyncio.run(ChatGPTLLM().generate_async("hola")) == "Minuta lista"


def test_list_models_filtra_visibility_list():
    _save_session()

    def handler(request):
        assert request.url.path == "/v1/models"
        return httpx.Response(200, json={"models": [
            {"slug": "gpt-a", "display_name": "GPT A", "visibility": "list"},
            {"slug": "gpt-oculto", "display_name": "X", "visibility": "hide"},
            {"slug": "gpt-b", "display_name": "GPT B", "visibility": "list"},
        ]})
    _set_transport(chatgpt, handler)
    provider = ChatGPTLLM()
    assert provider.list_models() == ["gpt-a", "gpt-b"]
    assert provider.list_model_choices()[0] == {"slug": "gpt-a", "display_name": "GPT A"}


def test_sin_modelo_configurado_usa_el_primero_listado(monkeypatch):
    _save_session()
    _config_with(monkeypatch, {"chatgpt_llm_model": ""})
    seen = []

    def handler(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"models": [{"slug": "gpt-primero", "visibility": "list"}]})
        return _responses_ok_handler(seen)(request)
    _set_transport(chatgpt, handler)
    ChatGPTLLM().generate("hola")
    assert json.loads(seen[0].content)["model"] == "gpt-primero"


# ---------------------------------------------------------------------------
# Fallback
# ---------------------------------------------------------------------------
class _FakeGroq:
    def __init__(self, key="gsk_x"):
        self.key = key
        self.calls = []

    def _api_key(self):
        return self.key

    def generate(self, prompt, system=""):
        self.calls.append(prompt)
        return "desde groq"

    async def generate_async(self, prompt, system=""):
        self.calls.append(prompt)
        return "desde groq"


def _patch_fallback(monkeypatch, fake):
    import app.llm as llm_pkg
    original = llm_pkg.get_llm_provider
    monkeypatch.setattr(llm_pkg, "get_llm_provider", lambda n: fake if n == "groq" else original(n))


def test_fallback_a_groq_ante_429(monkeypatch):
    _save_session()
    _config_with(monkeypatch, {"chatgpt_llm_model": "gpt-test", "chatgpt_fallback_provider": "groq"})
    _set_transport(chatgpt, lambda r: httpx.Response(429, json={"error": {
        "code": "subscription_sharing_usage_limit_exceeded", "message": "limit"}}))
    fake = _FakeGroq()
    _patch_fallback(monkeypatch, fake)

    assert ChatGPTLLM().generate("minuta") == "desde groq"
    assert fake.calls == ["minuta"]
    assert chatgpt.usage_limited()
    # Pausado: el siguiente pedido ni intenta ChatGPT (transporte bloqueado
    # devolveria AssertionError si lo hiciera).
    _set_transport(chatgpt, lambda r: (_ for _ in ()).throw(AssertionError("no deberia llamar")))
    assert ChatGPTLLM().generate("otra") == "desde groq"


def test_fallback_async_sin_login(monkeypatch):
    _config_with(monkeypatch, {"chatgpt_fallback_provider": "groq"})
    fake = _FakeGroq()
    _patch_fallback(monkeypatch, fake)
    assert asyncio.run(ChatGPTLLM().generate_async("hola")) == "desde groq"


def test_sin_key_del_fallback_propaga_el_error(monkeypatch):
    _save_session()
    _config_with(monkeypatch, {"chatgpt_llm_model": "gpt-test", "chatgpt_fallback_provider": "groq"})
    _set_transport(chatgpt, lambda r: httpx.Response(429, json={"error": {
        "code": "subscription_sharing_usage_limit_exceeded"}}))
    _patch_fallback(monkeypatch, _FakeGroq(key=""))
    with pytest.raises(ChatGPTError, match="Limite de uso"):
        ChatGPTLLM().generate("minuta")


def test_400_unsupported_no_cae_al_fallback(monkeypatch):
    _save_session()
    _config_with(monkeypatch, {"chatgpt_llm_model": "gpt-test", "chatgpt_fallback_provider": "groq"})
    _set_transport(chatgpt, lambda r: httpx.Response(400, json={"error": {
        "code": "subscription_sharing_unsupported_capability", "param": "temperature"}}))
    fake = _FakeGroq()
    _patch_fallback(monkeypatch, fake)
    with pytest.raises(ChatGPTError):
        ChatGPTLLM().generate("minuta")
    assert fake.calls == []


def test_401_refresca_una_vez_y_reintenta(monkeypatch):
    _save_session()
    _config_with(monkeypatch, {"chatgpt_llm_model": "gpt-test"})
    _set_transport(chatgpt_auth, lambda r: httpx.Response(200, json={
        "access_token": "AT-nuevo", "refresh_token": "RT-nuevo", "expires_in": 3600, "scope": PLAN_SCOPES}))
    seen = []

    def handler(request):
        seen.append(request.headers["authorization"])
        if request.headers["authorization"] == "Bearer AT-viejo":
            return httpx.Response(401, json={"detail": "token rechazado"})
        return _responses_ok_handler([])(request)
    _set_transport(chatgpt, handler)
    assert ChatGPTLLM().generate("hola") == "Minuta lista"
    assert seen == ["Bearer AT-viejo", "Bearer AT-nuevo"]


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
def test_api_status_y_logout():
    from web.api import chatgpt_logout, chatgpt_status
    st = asyncio.run(chatgpt_status())
    assert st["logged_in"] is False
    assert st["usage_url"] == "https://chatgpt.com/settings/usage"
    assert asyncio.run(chatgpt_logout())["ok"] is True


def test_settings_update_acepta_campos_chatgpt():
    from web.api import SettingsUpdate
    m = SettingsUpdate.model_validate({"chatgpt_llm_model": "gpt-x", "chatgpt_fallback_provider": "groq"})
    assert m.chatgpt_llm_model == "gpt-x"


# ---------------------------------------------------------------------------
# Listener loopback (sin navegador real: webbrowser.open simula el redirect)
# ---------------------------------------------------------------------------
def test_login_worker_recibe_callback_en_127_0_0_1(monkeypatch):
    import threading
    import urllib.request

    captured = {}

    def fake_open(url):
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        captured["auth_query"] = q
        cb = f"{q['redirect_uri']}?code=CODE&state={q['state']}&client_id=oaiapp_new"

        def hit():
            with urllib.request.urlopen(cb, timeout=5) as r:
                captured["page"] = r.read().decode()
        threading.Thread(target=hit, daemon=True).start()
        return True

    def fake_complete(params, **kw):
        captured["params"] = params
        captured["redirect_uri"] = kw["redirect_uri"]
        return {}

    monkeypatch.setattr(chatgpt_auth.webbrowser, "open", fake_open)
    monkeypatch.setattr(chatgpt_auth, "complete_login", fake_complete)
    chatgpt_auth.start_login()
    chatgpt_auth._login_state["thread"].join(timeout=10)

    assert chatgpt_auth.status()["login_in_progress"] is False
    assert chatgpt_auth.status()["login_error"] is None
    assert captured["params"]["code"] == "CODE"
    assert captured["redirect_uri"].startswith("http://127.0.0.1:")
    assert captured["redirect_uri"].endswith("/auth/callback")
    assert captured["auth_query"]["client_id"] == "dynamic_agent_client"
    assert "Listo" in captured["page"]
