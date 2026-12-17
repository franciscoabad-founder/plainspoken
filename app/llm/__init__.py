"""
Plainspoken - Registry de proveedores LLM.

get_llm_provider(name) es el unico punto de entrada: app/llm_service.py (la
fachada que llama el resto de la app) lo usa para resolver el proveedor
activo segun config.get("llm_provider"). "local" (Ollama) es siempre el
default.
"""

from app.llm.base import LLMProvider
from app.llm.local_ollama import LocalOllamaLLM
from app.llm.cloud import CloudLLM
from app.llm.chatgpt import ChatGPTLLM

LLM_REGISTRY: dict[str, object] = {
    "local": LocalOllamaLLM,
    "anthropic": lambda: CloudLLM("anthropic"),
    "openai": lambda: CloudLLM("openai"),
    "groq": lambda: CloudLLM("groq"),
    "openrouter": lambda: CloudLLM("openrouter"),
    # Plan ChatGPT del usuario via Sign in with ChatGPT (sin API key).
    "chatgpt": ChatGPTLLM,
}

_instances: dict[str, LLMProvider] = {}


def get_llm_provider(name: str | None) -> LLMProvider:
    """Devuelve (y cachea) la instancia del proveedor pedido. Nombre invalido
    o vacio cae a "local"."""
    key = name if name in LLM_REGISTRY else "local"
    if key not in _instances:
        _instances[key] = LLM_REGISTRY[key]()
    return _instances[key]


def available_providers() -> list[str]:
    return list(LLM_REGISTRY.keys())
