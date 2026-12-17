"""STT en streaming para el dictado push-to-talk (ElevenLabs Scribe realtime).

El audio se manda por websocket MIENTRAS la tecla esta apretada; al soltarla
solo queda el ultimo chunk + commit, y el transcript final llega ~0.2 s despues
sin importar el largo del dictado.

Contrato de `RealtimeSession` (nada de esto debe bloquear ni lanzar al caller):
- `start()`: abre el socket en un thread; se llama desde el hook del teclado.
- `feed(frames)`: solo encola (se llama desde el callback de PortAudio). Lo que
  llega antes de que el socket abra queda en la cola y se envia en orden.
- `finish(timeout)`: manda el ultimo audio con commit y espera el texto final.
  Devuelve el texto o None ante CUALQUIER problema (el caller cae a Groq/local).
- `cancel()`: cierra sin resultado.

La API key NUNCA se loguea ni va en la URL (va en el header xi-api-key).
"""
from __future__ import annotations

import base64
import json
import queue
import threading
import time

import numpy as np

SAMPLE_RATE = 16000
CHUNK_SAMPLES = 1600            # 100 ms: ritmo de envio
CONNECT_TIMEOUT = 5.0
URL_BASE = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
# Margen sobre el tope de grabacion antes de matar el thread por las dudas.
HARD_CAP_MARGIN = 30.0

_END = object()
_COMMITTED = ("committed_transcript", "committed_transcript_with_timestamps")
_ERROR_TYPES = {
    "error", "auth_error", "quota_exceeded", "commit_throttled", "unaccepted_terms",
    "rate_limited", "queue_overflow", "resource_exhausted", "session_time_limit_exceeded",
    "input_error", "invalid_request", "chunk_size_exceeded",
    "insufficient_audio_activity", "transcriber_error",
}


def _default_connect(url: str, headers: dict, timeout: float):
    from websockets.sync.client import connect
    return connect(url, additional_headers=headers, open_timeout=timeout,
                   close_timeout=1.0, max_size=None)


