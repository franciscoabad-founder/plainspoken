"""
Plainspoken - Detector de voz Silero para el dictado (copiado de Handy).

Corre `faster_whisper.vad` (Silero, ONNX en CPU) sobre el WAV ya grabado:
- compuerta: si no hay voz, no se transcribe ni se pega nada (corta los
  "Gracias." inventados de soltar la tecla sin hablar);
- recorte: con voz, `trim_wav_bytes()` quita el silencio largo antes de mandar
  el audio a Groq (NO antes del Whisper local, que ya usa `vad_filter`).

Cada tramo de voz lleva 450 ms de margen antes y despues para no comerse el
borde de una palabra. Si Silero no esta (sin onnxruntime) o falla, las
funciones devuelven None y el llamador vuelve al filtro por volumen de
`app/stt/hallucination.py`. Nunca lanza.

La transcripcion en vivo de reuniones (chunks de 20 s) NO usa este modulo.
"""

import io
import threading
import time
import wave
from dataclasses import dataclass, field

import numpy as np

SAMPLE_RATE = 16000
PAD_SECONDS = 0.45
# Menos voz que esto (sin contar el margen) no es un dictado. Un "si" corto
# son ~0.25 s; Silero suele marcarlo algo mas corto.
MIN_SPEECH_SECONDS = 0.2
# Solo se recorta si se ahorra al menos esto: recortar 300 ms no vale el
# riesgo ni el costo de reescribir el WAV.
MIN_TRIM_SAVING_SECONDS = 1.0
# Igual que voiced_seconds_wav: las reuniones no pasan por aca.
MAX_SECONDS = 900.0
DEFAULT_THRESHOLD = 0.3

_model_lock = threading.Lock()
_model = None
_model_failed = False


@dataclass
class VadResult:
    has_speech: bool
    speech_seconds: float          # voz sin el margen
    duration: float                # duracion total del audio
    segments: list = field(default_factory=list)  # [(ini, fin)] en muestras, ya con margen
    elapsed: float = 0.0


def _get_model():
    """Carga perezosa con candado: dos dictados seguidos no deben construir
    dos sesiones ONNX a la vez. Un fallo se recuerda para no reintentar en
    cada dictado (el llamador cae al filtro por volumen)."""
    global _model, _model_failed
    if _model is not None:
        return _model
    if _model_failed:
        return None
    with _model_lock:
        if _model is None and not _model_failed:
            try:
                from faster_whisper.vad import get_vad_model
                _model = get_vad_model()
            except Exception as e:
                _model_failed = True
                print(f"[VAD] Silero no disponible ({type(e).__name__}: {e}); "
                      "se usa el filtro por volumen")
    return _model


def warmup() -> None:
    """Carga Silero al arrancar (en un thread) para que el primer dictado no
    pague la carga del modelo."""
    if is_enabled():
        _get_model()


def is_enabled() -> bool:
    try:
        import config
        return bool(config.get("vad_enabled"))
    except Exception:
        return False


def _threshold() -> float:
    try:
        import config
        v = float(config.get("vad_threshold") or DEFAULT_THRESHOLD)
        return min(0.95, max(0.05, v))
    except Exception:
        return DEFAULT_THRESHOLD


def to_float32(samples: np.ndarray) -> np.ndarray:
    """int16 -> float32 en [-1, 1] (lo que espera Silero)."""
    a = np.asarray(samples)
    if a.dtype == np.int16:
        return a.astype(np.float32) / 32768.0
    return a.astype(np.float32)


def _read_wav_bytes(audio_bytes: bytes):
    """(muestras int16 mono, sample_rate) o None si no es un WAV PCM16 usable."""
    try:
        with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
            if wf.getsampwidth() != 2:
                return None
            sr, ch, n = wf.getframerate(), wf.getnchannels(), wf.getnframes()
            data = np.frombuffer(wf.readframes(n), dtype=np.int16)
        if ch > 1:
            data = data.reshape(-1, ch)[:, 0]
        return data, sr
    except Exception:
        return None


def _merge_padded(raw: list, n: int, pad: int) -> list:
    out: list = []
    for s, e in raw:
        s, e = max(0, s - pad), min(n, e + pad)
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def analyze_samples(samples: np.ndarray, sample_rate: int = SAMPLE_RATE,
                    threshold: float | None = None) -> VadResult | None:
    """Corre Silero sobre un array mono int16. None si Silero no esta o falla."""
    t0 = time.monotonic()
    try:
        if samples is None or sample_rate != SAMPLE_RATE:
            return None  # Silero de faster-whisper solo trabaja a 16 kHz
        n = int(len(samples))
        duration = n / float(sample_rate)
        if duration > MAX_SECONDS:
            return None
        if n == 0:
            return VadResult(False, 0.0, 0.0, [], time.monotonic() - t0)
        if _get_model() is None:
            return None
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        opts = VadOptions(
            threshold=threshold if threshold is not None else _threshold(),
            min_speech_duration_ms=100,
            min_silence_duration_ms=500,
            speech_pad_ms=0,   # el margen se aplica aca abajo, tras medir la voz
        )
        stamps = get_speech_timestamps(to_float32(samples), opts, sampling_rate=sample_rate)
        raw = [(int(s["start"]), int(s["end"])) for s in stamps]
        speech = sum(e - s for s, e in raw) / float(sample_rate)
        segs = _merge_padded(raw, n, int(PAD_SECONDS * sample_rate))
        return VadResult(speech >= MIN_SPEECH_SECONDS, speech, duration, segs,
                         time.monotonic() - t0)
    except Exception as e:
        print(f"[VAD] Fallo Silero ({type(e).__name__}: {e}); se usa el filtro por volumen")
        return None


def analyze_wav_bytes(audio_bytes: bytes, threshold: float | None = None) -> VadResult | None:
    parsed = _read_wav_bytes(audio_bytes)
    if parsed is None:
        return None
    data, sr = parsed
    return analyze_samples(data, sr, threshold)


def trim_wav_bytes(audio_bytes: bytes, result: VadResult) -> bytes | None:
    """WAV con solo los tramos de voz (con su margen), o None si no conviene
    recortar (sin voz, nada que ahorrar o WAV ilegible)."""
    try:
        if result is None or not result.has_speech or not result.segments:
            return None
        parsed = _read_wav_bytes(audio_bytes)
        if parsed is None:
            return None
        data, sr = parsed
        kept = sum(e - s for s, e in result.segments)
        if (len(data) - kept) / float(sr) < MIN_TRIM_SAVING_SECONDS:
            return None
        out = np.concatenate([data[s:e] for s, e in result.segments])
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(out.astype(np.int16).tobytes())
        return buf.getvalue()
    except Exception as e:
        print(f"[VAD] No se pudo recortar el WAV ({type(e).__name__}); se manda completo")
        return None
