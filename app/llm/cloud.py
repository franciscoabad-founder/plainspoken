"""
Plainspoken - Proveedor LLM en la nube: un solo archivo para Claude, OpenAI y Groq.

Mismo patron que LiteLLM: la diferencia entre proveedores es el endpoint, el
header de auth y la forma exacta del body/respuesta - no hace falta una clase
por proveedor. `CloudLLM(provider)` se instancia una vez por proveedor desde
el registry (app/llm/__init__.py).

Igual que con Groq STT: esto es opt-in. El texto (prompts, transcripciones)
sale de esta maquina hacia la API elegida. Nunca es el default.
"""

import contextlib
import contextvars
import logging
import re
import threading
import time

import httpx

import config

logger = logging.getLogger(__name__)

# Reintentos ante errores transitorios (429 rate limit, 5xx). Un rate limit
# pasajero de Groq no debe perder la minuta de una reunion.
_RETRY_STATUSES = {429, 500, 502, 503, 504}
# 6 intentos con espera de hasta 60s: el 429 de Groq es por tokens POR MINUTO,
# y una minuta map-reduce de una reunion larga dispara varias requests
# seguidas. Con 4 intentos y 1+2+4s el limite seguia vigente y se perdia la
# minuta (reunion 200, 16-oct-2026).
_MAX_RETRIES = 6
_MAX_WAIT = 60.0

# ---------------------------------------------------------------------------
# Cliente HTTP compartido (keep-alive). Abrir una conexion TLS nueva a Groq
# cuesta 0.4-1.9 s; reusar una caliente 0.13 s. Un solo httpx.Client a nivel de
# modulo sirve al STT de Groq (app/stt/cloud_groq.py) y al LLM: mismo host,
# misma conexion. httpx.Client es thread-safe.
# ---------------------------------------------------------------------------
KEEPALIVE_EXPIRY = 120.0
_client: httpx.Client | None = None
_client_lock = threading.Lock()
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
_PREWARM_MIN_INTERVAL = 60.0
_prewarm_last = 0.0


def get_client() -> httpx.Client:
    global _client
    c = _client
    if c is not None and not c.is_closed:
        return c
    with _client_lock:
        if _client is None or _client.is_closed:
            _client = httpx.Client(
                timeout=httpx.Timeout(120.0, connect=10.0),
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=6,
                                    keepalive_expiry=KEEPALIVE_EXPIRY),
            )
        return _client


def http_post(url: str, **kwargs) -> httpx.Response:
    """POST por el cliente compartido. Si el servidor cerro el socket keep-alive
    justo antes de usarlo (RemoteProtocolError), reintenta UNA vez sobre una
    conexion nueva: es un artefacto del pooling, no un fallo real. Los
    llamadores deben pasar bodies re-enviables (bytes/json, no file objects)."""
    client = get_client()
    try:
        return client.post(url, **kwargs)
    except httpx.RemoteProtocolError:
        return client.post(url, **kwargs)


def prewarm(url: str = GROQ_MODELS_URL, api_key: str = "", force: bool = False) -> bool:
    """Calienta la conexion TLS en un thread daemon (GET barato). Se llama al
    apretar el hotkey para que la conexion ya este abierta al soltarlo. Errores
    tragados; como mucho una vez por ~60 s. Devuelve True si lanzo el thread."""
    global _prewarm_last
    api_key = (api_key or "").strip()
    if not api_key:
        return False
    now = time.monotonic()
    with _client_lock:
        if not force and now - _prewarm_last < _PREWARM_MIN_INTERVAL:
            return False
        _prewarm_last = now

    def _run():
        try:
            get_client().get(url, headers={"Authorization": f"Bearer {api_key}"},
                             timeout=httpx.Timeout(5.0))
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True, name="http-prewarm").start()
    return True


def prewarm_groq() -> bool:
    return prewarm(GROQ_MODELS_URL, config.get("groq_api_key") or "")


# ---------------------------------------------------------------------------
# Modo rapido (cleanup del dictado): UN solo intento, sin sleeps de reintento,
# y cooldown tras un 429. Se activa con `with fast_mode(timeout):` (contextvar,
# asi no cambia la firma de generate()); las reuniones no lo usan y conservan
# sus 6 reintentos.
# ---------------------------------------------------------------------------
_fast_ctx: contextvars.ContextVar = contextvars.ContextVar("flow_llm_fast", default=None)
DEFAULT_COOLDOWN = 20.0
MAX_COOLDOWN = 120.0
_cooldown_until: dict = {}
_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h)")


class RateLimitCooldown(RuntimeError):
    """El cleanup se salta sin llamar a la API porque hubo un 429 reciente."""


