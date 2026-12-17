"""
Plainspoken - Interfaz comun de los proveedores de transcripcion (speech-to-text).

Cualquier proveedor (local o en la nube) implementa este Protocol. Los
call sites de la app NUNCA hablan con esto directamente: hablan con
app/whisper_service.py, que resuelve el proveedor activo (config.get(
"stt_provider")) y delega. Ver app/stt/__init__.py para el registry/factory.
"""

from pathlib import Path
from typing import Protocol

import numpy as np


class STTProvider(Protocol):
    """Un proveedor de transcripcion. No todos los metodos tienen el mismo
    peso: transcribe_file/transcribe_array/transcribe_stereo son lo que
    todo proveedor tiene que poder hacer de verdad. is_ready/ensure_ready_async/
    wait_until_ready/get_state modelan el ciclo de vida de un modelo LOCAL
    (cargar pesos en GPU, etc) - un proveedor en la nube no tiene nada que
    cargar, asi que sus implementaciones son triviales (siempre listo)."""

    def transcribe_file(self, audio_path: str | Path, language: str | None = None) -> tuple[str, float]:
        """Transcribe un archivo de audio completo. Devuelve (texto, duracion_segundos)."""
        ...

    def transcribe_array(self, samples: np.ndarray, sample_rate: int = 16000,
                         language: str | None = None, beam_size: int = 1) -> str:
        """Transcribe un buffer int16 mono ya en memoria (chunks cortos de
        transcripcion en vivo). Devuelve "" si el chunk es muy corto o sin voz."""
        ...

    def transcribe_stereo(self, audio_path: str | Path, mic_label: str = "Yo",
                          system_label: str = "Participante",
                          language: str | None = None) -> tuple[str, float]:
        """Transcribe un WAV estereo (canal 0 = mic, canal 1 = sistema) y
        devuelve el texto etiquetado por hablante, mas la duracion."""
        ...

    def is_ready(self) -> bool:
        """True si el proveedor puede transcribir ya mismo sin esperar."""
        ...

    def ensure_ready_async(self) -> bool:
        """Dispara la preparacion en background si hace falta (p.ej. cargar el
        modelo local). Devuelve True si ESTA llamada arranco la preparacion."""
        ...

    def wait_until_ready(self, timeout: float | None = None) -> bool:
        """Bloquea hasta que el proveedor este listo o venza el timeout."""
        ...

    def get_state(self) -> dict:
        """Snapshot para el panel 'Estado del sistema': ready/loading/error/
        model/device/idle_seconds."""
        ...
