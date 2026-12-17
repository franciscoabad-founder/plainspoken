"""
Plainspoken - Proveedor STT local (faster-whisper). Auto-detecta GPU vs CPU.

Este era antes app/whisper_service.py entero. Ahora vive aca como la
implementacion "local" del registry de proveedores (ver app/stt/__init__.py);
app/whisper_service.py quedo como fachada delgada que resuelve el proveedor
activo (config.get("stt_provider")) y delega. Las funciones de este archivo
NO cambiaron: siguen siendo las mismas, a nivel de modulo, con el mismo
estado global (_model, _model_ready, etc) - mover el archivo no debia
arriesgar la maquina de estados que ya esta probada.
"""

import os
import sys
import time
import threading
from pathlib import Path

import numpy as np

# Register NVIDIA DLL directories before importing faster_whisper (Windows only).
# pip-installed nvidia-cublas-cu12 / nvidia-cudnn-cu12 place DLLs inside
# site-packages/nvidia/*/bin/ which Python doesn't search by default.
# Both add_dll_directory AND PATH are needed for lazy LoadLibrary at inference.
if sys.platform == "win32":
    import site
    _dll_dirs = []
    for _sp in site.getsitepackages():
        _sp_root = Path(_sp) / "nvidia"
        if _sp_root.is_dir():
            for _sub in _sp_root.iterdir():
                _bin = _sub / "bin"
                if _bin.is_dir():
                    try:
                        os.add_dll_directory(str(_bin))
                    except Exception:
                        pass
                    _dll_dirs.append(str(_bin))
    if _dll_dirs:
        os.environ["PATH"] = os.pathsep.join(_dll_dirs) + os.pathsep + os.environ.get("PATH", "")

from faster_whisper import WhisperModel

import config

_model: WhisperModel | None = None
_lock = threading.Lock()
_model_ready = False  # True once the model is loaded AND warmed up
_model_loading = False  # True while a background load is in flight
_load_error: str | None = None  # Last load failure, surfaced in the UI
_ready_event = threading.Event()  # Signalled whenever the model becomes ready
_last_used_ts: float = 0.0  # time.time() of the last transcription
_state_lock = threading.Lock()  # Guards the flags above (NOT the model load)


def _resolve_device() -> tuple[str, str]:
    """Resolve device and compute_type based on settings and hardware."""
    device = config.get("whisper_device")
    compute = config.get("whisper_compute_type")

    if device == "auto":
        try:
            import ctranslate2
            cuda_types = ctranslate2.get_supported_compute_types("cuda")
            if cuda_types:
                device = "cuda"
                print(f"[Whisper] CUDA detected, compute types: {cuda_types}")
            else:
                device = "cpu"
                print("[Whisper] No CUDA compute types, falling back to CPU")
        except Exception as e:
            device = "cpu"
            print(f"[Whisper] CUDA detection failed ({e}), falling back to CPU")

    if compute == "auto":
        compute = "float16" if device == "cuda" else "int8"

    return device, compute


def is_model_ready() -> bool:
    """True once the model has been loaded AND warmed up (JIT/cuDNN kernels
    compiled). Used by the UI layer to show a 'loading model' message instead
    of silently blocking on the first real transcription."""
    return _model_ready


def get_state() -> dict:
    """Snapshot of the model state for the UI (Settings -> Estado del sistema)."""
    return {
        "ready": _model_ready,
        "loading": _model_loading,
        "error": _load_error,
        "model": config.get("whisper_model"),
        "device": config.get("whisper_device"),
        "idle_seconds": round(time.time() - _last_used_ts, 1) if _last_used_ts else None,
    }


def ensure_model_async() -> bool:
    """Kick off a background load if the model is not ready and no load is in
    flight. Returns True if THIS call started a load, False if it was already
    ready or loading.

    This is what makes the hotkey self-healing: any code path that finds the
    model missing (settings change unloaded it, idle unload, a failed first
    load) asks for a reload instead of just refusing to record forever.
    """
    global _model_loading, _load_error

    with _state_lock:
        if _model_ready or _model_loading:
            return False
        _model_loading = True
        _load_error = None

    def _run():
        global _model_loading, _load_error
        try:
            get_model()
        except Exception as e:
            with _state_lock:
                _load_error = str(e)
            print(f"[Whisper] Background load failed: {e}")
        finally:
            with _state_lock:
                _model_loading = False
            if _model_ready:
                _ready_event.set()

    threading.Thread(target=_run, daemon=True).start()
    return True