@contextlib.contextmanager
def fast_mode(timeout: float):
    token = _fast_ctx.set(float(timeout))
    try:
        yield
    finally:
        _fast_ctx.reset(token)


def _parse_duration(value: str) -> float | None:
    """'6.66s', '2m59.56s', '850ms' -> segundos."""
    parts = _DURATION_RE.findall(value or "")
    if not parts:
        return None
    mult = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
    return sum(float(n) * mult[u] for n, u in parts)


def _cooldown_seconds(resp: httpx.Response) -> float:
    secs = None
    ra = resp.headers.get("Retry-After")
    if ra:
        try:
            secs = float(ra)
        except ValueError:
            secs = None
    if not secs or secs <= 0:
        secs = _parse_duration(resp.headers.get("x-ratelimit-reset-tokens", ""))
    if not secs or secs <= 0:
        secs = DEFAULT_COOLDOWN
    return min(max(secs, 0.5), MAX_COOLDOWN)


def _retry_after_seconds(resp: httpx.Response, attempt: int) -> float:
    """Segundos a esperar: respeta el header Retry-After si viene, si no
    backoff exponencial suave (1, 2, 4, 8s)."""
    ra = resp.headers.get("Retry-After")
    if ra:
        try:
            return min(float(ra) + 1.0, _MAX_WAIT)
        except ValueError:
            pass
    return min(float(5 * 2 ** attempt), _MAX_WAIT)


def _post_with_retry(url: str, *, headers: dict, json: dict, timeout: float,
                     max_attempts: int | None = None) -> httpx.Response:
    """`max_attempts=1`: un solo intento, sin sleeps (cleanup del dictado)."""
    n = max_attempts or _MAX_RETRIES
    last = None
    for attempt in range(n):
        try:
            resp = http_post(url, headers=headers, json=json, timeout=timeout)
        except httpx.TransportError as e:
            if attempt >= n - 1:
                raise
            wait = min(float(5 * 2 ** attempt), _MAX_WAIT)
            logger.warning("LLM %s: error de red %s, reintento en %.0fs", url, e, wait)
            time.sleep(wait)
            continue
        if resp.status_code in _RETRY_STATUSES and attempt < n - 1:
            wait = _retry_after_seconds(resp, attempt)
            logger.warning("LLM %s: %s, reintento %s/%s en %.1fs",
                           url, resp.status_code, attempt + 1, n, wait)
            time.sleep(wait)
            last = resp
            continue
        return resp
    return last


async def _apost_with_retry(client: httpx.AsyncClient, url: str, *, headers: dict, json: dict) -> httpx.Response:
    import asyncio
    last = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = await client.post(url, headers=headers, json=json)
        except httpx.TransportError as e:
            if attempt >= _MAX_RETRIES - 1:
                raise
            wait = min(float(5 * 2 ** attempt), _MAX_WAIT)
            logger.warning("LLM %s: error de red %s, reintento en %.0fs", url, e, wait)
            await asyncio.sleep(wait)
            continue
        if resp.status_code in _RETRY_STATUSES and attempt < _MAX_RETRIES - 1:
            wait = _retry_after_seconds(resp, attempt)
            logger.warning("LLM %s: %s, reintento %s/%s en %.1fs",
                           url, resp.status_code, attempt + 1, _MAX_RETRIES, wait)
            await asyncio.sleep(wait)
            last = resp
            continue
        return resp
    return last

_PROVIDERS = {
    "anthropic": {
        "url": "https://api.anthropic.com/v1/messages",
        "default_model": "claude-3-5-haiku-20241022",
        "api_key_setting": "anthropic_api_key",
        "model_setting": "anthropic_llm_model",
        "models": ["claude-3-5-haiku-20241022", "claude-3-5-sonnet-20241022"],
    },
    "openai": {
        "url": "https://api.openai.com/v1/chat/completions",
        "default_model": "gpt-4o-mini",
        "api_key_setting": "openai_api_key",
        "model_setting": "openai_llm_model",
        "models": ["gpt-4o-mini", "gpt-4o"],
    },
    "groq": {
        "url": "https://api.groq.com/openai/v1/chat/completions",
        # llama-3.3-70b-versatile fue decomisionado por Groq el 16-ago-2026
        # (ver https://console.groq.com/docs/deprecations) - las minutas
        # fallaban con 404 Not Found contra /chat/completions desde entonces
        # (confirmado en flow_runtime.log, reunion 123). Groq recomienda
        # openai/gpt-oss-120b como reemplazo.
        "default_model": "openai/gpt-oss-120b",
        "api_key_setting": "groq_api_key",
        "model_setting": "groq_llm_model",
        "models": ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.1-8b-instant"],
    },
    "openrouter": {
        "url": "https://openrouter.ai/api/v1/chat/completions",
        "default_model": "meta-llama/llama-3.3-70b-instruct",
        "api_key_setting": "openrouter_api_key",
        "model_setting": "openrouter_llm_model",
        "models": [
            "meta-llama/llama-3.3-70b-instruct",
            "openai/gpt-4o-mini",
            "anthropic/claude-3-haiku",
            "x-ai/grok-4.20",
        ],
    },
}


