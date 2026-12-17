"""
Plainspoken - Filtros contra alucinaciones de Whisper en silencio.

Whisper, ante audio casi mudo, "completa" con frases de cierre de video que
vio en el entrenamiento: "Gracias.", "¡Suscríbete al canal!", "Música". En el
inbox de dictados habia 32 "Gracias." y 5 "¡Suscríbete al canal!" que el
usuario nunca dijo (dictados de 0.6-1.5 s soltando el hotkey sin hablar).
El proveedor local ya filtraba algo; el de Groq no filtraba nada.

Tres capas, de mas barata a mas fina:
1. voiced_seconds(): VAD por energia ANTES de mandar el audio. Si no hay voz
   real, ni se llama a la API (ahorra tiempo y cupo).
2. keep_segment(): descarta segmentos que el propio Whisper marca como "no
   habla" (no_speech_prob alto + avg_logprob bajo), igual que el local.
3. strip_known(): si lo que queda es SOLO una frase tipica de alucinacion y el
   audio fue corto o con poca voz, se tira. Nunca toca un dictado real que
   termina en "gracias".
"""

import re
import unicodedata
import wave

import numpy as np

NO_SPEECH_PROB_THRESHOLD = 0.6
AVG_LOGPROB_THRESHOLD = -1.0

# Ventana de 20 ms. Una ventana "tiene voz" si su RMS supera el piso de ruido
# por un factor, con un minimo absoluto (mic de laptop en silencio: ~30-120).
_WIN_SECONDS = 0.02
_MIN_VOICE_RMS = 350.0
_NOISE_FACTOR = 3.0
# Techo del umbral: con voz sostenida (o un tono) el percentil 20 ya es voz y
# el umbral relativo quedaria por encima de todo.
_MAX_VOICE_RMS = 1200.0
# Menos voz que esto no es un dictado (un "si" corto ya son ~0.25 s).
MIN_VOICED_SECONDS = 0.25

_KNOWN = {
    "gracias", "muchas gracias", "gracias por ver", "gracias por ver el video",
    "gracias por vernos", "suscribete", "suscribete al canal",
    "suscribete al canal y dale like", "subtitulos por la comunidad de amaraorg",
    "subtitulos realizados por la comunidad de amaraorg", "musica", "aplausos",
    "risas", "thank you", "thanks for watching", "thank you for watching",
    "please subscribe", "venti", "wwwmoojiorg", "eh", "mmm", "hmm",
}


def _normalize(text: str) -> str:
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    t = re.sub(r"[^\w\s]", "", t.lower())
    return re.sub(r"\s+", " ", t).strip()


def is_known_hallucination(text: str) -> bool:
    return _normalize(text) in _KNOWN


def voiced_seconds_samples(samples: np.ndarray, sample_rate: int) -> float:
    """Segundos con voz real en un array mono int16."""
    if samples is None or len(samples) == 0:
        return 0.0
    win = max(1, int(sample_rate * _WIN_SECONDS))
    n = len(samples) // win
    if n == 0:
        return 0.0
    frames = samples[: n * win].astype(np.float32).reshape(n, win)
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    floor = float(np.percentile(rms, 20))
    threshold = min(_MAX_VOICE_RMS, max(_MIN_VOICE_RMS, floor * _NOISE_FACTOR))
    return float(np.count_nonzero(rms > threshold)) * _WIN_SECONDS


def voiced_seconds_wav(path: str, max_seconds: float = 120.0) -> float | None:
    """VAD de un WAV PCM16 corto (dictado). None si no se puede leer o si es
    mas largo que max_seconds (las reuniones no pasan por aca)."""
    try:
        with wave.open(str(path), "rb") as wf:
            if wf.getsampwidth() != 2:
                return None
            sr, ch, n = wf.getframerate(), wf.getnchannels(), wf.getnframes()
            if n / float(sr) > max_seconds:
                return None
            data = np.frombuffer(wf.readframes(n), dtype=np.int16)
        if ch > 1:
            data = data.reshape(-1, ch).max(axis=1)
        return voiced_seconds_samples(data, sr)
    except Exception:
        return None


def keep_segment(seg: dict) -> bool:
    """False para segmentos que Whisper mismo marca como no-habla."""
    nsp = seg.get("no_speech_prob")
    alp = seg.get("avg_logprob")
    if nsp is None or alp is None:
        return True
    return not (nsp > NO_SPEECH_PROB_THRESHOLD and alp < AVG_LOGPROB_THRESHOLD)


def strip_known(text: str, duration: float, voiced: float | None = None,
                speech_confirmed: bool = False) -> str:
    """Tira el texto si es SOLO una alucinacion conocida y el audio fue corto
    o tuvo poca voz. Un dictado largo que dice 'gracias' de verdad pasa.
    `speech_confirmed`: el detector de voz Silero (app/stt/vad.py) confirmo
    voz real; entonces un "Gracias" corto se dijo de verdad y no se tira."""
    if not text or speech_confirmed or not is_known_hallucination(text):
        return text
    short = duration <= 4.0
    little_voice = voiced is not None and voiced < 1.0
    if short or little_voice:
        print(f"[STT] Alucinacion descartada ({duration:.1f}s, voz={voiced}): {text!r}")
        return ""
    return text
