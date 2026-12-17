"""
Plainspoken - Transcripcion en vivo de la reunion en curso (estilo Granola).

Mientras el recorder graba, este modulo drena el tap de audio del recorder cada
pocos segundos, junta chunks de ~20s por canal y los manda a Whisper con
beam_size=1. El resultado alimenta el panel inferior de la ventana de notas.

Esto NO reemplaza la transcripcion final: al detener la reunion,
_process_meeting_recording re-transcribe el WAV completo con beam_size=5 y
speaker diarization por canal. Lo de aca es el "en vivo" desechable, con dos
excepciones: se persiste en Meeting.live_transcript (sobrevive un F5 o un
crash) y sirve de fallback si la transcripcion final falla o sale vacia.

Reglas:
- Un solo worker a la vez. start() sobre uno vivo lo detiene primero.
- El worker jamas lanza hacia afuera: cualquier error queda en get_state().
- Se descarta el audio si cambia la generacion del recorder (otra grabacion).
"""

import threading

import numpy as np

from app import bleed_gate, echo_cancel, meeting_merge, recorder, whisper_service

# Cada cuanto se drena el tap del recorder.
DRAIN_TICK = 2.0
# Audio acumulado por canal antes de mandarlo a Whisper. Mas corto = mas
# reactivo pero peor puntuacion y mas overhead de GPU.
CHUNK_SECONDS = 20.0
# Al detener, un resto mas corto que esto no vale una inferencia.
MIN_FLUSH_SECONDS = 1.5
# Por debajo de este RMS el chunk es silencio: no se manda a Whisper (que
# alucinaria "gracias por ver el video").
SILENCE_RMS = 25.0

# Voz real minima (ventanas de 20ms sobre VOICED_RMS) para mandar un chunk.
MIN_VOICED_SECONDS = 1.0
VOICED_RMS = 200.0


def _voiced_seconds(samples: np.ndarray, sample_rate: int) -> float:
    win = max(1, int(sample_rate * 0.02))
    n = len(samples) // win
    if n == 0:
        return 0.0
    frames = samples[: n * win].astype(np.float32).reshape(n, win)
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    return float(np.count_nonzero(rms > VOICED_RMS)) * 0.02


_lock = threading.Lock()
_thread: threading.Thread | None = None
_stop_event: threading.Event | None = None
_meeting_id: int | None = None
_segments: list[dict] = []
_error: str | None = None
_on_update = None


def _label_for(channel: str, mic_label: str, system_label: str) -> str:
    return mic_label if channel == "mic" else system_label