class CloudLLM:
    def __init__(self, provider: str, model_override: str | None = None,
                 extra_body: dict | None = None):
        if provider not in _PROVIDERS:
            raise ValueError(f"Proveedor LLM desconocido: {provider!r}")
        self.provider = provider
        self._spec = _PROVIDERS[provider]
        # Para el dictado: un modelo chico y sin razonamiento (qwen3.8-27b con
        # reasoning_effort=none, ~0.5 s en Groq) en vez del de las minutas.
        self._model_override = model_override
        self._extra_body = dict(extra_body or {})

    def _api_key(self) -> str:
        return (config.get(self._spec["api_key_setting"]) or "").strip()

    def _model(self) -> str:
        if self._model_override:
            return self._model_override
        return config.get(self._spec["model_setting"]) or self._spec["default_model"]

    def _require_key(self) -> str:
        key = self._api_key()
        if not key:
            raise RuntimeError(
                f"Falta la API key de {self.provider} (Settings -> Proveedores)"
            )
        return key

    def _build_request(self, prompt: str, system: str) -> tuple[dict, dict]:
        """Devuelve (headers, body) segun la forma que espera cada API."""
        key = self._require_key()
        model = self._model()

        if self.provider == "anthropic":
            headers = {
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            body = {
                "model": model,
                "max_tokens": 4096,
                "messages": [{"role": "user", "content": prompt}],
            }
            if system:
                body["system"] = system
            body.update(self._extra_body)  # p. ej. un max_tokens mayor para salidas largas
            return headers, body

        # openai, groq y openrouter comparten el formato chat/completions
        headers = {"Authorization": f"Bearer {key}"}
        if self.provider == "openrouter":
            headers["HTTP-Referer"] = "https://github.com/franciscoabad-founder/plainspoken"
            headers["X-Title"] = "Plainspoken"
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        body = {"model": model, "messages": messages, **self._extra_body}
        return headers, body

    def _extract_text(self, data: dict) -> str:
        if self.provider == "anthropic":
            return data["content"][0]["text"].strip()
        return data["choices"][0]["message"]["content"].strip()

    def _cooldown_key(self) -> tuple:
        return (self.provider, self._model())

    def cooldown_remaining(self) -> float:
        """Segundos que faltan del cooldown por 429 (0 = se puede llamar)."""
        return max(0.0, _cooldown_until.get(self._cooldown_key(), 0.0) - time.monotonic())

    def generate(self, prompt: str, system: str = "") -> str:
        headers, body = self._build_request(prompt, system)
        fast = _fast_ctx.get()
        if fast is None:
            resp = _post_with_retry(self._spec["url"], headers=headers, json=body, timeout=120.0)
        else:
            left = self.cooldown_remaining()
            if left > 0:
                raise RateLimitCooldown(f"{self.provider} en cooldown por 429 ({left:.0f}s)")
            resp = _post_with_retry(self._spec["url"], headers=headers, json=body,
                                    timeout=fast + 0.5, max_attempts=1)
            if resp.status_code == 429:
                secs = _cooldown_seconds(resp)
                _cooldown_until[self._cooldown_key()] = time.monotonic() + secs
                logger.warning("LLM %s: 429 en modo rapido, cooldown %.1fs", self.provider, secs)
        resp.raise_for_status()
        return self._extract_text(resp.json())

    async def generate_async(self, prompt: str, system: str = "") -> str:
        headers, body = self._build_request(prompt, system)
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await _apost_with_retry(client, self._spec["url"], headers=headers, json=body)
            resp.raise_for_status()
            return self._extract_text(resp.json())

    def list_models(self) -> list[str]:
        # Lista curada, no un round-trip a la API: Anthropic no tiene un
        # endpoint de listado util, y OpenAI/Groq devuelven decenas de
        # modelos que no son de chat mezclados. Simplicidad sobre completitud
        # dinamica - esto es un proyecto de validacion, no un SaaS.
        return list(self._spec["models"])

    async def list_models_async(self) -> list[str]:
        return self.list_models()

    def warmup(self) -> bool:
        # Nada que precargar en una API sin estado.
        return True

    def start_warmup_retry_thread(self) -> None:
        pass

    def check_health(self) -> dict:
        has_key = bool(self._api_key())
        return {
            "reachable": has_key,
            "model_available": has_key,
            "model": self._model(),
            "error": None if has_key else f"Falta la API key de {self.provider}",
        }