class RealtimeSession:
    def __init__(self, api_key: str, model: str = "scribe_v2_realtime",
                 max_seconds: float = 600.0, language: str | None = None,
                 connect=None):
        self._api_key = api_key
        self._model = model or "scribe_v2_realtime"
        self._max_seconds = float(max_seconds)
        self._language = language if language and language != "auto" else None
        self._connect = connect or _default_connect
        self._q: queue.Queue = queue.Queue()
        self._ws = None
        self._ws_lock = threading.Lock()
        self._cancelled = threading.Event()
        self._end_requested = threading.Event()
        self._done = threading.Event()      # hay resultado, error o se cerro
        self._connected = threading.Event()
        self._started = False
        self._lock = threading.Lock()
        self._samples_fed = 0
        self._texts: list[str] = []
        self._failed = False
        self.error: str | None = None
        self.released_at: float | None = None
        self.last_delay: float | None = None   # finish() -> texto, en segundos

    # ------------------------------------------------------------------ API
    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
        threading.Thread(target=self._run, daemon=True, name="el-rt-send").start()

    def feed(self, frames) -> None:
        """No bloqueante, thread-safe. Descarta si la sesion ya termino/fallo."""
        try:
            if (self._cancelled.is_set() or self._failed or self._end_requested.is_set()
                    or self._done.is_set()):
                return
            a = np.asarray(frames)
            if a.ndim > 1:
                a = a.reshape(a.shape[0], -1)[:, 0]
            a = np.array(a, dtype=np.int16, copy=True)
            if self._samples_fed >= self._max_seconds * SAMPLE_RATE:
                return
            self._samples_fed += len(a)
            self._q.put_nowait(a)
        except Exception:
            pass

    def mark_released(self) -> None:
        self.released_at = time.time()

    def finish(self, timeout: float = 2.0) -> str | None:
        t0 = time.monotonic()
        try:
            self._end_requested.set()
            self._q.put_nowait(_END)
            self._done.wait(max(0.05, float(timeout)))
            text = None
            if not self._failed and not self._cancelled.is_set() and self._done.is_set():
                text = " ".join(t for t in self._texts if t).strip() or None
            if text:
                self.last_delay = time.monotonic() - t0
            return text
        except Exception:
            return None
        finally:
            self._close()

    def cancel(self) -> None:
        self._cancelled.set()
        self._done.set()
        try:
            self._q.put_nowait(_END)
        except Exception:
            pass
        self._close()

    # ------------------------------------------------------------- internals
    def _close(self) -> None:
        with self._ws_lock:
            ws, self._ws = self._ws, None
        if ws is not None:
            # En un thread aparte: ws.close() puede tardar (o colgarse) si el
            # peer no responde, y finish()/cancel() nunca deben esperar eso.
            def _bye():
                try:
                    ws.close()
                except Exception:
                    pass
            threading.Thread(target=_bye, daemon=True, name="el-rt-close").start()

    def _fail(self, why: str) -> None:
        self._failed = True
        self.error = why
        self._done.set()

    def _url(self) -> str:
        url = (f"{URL_BASE}?model_id={self._model}&audio_format=pcm_16000"
               f"&commit_strategy=manual")
        if self._language:
            url += f"&language_code={self._language}"
        return url

    def _send_chunk(self, ws, pcm: np.ndarray, commit: bool) -> None:
        ws.send(json.dumps({
            "message_type": "input_audio_chunk",
            "audio_base_64": base64.b64encode(pcm.tobytes()).decode("ascii"),
            "commit": bool(commit),
            "sample_rate": SAMPLE_RATE,
        }))

    def _run(self) -> None:
        try:
            ws = self._connect(self._url(), {"xi-api-key": self._api_key}, CONNECT_TIMEOUT)
        except Exception as e:
            self._fail(f"connect:{type(e).__name__}")
            return
        with self._ws_lock:
            if self._cancelled.is_set():
                try:
                    ws.close()
                except Exception:
                    pass
                return
            self._ws = ws
        try:
            first = json.loads(ws.recv(timeout=CONNECT_TIMEOUT))
            if first.get("message_type") != "session_started":
                self._fail(f"handshake:{first.get('message_type')}")
                return
        except Exception as e:
            self._fail(f"handshake:{type(e).__name__}")
            return
        self._connected.set()
        threading.Thread(target=self._reader, args=(ws,), daemon=True, name="el-rt-recv").start()

        deadline = time.monotonic() + self._max_seconds + HARD_CAP_MARGIN
        held: np.ndarray | None = None      # 1 chunk de retraso para poder marcar el ultimo con commit
        buf: list[np.ndarray] = []
        buf_n = 0
        try:
            while not self._cancelled.is_set() and not self._failed:
                if time.monotonic() > deadline:
                    self._fail("hard_cap")
                    return
                try:
                    item = self._q.get(timeout=0.2)
                except queue.Empty:
                    continue
                if item is _END:
                    break
                buf.append(item)
                buf_n += len(item)
                if buf_n >= CHUNK_SAMPLES:
                    chunk = np.concatenate(buf)
                    buf, buf_n = [], 0
                    if held is not None:
                        self._send_chunk(ws, held, False)
                    held = chunk
            if self._cancelled.is_set() or self._failed:
                return
            tail = np.concatenate(buf) if buf else None
            if held is not None and tail is not None:
                self._send_chunk(ws, held, False)
                held = tail
            elif held is None:
                held = tail
            if held is None:
                held = np.zeros(CHUNK_SAMPLES, dtype=np.int16)
            self._send_chunk(ws, held, True)
        except Exception as e:
            if not self._cancelled.is_set():
                self._fail(f"send:{type(e).__name__}")

    def _reader(self, ws) -> None:
        try:
            while not self._cancelled.is_set() and not self._done.is_set():
                try:
                    raw = ws.recv(timeout=1.0)
                except TimeoutError:
                    continue
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                mt = msg.get("message_type")
                if mt in _COMMITTED:
                    # Solo cuenta lo comprometido tras pedir el final; los commits
                    # intermedios (si los hubiera) se acumulan igual.
                    self._texts.append((msg.get("text") or "").strip())
                    if self._end_requested.is_set():
                        self._done.set()
                        return
                elif mt in _ERROR_TYPES:
                    self._fail(f"server:{mt}")
                    return
        except Exception as e:
            if not self._cancelled.is_set() and not self._done.is_set():
                self._fail(f"recv:{type(e).__name__}")


# --------------------------------------------------------------------------
# Comillas espurias: Scribe realtime envuelve en comillas dobles las palabras
# en ingles dentro de un dictado en espanol (el "deploy", el "flow"). Solo se
# aplica al texto de este proveedor, antes de vocabulario y limpieza.
import re as _re

_QUOTE_PAIR = _re.compile(r'(["\u201c])([^"\u201c\u201d\n]+?)(["\u201d])')
_SENTENCE_PUNCT = _re.compile(r'[.!?\u00bf\u00a1;:]')
_QUOTE_WORDS = _re.compile(r'\b(comillas?|quotes?|quoting|quoted|cita|citando|textual(?:mente)?)\b',
                           _re.IGNORECASE)
MAX_QUOTED_WORDS = 3
QUOTE_LOOKBACK_WORDS = 4


def strip_spurious_quotes(text: str | None) -> str | None:
    """Quita un par de comillas dobles (rectas o curvas) que envuelve 1-3
    palabras sin puntuacion de oracion. Las deja si envuelven algo mas largo
    (cita real) o si el usuario dijo "comillas"/"quote" justo antes."""
    if not text or ('"' not in text and '\u201c' not in text):
        return text

    def _repl(m):
        inner = m.group(2)
        stripped = inner.strip()
        words = stripped.split()
        if not words or len(words) > MAX_QUOTED_WORDS or _SENTENCE_PUNCT.search(stripped):
            return m.group(0)
        before = text[:m.start()].split()[-QUOTE_LOOKBACK_WORDS:]
        if _QUOTE_WORDS.search(" ".join(before)):
            return m.group(0)
        return inner

    try:
        return _QUOTE_PAIR.sub(_repl, text)
    except Exception:
        return text
