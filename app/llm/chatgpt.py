"""
Plainspoken - Proveedor LLM "chatgpt": usa el plan ChatGPT (Plus/Pro) del
usuario via "Sign in with ChatGPT", sin API key. La auth vive en
app/llm/chatgpt_auth.py.

Reglas de la doc (https://developers.openai.com/siwc/token-sharing-open-source):
- POST https://api.openai.com/v1/responses con Bearer <access_token>,
  `store: false` y `stream: true` SIEMPRE.
- Nada de rol "system" (se rechaza): las instrucciones van en `instructions`.
  Tampoco temperature ni max_output_tokens (no soportados en esta ruta).
- El resultado vale SOLO si llega `response.completed`. Si el stream corta
  antes, o llega response.failed / response.incomplete, es un error.
- Modelos: GET /v1/models con el mismo token, filtrando visibility == "list".
- 429 subscription_sharing_usage_limit_exceeded = limite del plan agotado:
  se pausan los pedidos al plan un rato y se manda al usuario a
  https://chatgpt.com/settings/usage (no se infiere cuando se resetea).

Fallback: OpenAI no cambia de forma de pago por su cuenta. Plainspoken si lo
hace, porque perder una minuta es peor: si ChatGPT falla de forma no
recuperable (sin login, 401/403/429, 503 tras reintentos) y el proveedor de
`chatgpt_fallback_provider` (default "groq") tiene key, se usa ese y queda una
linea clara en el log.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time

import httpx

import config
from app.llm import chatgpt_auth

logger = logging.getLogger(__name__)

RESPONSES_URL = "https://api.openai.com/v1/responses"
MODELS_URL = "https://api.openai.com/v1/models"
USAGE_URL = "https://chatgpt.com/settings/usage"
MODELS_CACHE_SECONDS = 600
# Tras un 429 de limite del plan no se vuelve a intentar contra ChatGPT por
# este tiempo (la doc pide pausar). No es la hora de reset: esa no se infiere.
USAGE_LIMIT_PAUSE_SECONDS = 600
_UNAVAILABLE_RETRIES = 2

# Inyectable desde los tests (httpx.MockTransport). None = red real.
_transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None


class ChatGPTError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, code: str = "",
                 fallback_ok: bool = False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.fallback_ok = fallback_ok


# ---------------------------------------------------------------------------
# SSE de /v1/responses
# ---------------------------------------------------------------------------
class _SSEAccumulator:
    """Junta los eventos SSE linea a linea. `feed(line)` por cada linea del
    stream; `result()` al terminar devuelve el texto o lanza."""

    def __init__(self):
        self._data: list[str] = []
        self._parts: list[str] = []
        self._final_text = ""
        self.completed = False

    def feed(self, line: str) -> None:
        if line == "":
            self._dispatch()
            return
        if line.startswith(":"):
            return  # comentario / keep-alive
        if line.startswith("data:"):
            self._data.append(line[5:].lstrip(" "))

    def _dispatch(self) -> None:
        if not self._data:
            return
        raw = "\n".join(self._data)
        self._data = []
        if raw.strip() == "[DONE]":
            return
        try:
            event = json.loads(raw)
        except ValueError:
            return
        etype = event.get("type", "")
        if etype == "response.output_text.delta":
            self._parts.append(event.get("delta") or "")
        elif etype == "response.completed":
            self.completed = True
            self._final_text = _output_text(event.get("response") or {})
        elif etype in ("response.failed", "error"):
            err = (event.get("response") or {}).get("error") or event.get("error") or event
            code = str(err.get("code") or "unknown") if isinstance(err, dict) else "unknown"
            msg = err.get("message", "") if isinstance(err, dict) else ""
            raise _error_for_code(code, msg, status=None)
        elif etype == "response.incomplete":
            reason = ((event.get("response") or {}).get("incomplete_details") or {}).get("reason", "")
            raise ChatGPTError(f"ChatGPT devolvio una respuesta incompleta ({reason or 'sin motivo'})",
                               code="incomplete")

    def result(self) -> str:
        self._dispatch()
        if not self.completed:
            raise ChatGPTError("El stream de ChatGPT termino sin response.completed",
                               code="stream_interrupted")
        text = "".join(self._parts) or self._final_text
        return text.strip()


def _output_text(response: dict) -> str:
    out = []
    for item in response.get("output") or []:
        for c in item.get("content") or []:
            if c.get("type") == "output_text":
                out.append(c.get("text") or "")
    return "".join(out)


def parse_sse_lines(lines) -> str:
    acc = _SSEAccumulator()
    for line in lines:
        acc.feed(line.rstrip("\r"))
    return acc.result()


def _error_for_code(code: str, message: str, status: int | None) -> ChatGPTError:
    if code == "subscription_sharing_usage_limit_exceeded" or status == 429:
        _mark_usage_limited()
        return ChatGPTError(
            f"Limite de uso alcanzado en tu plan de ChatGPT. Revisa tu plan o el limite "
            f"de esta app en {USAGE_URL}", status=status or 429, code=code or "usage_limit",
            fallback_ok=True)
    if code in ("subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"):
        return ChatGPTError(f"Uso del plan de ChatGPT no disponible por ahora ({code})",
                            status=status or 503, code=code, fallback_ok=True)
    # 401/403 (no elegible, scope, region, invalid_user): no se arregla
    # reintentando; se puede caer al fallback.
    fallback = status in (401, 403) or code.startswith(("subscription_sharing_user_not_eligible",
                                                         "subscription_sharing_invalid_user",
                                                         "chatpass_v2_"))
    return ChatGPTError(f"ChatGPT rechazo el pedido ({code or 'HTTP ' + str(status)}): {message}".rstrip(": "),
                        status=status, code=code, fallback_ok=fallback)


def _http_error(status: int, body: bytes) -> ChatGPTError:
    code, message = "", ""
    try:
        data = json.loads(body or b"{}")
        err = data.get("error")
        if isinstance(err, dict):
            code = str(err.get("code") or "")
            message = str(err.get("message") or "")
        elif "detail" in data:  # errores de admision: texto diagnostico, no codigo
            message = str(data["detail"])
    except ValueError:
        pass
    return _error_for_code(code, message[:300], status=status)


_usage_limited_until = 0.0


def _mark_usage_limited() -> None:
    global _usage_limited_until
    _usage_limited_until = time.time() + USAGE_LIMIT_PAUSE_SECONDS


def usage_limited() -> bool:
    return time.time() < _usage_limited_until


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------
# Override de modelo por contexto: llm_service lo fija durante las partes
# "mecanicas" de una minuta (resumenes parciales, condensado, titulo) para usar
# un modelo chico del plan (gpt-5.6-luna, ~2.5 s) y dejar el bueno para la
# minuta final. ContextVar viaja a asyncio.to_thread (copia el contexto).
import contextvars as _contextvars

model_override: _contextvars.ContextVar = _contextvars.ContextVar("chatgpt_model_override", default=None)


class ChatGPTLLM:
    provider = "chatgpt"

    def __init__(self):
        self._models_cache: tuple[float, str, list[dict]] | None = None

    # -- modelos -----------------------------------------------------------
    def list_model_choices(self) -> list[dict]:
        """[{slug, display_name}] visibles para la cuenta, en el orden del
        server. Cache de 10 min por cuenta. Sin login devuelve []."""
        try:
            token = chatgpt_auth.get_access_token()
        except chatgpt_auth.ChatGPTAuthError:
            return []
        account = chatgpt_auth.load_record().get("subject", "")
        cache = self._models_cache
        if cache and cache[1] == account and time.time() - cache[0] < MODELS_CACHE_SECONDS:
            return list(cache[2])
        try:
            with httpx.Client(timeout=20.0, transport=_transport) as client:
                resp = client.get(MODELS_URL, headers={"Authorization": f"Bearer {token}"})
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:
            logger.warning("ChatGPT: no se pudo listar modelos (%s)", type(e).__name__)
            return list(cache[2]) if cache and cache[1] == account else []
        items = data.get("models")
        if items is None:
            items = data.get("data") or []
        choices = []
        for m in items:
            if not isinstance(m, dict) or m.get("visibility") != "list":
                continue
            slug = m.get("slug") or m.get("id")
            if slug:
                choices.append({"slug": slug, "display_name": m.get("display_name") or slug})
        self._models_cache = (time.time(), account, choices)
        return list(choices)

    def list_models(self) -> list[str]:
        return [c["slug"] for c in self.list_model_choices()]

    async def list_models_async(self) -> list[str]:
        return await asyncio.to_thread(self.list_models)

    def _model(self) -> str:
        override = model_override.get()
        if override:
            return override
        configured = (config.get("chatgpt_llm_model") or "").strip()
        if configured:
            return configured
        models = self.list_models()
        if not models:
            raise ChatGPTError("No hay modelos de ChatGPT disponibles para esta cuenta",
                               code="no_models", fallback_ok=True)
        return models[0]

    # -- request -----------------------------------------------------------
    @staticmethod
    def _body(prompt: str, system: str, model: str) -> dict:
        body = {
            "model": model,
            "input": [{"role": "user", "content": prompt}],
            "store": False,
            "stream": True,
        }
        if system:
            body["instructions"] = system
        # Medido 18-oct: el plan acepta reasoning.effort; "low" baja la minuta
        # de 30 a 27 s (el tiempo lo domina escribir el texto, no pensar).
        effort = (config.get("chatgpt_reasoning_effort") or "").strip()
        if effort:
            body["reasoning"] = {"effort": effort}
        return body

    def _prepare(self, prompt: str, system: str) -> tuple[str, dict]:
        if usage_limited():
            raise ChatGPTError(f"Limite de uso del plan de ChatGPT alcanzado hace poco ({USAGE_URL})",
                               status=429, code="usage_limit_paused", fallback_ok=True)
        try:
            token = chatgpt_auth.get_access_token()
        except chatgpt_auth.ChatGPTNotLoggedIn as e:
            raise ChatGPTError(str(e), code="not_logged_in", fallback_ok=True) from e
        except chatgpt_auth.ChatGPTAuthError as e:
            raise ChatGPTError(str(e), code="auth_error", fallback_ok=True) from e
        return token, self._body(prompt, system, self._model())

    def _refresh_after_401(self) -> str | None:
        try:
            return chatgpt_auth.force_refresh()
        except chatgpt_auth.ChatGPTAuthError:
            return None

    def _generate_chatgpt(self, prompt: str, system: str) -> str:
        token, body = self._prepare(prompt, system)
        refreshed = False
        attempt = 0
        while True:
            with httpx.Client(timeout=httpx.Timeout(180.0, connect=20.0), transport=_transport) as client:
                with client.stream("POST", RESPONSES_URL, json=body, headers={
                    "Authorization": f"Bearer {token}", "Content-Type": "application/json",
                    "Accept": "text/event-stream",
                }) as resp:
                    if resp.status_code == 200:
                        return parse_sse_lines(resp.iter_lines())
                    status, raw = resp.status_code, resp.read()
            if status == 401 and not refreshed:
                refreshed = True
                new_token = self._refresh_after_401()
                if new_token:
                    token = new_token
                    continue
            if status == 503 and attempt < _UNAVAILABLE_RETRIES:
                attempt += 1
                time.sleep(2 ** attempt)
                continue
            err = _http_error(status, raw)
            if status == 503:
                err.fallback_ok = True
            raise err

    async def _generate_chatgpt_async(self, prompt: str, system: str) -> str:
        token, body = await asyncio.to_thread(self._prepare, prompt, system)
        refreshed = False
        attempt = 0
        while True:
            async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=20.0),
                                         transport=_transport) as client:
                async with client.stream("POST", RESPONSES_URL, json=body, headers={
                    "Authorization": f"Bearer {token}", "Content-Type": "application/json",
                    "Accept": "text/event-stream",
                }) as resp:
                    if resp.status_code == 200:
                        acc = _SSEAccumulator()
                        async for line in resp.aiter_lines():
                            acc.feed(line.rstrip("\r"))
                        return acc.result()
                    status, raw = resp.status_code, await resp.aread()
            if status == 401 and not refreshed:
                refreshed = True
                new_token = await asyncio.to_thread(self._refresh_after_401)
                if new_token:
                    token = new_token
                    continue
            if status == 503 and attempt < _UNAVAILABLE_RETRIES:
                attempt += 1
                await asyncio.sleep(2 ** attempt)
                continue
            err = _http_error(status, raw)
            if status == 503:
                err.fallback_ok = True
            raise err

    # -- fallback ----------------------------------------------------------
    @staticmethod
    def _fallback_provider():
        name = (config.get("chatgpt_fallback_provider") or "").strip()
        if not name or name in ("none", "chatgpt"):
            return None
        from app.llm import LLM_REGISTRY, get_llm_provider
        if name not in LLM_REGISTRY:
            return None
        provider = get_llm_provider(name)
        api_key = getattr(provider, "_api_key", None)
        if callable(api_key) and not api_key():
            return None
        return name, provider

    def _fallback_or_raise(self, err: ChatGPTError):
        if not err.fallback_ok:
            raise err
        fb = self._fallback_provider()
        if fb is None:
            raise err
        logger.warning("ChatGPT fallo (%s); usando fallback '%s' para este pedido", err, fb[0])
        return fb[1]

    def generate(self, prompt: str, system: str = "") -> str:
        try:
            return self._generate_chatgpt(prompt, system)
        except ChatGPTError as e:
            return self._fallback_or_raise(e).generate(prompt, system)

    async def generate_async(self, prompt: str, system: str = "") -> str:
        try:
            return await self._generate_chatgpt_async(prompt, system)
        except ChatGPTError as e:
            return await self._fallback_or_raise(e).generate_async(prompt, system)

    # -- resto del Protocol ------------------------------------------------
    def warmup(self) -> bool:
        return True

    def start_warmup_retry_thread(self) -> None:
        pass

    def check_health(self) -> dict:
        # Sin round-trip: no gastar plan en un health-check.
        st = chatgpt_auth.status()
        ok = st["plan_enabled"] and not usage_limited()
        if not st["logged_in"]:
            error = "ChatGPT no conectado (Settings -> Proveedores)"
        elif not st["plan_enabled"]:
            error = "La cuenta de ChatGPT no autorizo el uso del plan"
        elif usage_limited():
            error = "Limite de uso del plan de ChatGPT alcanzado"
        else:
            error = None
        return {
            "reachable": ok,
            "model_available": ok,
            "model": (config.get("chatgpt_llm_model") or "") or "auto",
            "error": error,
        }