def wait_until_ready(timeout: float | None = None) -> bool:
    """Block until the model is ready (or timeout). Returns readiness.

    Used by the 'grabar igual' path: the mic never needs Whisper to capture,
    only the transcription at the end does.
    """
    if _model_ready:
        return True
    _ready_event.wait(timeout=timeout)
    return _model_ready


def unload_model() -> bool:
    """Drop the model to give the GPU/RAM back during idle stretches.

    Returns True if a loaded model was actually released. The next use goes
    through ensure_model_async()/get_model() and loads it again.
    """
    global _model, _model_ready
    with _lock:
        had_model = _model is not None
        _model = None
        _model_ready = False
    _ready_event.clear()
    if had_model:
        try:
            import gc
            gc.collect()
        except Exception:
            pass
        print("[Whisper] Modelo descargado (idle), GPU/RAM liberadas")
    return had_model


def _warmup_model(model: "WhisperModel") -> None:
    """Run one throwaway transcription on ~1s of in-memory silence so the
    first *real* recording doesn't pay for cuDNN/JIT warmup (which can take
    several seconds on the very first inference after loading weights)."""
    import wave
    import tempfile

    tmp_path = None
    try:
        sample_rate = 16000
        n_samples = sample_rate  # 1 second
        silence = np.zeros(n_samples, dtype=np.int16)

        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        tmp_path = tmp.name
        tmp.close()
        with wave.open(tmp_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(silence.tobytes())

        start = time.time()
        segments, _info = model.transcribe(
            tmp_path, beam_size=1, vad_filter=False, condition_on_previous_text=False,
        )
        list(segments)  # force generator to run the actual inference
        print(f"[Whisper] Warmup done in {time.time() - start:.2f}s")
    except Exception as e:
        print(f"[Whisper] Warmup failed (non-fatal): {e}")
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def get_model() -> WhisperModel:
    global _model, _model_ready
    if _model is not None:
        return _model

    with _lock:
        if _model is not None:
            return _model

        model_size = config.get("whisper_model")
        device, compute = _resolve_device()
        print(f"[Whisper] Loading model={model_size} device={device} compute={compute}")

        # num_workers=2: la transcripcion en vivo de una reunion corre en
        # paralelo con el dictado (Ctrl+Alt) sobre el MISMO modelo. Con el
        # default (1) esas dos llamadas concurrentes no son seguras; con 2
        # ctranslate2 mantiene un replica set y las atiende en paralelo.
        extra_kwargs = {"num_workers": 2}
        if device == "cpu":
            cpu_threads = os.cpu_count() or 4
            extra_kwargs["cpu_threads"] = cpu_threads
            print(f"[Whisper] CPU threads: {cpu_threads}")

        _model = WhisperModel(
            model_size,
            device=device,
            compute_type=compute,
            **extra_kwargs,
        )
        print("[Whisper] Model loaded")

        _warmup_model(_model)
        _model_ready = True
        _ready_event.set()
        return _model


# Below this many seconds of audio, Whisper has nothing real to work with and
# reliably hallucinates a stock phrase from its training data (closing remarks,
# "gracias", "venti", etc). Accidental hotkey taps produce exactly this.
MIN_AUDIO_SECONDS = 0.3

# Whisper's own no_speech/avg_logprob confidence signals catch hallucinated
# segments that VAD lets through (quiet room tone, breathing) with the model
# still forced to emit tokens. Segments this low-confidence are dropped instead
# of joined into the final text.
NO_SPEECH_PROB_THRESHOLD = 0.6
AVG_LOGPROB_THRESHOLD = -1.0

# Common Whisper hallucinations seen on near-silent audio across many models/
# languages (video/podcast closing remarks baked into training data).
_KNOWN_HALLUCINATIONS = {
    "gracias.", "gracias", "thank you.", "thank you", "thanks for watching.",
    "gracias por ver el video.", "suscribete.", "subtitulos por la comunidad de amara.org",
    "venti.", "venti", "www.mooji.org",
}


def _get_hotwords() -> str:
    """Fetch vocabulary terms to use as faster-whisper hotwords. Lazily
    imports vocabulary to avoid a circular import at module load time.
    Never raises - returns "" on any failure."""
    try:
        from app import vocabulary
        return vocabulary.get_hotwords()
    except Exception as e:
        print(f"[Whisper] Failed to fetch hotwords (non-fatal): {e}")
        return ""


def _strip_known_hallucinations(text: str, duration: float) -> str:
    """Defense-in-depth: if a very short clip transcribed to nothing but a
    known hallucinated stock phrase, discard it. Only fires on short audio so
    it can never eat real speech that happens to end with 'gracias'."""
    if duration > 2.0:
        return text
    if text.strip().lower() in _KNOWN_HALLUCINATIONS:
        print(f"[Whisper] Dropped known hallucination on {duration:.2f}s audio: {text!r}")
        return ""
    return text


def _collapse_repetitions(text: str, quiet: bool = False) -> str:
    """Safety net against condition_on_previous_text-style repetition loops
    ('gracias. gracias. gracias.'): collapse 3+ consecutive repeats of the same
    short phrase down to one. Never touches text without an actual loop."""
    import re
    pattern = re.compile(r'(?i)\b([\w\sáéíóúñü]{1,30}[.!?])(\s+\1){2,}')

    def _collapse(m: "re.Match") -> str:
        return m.group(1)

    collapsed = pattern.sub(_collapse, text)
    if collapsed != text and not quiet:
        print(f"[Whisper] Collapsed repeated phrase: {text!r} -> {collapsed!r}")
    return collapsed


def transcribe_audio(audio_path: str | Path, language: str | None = None,
                     private: bool = False) -> tuple[str, float]:
    """
    Transcribe an audio file. Returns (text, duration_seconds).
    `private=True` (modo privado): no se loguea ningun fragmento del texto.
    """
    import wave
    global _last_used_ts
    lang = language or config.get("language")
    model = get_model()
    _last_used_ts = time.time()

    # Cheap early exit: accidental taps produce a handful of samples that
    # Whisper will happily hallucinate a full sentence out of.
    try:
        with wave.open(str(audio_path), "rb") as wf:
            wav_duration = wf.getnframes() / float(wf.getframerate())
        if wav_duration < MIN_AUDIO_SECONDS:
            print(f"[Whisper] Skipped transcription: {wav_duration:.2f}s below {MIN_AUDIO_SECONDS}s minimum")
            return "", wav_duration
    except Exception:
        pass  # If we can't read the header, let faster-whisper handle it normally.

    hw = _get_hotwords()
    if hw:
        print(f"[Whisper] Hotwords: {hw}")

    from app.stt import lang as stt_lang
    auto = stt_lang.is_auto(lang)
    if auto:
        lang = None
    start = time.time()
    segments, info = model.transcribe(
        str(audio_path),
        language=lang,
        beam_size=5,
        vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=500),
        # Prevents a single hallucinated segment from poisoning every segment
        # after it (the model otherwise conditions each decode on its own
        # previous, possibly-garbage, output, producing repetition loops).
        condition_on_previous_text=False,
        hotwords=hw if hw else None,
    )
    if auto and stt_lang.needs_retry(getattr(info, "language", None)):
        print(f"[Whisper] Idioma detectado {info.language!r} fuera de "
              f"{sorted(stt_lang.allowed())}: reintento con {stt_lang.fallback()!r}")
        segments, info = model.transcribe(
            str(audio_path),
            language=stt_lang.fallback(),
            beam_size=5,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=500),
            condition_on_previous_text=False,
            hotwords=hw if hw else None,
        )

    text_parts = []
    for segment in segments:
        if segment.no_speech_prob > NO_SPEECH_PROB_THRESHOLD and segment.avg_logprob < AVG_LOGPROB_THRESHOLD:
            if not private:
                print(f"[Whisper] Dropped low-confidence segment "
                      f"(no_speech={segment.no_speech_prob:.2f}, avg_logprob={segment.avg_logprob:.2f}): "
                      f"{segment.text.strip()!r}")
            continue
        text_parts.append(segment.text.strip())

    full_text = " ".join(text_parts)
    elapsed = time.time() - start
    duration = info.duration

    full_text = _strip_known_hallucinations(full_text, duration)
    full_text = _collapse_repetitions(full_text, quiet=private)

    print(f"[Whisper] Transcribed {duration:.1f}s audio in {elapsed:.1f}s")
    return full_text, duration


