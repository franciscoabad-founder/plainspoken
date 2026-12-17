"""
Plainspoken - Interfaz comun de los proveedores de LLM (cleanup, minutas, titulos).

Deliberadamente chica: arma-de-prompt (cleanup_text, generate_summary,
generate_title, _build_summary_prompt) es logica de texto puro, igual sin
importar quien genera la respuesta - por eso vive en app/llm_service.py (la
fachada), no aca. Lo unico que varia entre proveedores es "mandar este prompt,
traer texto de vuelta", que es justo lo que modela este Protocol.
"""

from typing import Protocol


class LLMProvider(Protocol):
    def generate(self, prompt: str, system: str = "") -> str: ...
    async def generate_async(self, prompt: str, system: str = "") -> str: ...
    def list_models(self) -> list[str]: ...
    async def list_models_async(self) -> list[str]: ...
    def warmup(self) -> bool:
        """Precarga (solo tiene sentido para un modelo local en VRAM). Para
        un proveedor en la nube es un no-op que devuelve True."""
        ...

    def start_warmup_retry_thread(self) -> None:
        """Arranca el keep-alive periodico (solo local). No-op en la nube."""
        ...

    def check_health(self) -> dict:
        """Para el panel 'Estado del sistema': {reachable, model_available,
        model, error}. Local hace un round-trip real (barato, localhost); en
        la nube NO pega a la API en cada poll de este endpoint - solo
        reporta si hay API key configurada, para no gastar cuota en un
        health-check."""
        ...
