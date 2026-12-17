"""
Plainspoken - Fachada de transcripcion (STT). Delega al proveedor activo.

Antes este archivo ERA la implementacion entera de faster-whisper local; esa
logica se movio tal cual a app/stt/local_whisper.py (mismo estado global,
mismas funciones, cero riesgo de comportamiento distinto) cuando se agrego
soporte para proveedores en la nube. Este archivo quedo como fachada delgada
para que los ~14 call sites de dictation.py/watcher.py/live_transcript.py/
web/api.py no tengan que cambiar ni una linea: siguen llamando a
whisper_service.transcribe_audio(...) etc, y por dentro se resuelve
config.get("stt_provider") ("local" por default, o "groq") y se delega.

get_model()/reload_model()/unload_model() son conceptos especificos del
proveedor local (acceso al modelo crudo, liberar VRAM): para un proveedor en
la nube no tienen equivalente real, asi que se documentan como no-ops o se
resuelven contra local_whisper directamente (ver abajo).
"""

import contextlib
import contextvars
from pathlib import Path

import numpy as np

import config
from app.stt import get_stt_provider
from app.stt import local_whisper as _local


def _provider():
    return get_stt_provider(config.get("stt_provider"))


def is_model_ready() -> bool:
    """True si el proveedor activo puede transcribir ya mismo."""
    return _provider().is_ready()


def get_state() -> dict:
    """Snapshot del proveedor activo para el panel 'Estado del sistema'."""
    return _provider().get_state()


def ensure_model_async() -> bool:
    """Dispara la preparacion del proveedor activo en background si hace
    falta. Para "local" es lo que hace el hotkey self-healing (carga el
    modelo si algo lo dejo descargado); para un proveedor en la nube no hay
    nada que cargar y devuelve False siempre."""
    return _provider().ensure_ready_async()


def wait_until_ready(timeout: float | None = None) -> bool:
    """Bloquea hasta que el proveedor activo este listo o venza el timeout."""
    return _provider().wait_until_ready(timeout)


def unload_model() -> bool:
    """Libera GPU/RAM del modelo LOCAL cargado (idle unload). No aplica a
    proveedores en la nube: no hay nada cargado que liberar, devuelve False."""
    if config.get("stt_provider") in (None, "local"):
        return _local.unload_model()
    return False


def reload_model():
    """Fuerza recarga del modelo LOCAL (p.ej. tras cambiar whisper_model en
    Settings). No aplica a proveedores en la nube."""
    if config.get("stt_provider") in (None, "local"):
        _local.reload_model()


def get_model():
    """Acceso directo al WhisperModel crudo de faster-whisper. Escotilla de
    escape SOLO para el preview streaming de dictation.py (_preview_loop),
    que necesita llamar model.transcribe() a mano con parametros propios.
    Solo tiene sentido con el proveedor local - dictation.py ya se guarda de
    no arrancar el preview si stt_provider no es "local" (ver ese archivo)."""
    return _local.get_model()


# Modo dictado: dentro de `with dictation_context() as info:` las llamadas a
# transcribe_audio() usan el camino rapido del dictado (Groq con timeouts
# cortos y respaldo al Whisper local). Contextvar y no un parametro para no
# cambiar la firma que ya usan tests y otros callers. `info["path"]` queda en
# "groq", "local", "local-fallback" y `info["error"]` con el fallo de Groq.
_dictation_ctx: contextvars.ContextVar = contextvars.ContextVar("flow_stt_dictation", default=None)


@contextlib.contextmanager
def dictation_context():
    info = {"path": None, "error": None}
    token = _dictation_ctx.set(info)
    try:
        yield info
    finally:
        _dictation_ctx.reset(token)


def _transcribe_dictation_groq(audio_path, language, info: dict) -> tuple[str, float]:
    from app.stt import cloud_groq
    try:
        out = cloud_groq.transcribe_file(audio_path, language, dictation=True)
        info["path"] = "groq"
        return out
    except Exception as e:
        info["error"] = f"{type(e).__name__}: {e}"
        if not _local.is_model_ready():
            # Sin modelo local listo no hay respaldo: se pide la carga y se
            # sube el error (el dictado conserva el audio, ver dictation.py).
            print(f"[STT] Groq fallo en dictado ({info['error']}); modelo local no listo, sin respaldo")
            _local.ensure_model_async()
            raise
        print(f"[STT] Groq fallo en dictado ({info['error']}); respaldo: Whisper local")
        out = _local.transcribe_audio(audio_path, language)
        info["path"] = "local-fallback"
        return out


def transcribe_audio(audio_path: str | Path, language: str | None = None) -> tuple[str, float]:
    """Transcribe un archivo de audio completo. Devuelve (texto, duracion_segundos)."""
    info = _dictation_ctx.get()
    if info is not None and config.get("stt_provider") == "groq":
        return _transcribe_dictation_groq(audio_path, language, info)
    if info is not None:
        info["path"] = config.get("stt_provider") or "local"
    return _provider().transcribe_file(audio_path, language)


def is_local_ready() -> bool:
    """True si el modelo faster-whisper LOCAL esta cargado (el modo privado
    solo transcribe con este, nunca con la nube)."""
    return _local.is_model_ready()


def ensure_local_model_async() -> bool:
    return _local.ensure_model_async()


def transcribe_audio_local(audio_path: str | Path, language: str | None = None,
                           private: bool = False) -> tuple[str, float]:
    """Transcribe SIEMPRE con el modelo local, sea cual sea stt_provider.
    `private=True` ademas evita loguear fragmentos del texto."""
    return _local.transcribe_audio(audio_path, language, private=private)


def transcribe_array(samples: "np.ndarray", sample_rate: int = 16000,
                     language: str | None = None, beam_size: int = 1) -> str:
    """Transcribe un buffer int16 mono en memoria (chunks de transcripcion en vivo)."""
    return _provider().transcribe_array(samples, sample_rate, language, beam_size)


def transcribe_stereo_with_speakers(
    audio_path: str | Path,
    mic_label: str = "Yo",
    system_label: str = "Participante",
    language: str | None = None,
) -> tuple[str, float]:
    """Transcribe un WAV estereo (canal 0 = mic, canal 1 = sistema/loopback)
    y devuelve el texto etiquetado por hablante, mas la duracion."""
    return _provider().transcribe_stereo(audio_path, mic_label, system_label, language)