def transcribe_array(samples: "np.ndarray", sample_rate: int = 16000,
                     language: str | None = None, beam_size: int = 1) -> str:
    """Transcribe un buffer int16 mono ya en memoria. Pensado para los chunks
    cortos de la transcripcion en vivo de reuniones: beam_size=1 por defecto
    (rapido, ~1s por chunk de 25s en GPU) porque el texto definitivo sale
    despues de la re-transcripcion completa al terminar la reunion.

    Devuelve "" si el chunk es demasiado corto o no trae voz. Nunca lanza por
    audio raro: solo los errores de carga del modelo suben al llamador."""
    import tempfile
    import wave
    global _last_used_ts

    if samples is None or len(samples) < int(sample_rate * MIN_AUDIO_SECONDS):
        return ""

    lang = language or config.get("language")
    model = get_model()
    _last_used_ts = time.time()

    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.close()
    try:
        with wave.open(tmp.name, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(samples.astype(np.int16).tobytes())

        hw = _get_hotwords()
        segments, info = model.transcribe(
            tmp.name,
            language=lang,
            beam_size=beam_size,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=500),
            condition_on_previous_text=False,
            hotwords=hw if hw else None,
        )
        parts = []
        for s in segments:
            if s.no_speech_prob > NO_SPEECH_PROB_THRESHOLD and s.avg_logprob < AVG_LOGPROB_THRESHOLD:
                continue
            if s.text.strip():
                parts.append(s.text.strip())
        text = " ".join(parts)
        text = _strip_known_hallucinations(text, info.duration)
        return _collapse_repetitions(text)
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