def _worker(meeting_id: int, mic_label: str, system_label: str,
            stop_event: threading.Event, gen: int):
    global _error
    carry = {"mic": np.zeros(0, dtype=np.int16), "system": np.zeros(0, dtype=np.int16)}
    consumed = {"mic": 0, "system": 0}   # samples ya transcritos, para el timestamp
    sample_rate = 16000

    def transcribe(channel: str, samples: np.ndarray, start_sample: int,
                   echo_ref: str | None = None) -> str:
        """Transcribe un chunk y lo publica como segmento. Silencioso ante
        errores. Devuelve el texto publicado. Con `echo_ref` (lo que dijo el
        sistema en el mismo tramo) quita del mic las oraciones que lo repiten:
        ultima red contra el eco residual."""
        global _error
        seconds = len(samples) / float(sample_rate)
        rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) if len(samples) else 0.0
        if rms < SILENCE_RMS:
            return ""
        # Tras la compuerta anti-eco un chunk del mic puede quedar casi todo en
        # ceros con restos sueltos: menos de MIN_VOICED_SECONDS de voz real no
        # vale una inferencia (Whisper alucina sobre esos restos).
        if _voiced_seconds(samples, sample_rate) < min(MIN_VOICED_SECONDS, seconds * 0.25):
            return ""
        try:
            text = whisper_service.transcribe_array(samples, sample_rate=sample_rate)
        except Exception as e:
            _error = str(e)
            print(f"[LiveTranscript] Error transcribiendo chunk de {channel}: {e}")
            return ""
        if echo_ref and text.strip():
            import re as _re
            sentences = [x for x in _re.split(r"(?<=[.!?])\s+", text.strip()) if x.strip()]
            # En vivo echo_ref es el texto de TODO el chunk de 20 s: con 3
            # palabras partial_ratio es demasiado laxo; se exigen 5.
            kept = [x for x in sentences if not meeting_merge.is_echo(x, echo_ref, min_words=5)]
            if len(kept) != len(sentences):
                print(f"[LiveTranscript] {len(sentences) - len(kept)} oracion(es) de eco quitadas del mic")
            text = " ".join(kept)
        if not text.strip():
            return ""
        seg = {
            "t": round(start_sample / float(sample_rate), 1),
            "speaker": _label_for(channel, mic_label, system_label),
            "channel": channel,
            "text": text.strip(),
        }
        with _lock:
            if _meeting_id != meeting_id:
                return ""  # otra reunion tomo el relevo mientras transcribiamos
            _segments.append(seg)
            _segments.sort(key=lambda s: s["t"])
        print(f"[LiveTranscript] +{seconds:.0f}s {seg['speaker']}: {seg['text'][:60]}")
        if _on_update:
            try:
                _on_update(meeting_id, get_text())
            except Exception as e:
                print(f"[LiveTranscript] Error en callback de persistencia: {e}")
        return seg["text"]

    seen = {"mic": False, "system": False}
    # Anti-eco en vivo con estado (AEC3 adaptado + lag + cola del sistema).
    canceller = echo_cancel.LiveEchoCanceller(sample_rate)

    def _emit_pair(n: int):
        mic_chunk = carry["mic"][:n]
        sys_chunk = carry["system"][:n]
        carry["mic"] = carry["mic"][n:]
        carry["system"] = carry["system"][n:]
        if bleed_gate.enabled():
            mic_chunk = canceller.process(mic_chunk, sys_chunk)
        sys_text = transcribe("system", sys_chunk, consumed["system"])
        transcribe("mic", mic_chunk, consumed["mic"], echo_ref=sys_text or None)
        consumed["mic"] += n
        consumed["system"] += n

    while not stop_event.is_set():
        stop_event.wait(DRAIN_TICK)
        try:
            drained = recorder.drain_live()
        except Exception as e:
            _error = str(e)
            break
        if drained["generation"] != gen:
            # Empezo otra grabacion: este worker quedo huerfano.
            print("[LiveTranscript] Generacion del recorder cambio - worker sale")
            return
        sample_rate = drained["sample_rate"]
        for channel in ("mic", "system"):
            new = drained.get(channel)
            if new is not None and len(new):
                carry[channel] = np.concatenate([carry[channel], new])
                seen[channel] = True
        chunk_samples = int(CHUNK_SECONDS * sample_rate)
        # Los dos canales avanzan juntos: el chunk del mic se compuerta con el
        # tramo MISMO del canal sistema (app/bleed_gate.py), para que la voz de
        # la otra persona que el mic capta por los parlantes no aparezca
        # duplicada como si la hubiera dicho el usuario.
        while not stop_event.is_set():
            m_len, s_len = len(carry["mic"]), len(carry["system"])
            if m_len >= chunk_samples and s_len >= chunk_samples:
                _emit_pair(chunk_samples)
                continue
            # Un canal que nunca entrego audio (reunion solo-mic o solo-sistema)
            # o que quedo muy atrasado (canal muerto) no frena al otro.
            progressed = False
            for ch, other in (("mic", "system"), ("system", "mic")):
                if len(carry[ch]) >= chunk_samples and (
                        not seen[other] or len(carry[ch]) >= 3 * chunk_samples):
                    chunk = carry[ch][:chunk_samples]
                    carry[ch] = carry[ch][chunk_samples:]
                    transcribe(ch, chunk, consumed[ch])
                    consumed[ch] += chunk_samples
                    progressed = True
            if not progressed:
                break

    # Flush final: lo que quede en el carry mas lo que el recorder tenga sin drenar.
    try:
        drained = recorder.drain_live()
        if drained["generation"] == gen:
            for channel in ("mic", "system"):
                new = drained.get(channel)
                if new is not None and len(new):
                    carry[channel] = np.concatenate([carry[channel], new])
    except Exception:
        pass
    min_flush_samples = int(MIN_FLUSH_SECONDS * sample_rate)
    if bleed_gate.enabled() and len(carry["mic"]) and len(carry["system"]):
        carry["mic"] = np.concatenate([canceller.process(carry["mic"], carry["system"]),
                                       canceller.flush()])
    elif bleed_gate.enabled():
        tail = canceller.flush()
        if len(tail):
            carry["mic"] = np.concatenate([tail, carry["mic"]])
    sys_tail = ""
    for channel in ("system", "mic"):
        rest = carry[channel]
        if len(rest) >= min_flush_samples:
            got = transcribe(channel, rest, consumed[channel],
                             echo_ref=(sys_tail or None) if channel == "mic" else None)
            if channel == "system":
                sys_tail = got


def start(meeting_id: int, mic_label: str = "Yo", system_label: str = "Participante",
          on_update=None) -> bool:
    """Arranca la transcripcion en vivo de `meeting_id`. Devuelve False si no
    hay grabacion activa. `on_update(meeting_id, text)` se llama en el thread
    del worker cada vez que hay texto nuevo (para persistirlo)."""
    global _thread, _stop_event, _meeting_id, _segments, _error, _on_update

    stop()

    if not recorder.is_recording():
        return False

    with _lock:
        _meeting_id = meeting_id
        _segments = []
        _error = None
        _on_update = on_update
        _stop_event = threading.Event()
        stop_event = _stop_event

    recorder.set_live_tap(True)
    gen = recorder.generation()
    _thread = threading.Thread(
        target=_worker,
        args=(meeting_id, mic_label, system_label, stop_event, gen),
        daemon=True,
    )
    _thread.start()
    print(f"[LiveTranscript] Iniciada para meeting {meeting_id} "
          f"({mic_label} / {system_label})")
    return True


def stop(timeout: float = 20.0):
    """Detiene el worker y espera su flush final. Idempotente."""
    global _thread, _stop_event
    thread, stop_event = _thread, _stop_event
    _thread, _stop_event = None, None
    if stop_event:
        stop_event.set()
    if thread and thread.is_alive():
        thread.join(timeout=timeout)
    recorder.set_live_tap(False)


def is_running() -> bool:
    return bool(_thread and _thread.is_alive())


def get_segments(meeting_id: int | None = None) -> list[dict]:
    with _lock:
        if meeting_id is not None and _meeting_id != meeting_id:
            return []
        return list(_segments)


def get_text(meeting_id: int | None = None) -> str:
    """Transcripcion en vivo como texto plano etiquetado, mismo formato que la
    transcripcion final ([Speaker] texto), para que la minuta pueda usarla."""
    segs = get_segments(meeting_id)
    lines = []
    for s in segs:
        if lines and lines[-1].startswith(f"[{s['speaker']}]"):
            lines[-1] += " " + s["text"]
        else:
            lines.append(f"[{s['speaker']}] {s['text']}")
    return "\n".join(lines)


def get_state(meeting_id: int | None = None) -> dict:
    return {
        "meeting_id": _meeting_id,
        "running": is_running(),
        "error": _error,
        "segments": get_segments(meeting_id),
    }
