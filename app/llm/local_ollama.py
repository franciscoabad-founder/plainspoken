"""
Plainspoken - Proveedor LLM local (Ollama). Antes era todo app/ollama_service.py;
la parte de "mandar un prompt, traer texto" se movio aca tal cual al agregar
soporte para proveedores en la nube. La construccion de prompts (cleanup,
minuta, titulo) es logica de texto pura y quedo en app/llm_service.py, la
fachada - no varia segun el proveedor.
"""

import logging
import threading
import time

import httpx

import config

logger = logging.getLogger(__name__)


def _call_ollama(prompt: str, system: str = "") -> str:
    """Call Ollama generate API synchronously."""
    url = config.get("ollama_url")
    model = config.get("ollama_model")

    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
    }
    if system:
        payload["system"] = system

    resp = httpx.post(
        f"{url}/api/generate",
        json=payload,
        timeout=120.0,
    )
    resp.raise_for_status()
    return resp.json()["response"].strip()


async def _call_ollama_async(prompt: str, system: str = "") -> str:
    """Call Ollama generate API asynchronously."""
    url = config.get("ollama_url")
    model = config.get("ollama_model")

    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
    }
    if system:
        payload["system"] = system

    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(f"{url}/api/generate", json=payload)
        resp.raise_for_status()
        return resp.json()["response"].strip()


def list_models() -> list[str]:
    """List available Ollama models."""
    url = config.get("ollama_url")
    try:
        resp = httpx.get(f"{url}/api/tags", timeout=10.0)
        resp.raise_for_status()
        data = resp.json()
        return [m["name"] for m in data.get("models", [])]
    except Exception:
        return []


async def list_models_async() -> list[str]:
    url = config.get("ollama_url")
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{url}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            return [m["name"] for m in data.get("models", [])]
    except Exception:
        return []


def check_health() -> dict:
    """Round-trip real y barato a Ollama (localhost, timeout de 2s) - el
    mismo chequeo que ya hacia web/api.py antes de que existieran multiples
    proveedores, movido aca para no duplicarlo."""
    import requests
    try:
        url = (config.get("ollama_url") or "").rstrip("/") + "/api/tags"
        r = requests.get(url, timeout=2)
        models = [m.get("name") or "" for m in r.json().get("models", [])]
        target = config.get("ollama_model") or ""
        return {
            "reachable": True,
            "model_available": any(target in m for m in models),
            "model": target,
            "error": None,
        }
    except Exception as e:
        return {"reachable": False, "model_available": False,
                "model": config.get("ollama_model"), "error": str(e)}


def warmup_model(keep_alive: str = "-1") -> bool:
    """Load the configured Gemma model into VRAM without generating text,
    so the first real cleanup/minuta call doesn't pay the load cost.
    `prompt=""` makes Ollama only load the model; `keep_alive=-1` keeps it
    resident indefinitely. Never raises."""
    url = config.get("ollama_url")
    model = config.get("ollama_model")
    try:
        resp = httpx.post(
            f"{url}/api/generate",
            json={
                "model": model,
                "prompt": "",
                "keep_alive": -1,
                "stream": False,
            },
            timeout=120.0,
        )
        if 200 <= resp.status_code < 300:
            logger.info("[Ollama] Modelo %s precargado (keep_alive=-1)", model)
            return True
        logger.warning(
            "[Ollama] Fallo al precargar modelo %s: status %s", model, resp.status_code
        )
        return False
    except Exception as e:
        logger.warning("[Ollama] Fallo al precargar modelo %s: %s", model, e)
        return False


def start_warmup_retry_thread():
    """Launch a daemon thread that warms up the Ollama model, retrying if
    Ollama isn't up yet right after boot, and re-warming periodically as a
    defensive keep-alive. Never allowed to crash the process."""

    def _run():
        try:
            max_attempts = 20
            retry_interval = 30
            keepalive_interval = 30 * 60

            success = False
            for attempt in range(1, max_attempts + 1):
                try:
                    if warmup_model():
                        success = True
                        break
                except Exception as e:
                    logger.warning("[Ollama] Error en intento de precarga: %s", e)
                time.sleep(retry_interval)

            if not success:
                logger.warning(
                    "[Ollama] No se pudo precargar el modelo tras %d intentos", max_attempts
                )
                return

            while True:
                time.sleep(keepalive_interval)
                try:
                    warmup_model()
                except Exception as e:
                    logger.warning("[Ollama] Error en keep-alive periodico: %s", e)
        except Exception as e:
            logger.warning("[Ollama] Error fatal en thread de warmup (ignorado): %s", e)

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()


class LocalOllamaLLM:
    """Adaptador LLMProvider: delega a las funciones de modulo de arriba."""

    def generate(self, prompt: str, system: str = "") -> str:
        return _call_ollama(prompt, system)

    async def generate_async(self, prompt: str, system: str = "") -> str:
        return await _call_ollama_async(prompt, system)

    def list_models(self) -> list[str]:
        return list_models()

    async def list_models_async(self) -> list[str]:
        return await list_models_async()

    def warmup(self) -> bool:
        return warmup_model()

    def start_warmup_retry_thread(self) -> None:
        start_warmup_retry_thread()

    def check_health(self) -> dict:
        return check_health()