def transcribe_stereo_with_speakers(
    audio_path: str | Path,
    mic_label: str = "Yo",
    system_label: str = "Participante",
    language: str | None = None,
) -> tuple[str, float]:
    """Transcribe stereo WAV where ch0=mic and ch1=loopback(system audio).
    Anti-eco, diarizacion y armado en app/meeting_pipeline.py (mismo pipeline
    que el proveedor Groq). Returns (labeled_transcript, duration)."""
    from app import meeting_pipeline

    lang = language or config.get("language")
    st = meeting_pipeline.read_stereo(str(audio_path))
    if st is None:
        return transcribe_audio(audio_path, language)
    mic, system, sr = st
    model = get_model()
    hw = _get_hotwords()
    if hw:
        print(f"[Whisper] Hotwords: {hw}")

    def _mono(path: str):
        segs, info = model.transcribe(
            path, language=lang, beam_size=5, vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=500),
            word_timestamps=False,
            condition_on_previous_text=False,
            hotwords=hw if hw else None,
        )
        out = [{"start": s.start, "end": s.end, "text": s.text,
                "no_speech_prob": s.no_speech_prob, "avg_logprob": s.avg_logprob} for s in segs]
        return out, info.duration

    start = time.time()
    text, duration, _info = meeting_pipeline.transcribe_stereo_samples(
        mic, system, sr, _mono, mic_label, system_label)
    print(f"[Whisper] Stereo transcribed {duration:.1f}s in {time.time() - start:.1f}s")
    return text, duration


def reload_model():
    """Force reload of the model (e.g., after settings change).

    Only drops the current model: the reload itself happens on next use via
    ensure_model_async()/get_model(). Callers that want it hot right away
    (the Settings endpoint) call ensure_model_async() right after.
    """
    global _model, _model_ready
    with _lock:
        _model = None
        _model_ready = False
    _ready_event.clear()


class LocalWhisperSTT:
    """Adaptador delgado: implementa STTProvider llamando a las funciones de
    modulo de arriba. Existe solo para que el registry (app/stt/__init__.py)
    tenga una clase instanciable; toda la logica real sigue siendo las
    funciones de modulo, sin duplicarla aca."""

    def transcribe_file(self, audio_path, language: str | None = None) -> tuple[str, float]:
        return transcribe_audio(audio_path, language)

    def transcribe_array(self, samples, sample_rate: int = 16000,
                         language: str | None = None, beam_size: int = 1) -> str:
        return transcribe_array(samples, sample_rate, language, beam_size)

    def transcribe_stereo(self, audio_path, mic_label: str = "Yo",
                          system_label: str = "Participante",
                          language: str | None = None) -> tuple[str, float]:
        return transcribe_stereo_with_speakers(audio_path, mic_label, system_label, language)

    def is_ready(self) -> bool:
        return is_model_ready()

    def ensure_ready_async(self) -> bool:
        return ensure_model_async()

    def wait_until_ready(self, timeout: float | None = None) -> bool:
        return wait_until_ready(timeout)

    def get_state(self) -> dict:
        return get_state()
