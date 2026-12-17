"""
Plainspoken - Registry de proveedores STT (speech-to-text).

get_stt_provider(name) es el unico punto de entrada: app/whisper_service.py
(la fachada que llama el resto de la app) lo usa para resolver el proveedor
activo segun config.get("stt_provider"). "local" es siempre el default -
nadie que actualice Plainspoken ve un cambio de comportamiento si no toca Settings.
"""

from app.stt.base import STTProvider
from app.stt.local_whisper import LocalWhisperSTT
from app.stt.cloud_groq import GroqSTT

STT_REGISTRY: dict[str, type] = {
    "local": LocalWhisperSTT,
    "groq": GroqSTT,
}

_instances: dict[str, STTProvider] = {}


def get_stt_provider(name: str | None) -> STTProvider:
    """Devuelve (y cachea) la instancia del proveedor pedido. Nombre invalido
    o vacio cae a "local" - nunca deja a la app sin proveedor por un typo en
    settings.json viejo."""
    key = name if name in STT_REGISTRY else "local"
    if key not in _instances:
        _instances[key] = STT_REGISTRY[key]()
    return _instances[key]


def available_providers() -> list[str]:
    return list(STT_REGISTRY.keys())
