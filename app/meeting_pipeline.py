"""
Plainspoken - Pipeline de la transcripcion FINAL de una reunion estereo
(canal 0 = mic del usuario, canal 1 = audio del sistema / la otra parte).

1. app/echo_cancel.clean_mic: realinea el sistema contra el eco del mic
   (el desfase salta dentro de una misma reunion) + WebRTC AEC3 + supresion
   del resto de eco que no pisa la doble habla.
2. Diarizacion del canal sistema (app/diarization, sherpa-onnx), en paralelo
   con el STT para no sumar su tiempo al total.
3. STT de cada canal por separado (el proveedor pasa `transcribe_mono`).
4. Filtro de alucinaciones por segmento + quitar eco textual + armado
   "[Hablante] texto" (app/meeting_merge).

Medido en la reunion 182 (10 min con Groq, 17-oct-2026): palabras del otro
transcritas como del usuario 367 sin filtro, 48 con la compuerta vieja, 13
con este pipeline antes del filtro textual; y conserva mas voz del usuario
que la compuerta (639 vs 595 palabras propias).
"""

import os
import tempfile
import threading
import time
import wave

import numpy as np

import config
from app import diarization, echo_cancel, meeting_merge
from app.stt import hallucination


def aec_enabled() -> bool:
    v = config.get("meeting_bleed_gate_enabled")  # nombre historico del switch anti-eco
    return True if v is None else bool(v)


def _write_mono(data: np.ndarray, sr: int) -> str:
    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.close()
    with wave.open(tmp.name, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(np.ascontiguousarray(data, dtype=np.int16).tobytes())
    return tmp.name


def clean_segments(segs: list[dict]) -> list[dict]:
    """Quita segmentos vacios, marcados como no-habla, o que son solo una
    alucinacion tipica corta ("Gracias.", "Suscribete al canal")."""
    out = []
    for sg in segs or []:
        txt = (sg.get("text") or "").strip()
        if not txt or not hallucination.keep_segment(sg):
            continue
        dur = float(sg.get("end", 0)) - float(sg.get("start", 0))
        if hallucination.strip_known(txt, dur) == "":
            continue
        out.append({"start": float(sg["start"]), "end": float(sg["end"]), "text": txt,
                    "no_speech_prob": sg.get("no_speech_prob"), "avg_logprob": sg.get("avg_logprob")})
    return out


def transcribe_stereo_samples(mic: np.ndarray, system: np.ndarray, sr: int,
                              transcribe_mono, mic_label: str, system_label: str
                              ) -> tuple[str, float, dict]:
    """`transcribe_mono(path) -> (segments: list[dict], duration: float)`.
    Devuelve (transcript, duracion, info de diagnostico)."""
    info: dict = {}
    # La diarizacion solo necesita el canal sistema: arranca PRIMERO y corre
    # en paralelo con el anti-eco y el STT (era el cuello de botella: 161 s
    # para 30 min, y antes arrancaba recien despues del AEC).
    turns_box: dict = {}
    diar_thread = None
    if diarization.enabled():
        def _diar():
            t = time.time()
            turns_box["turns"] = diarization.diarize(system, sr)
            turns_box["seconds"] = round(time.time() - t, 1)
        diar_thread = threading.Thread(target=_diar, daemon=True)
        diar_thread.start()

    t0 = time.time()
    if aec_enabled():
        mic, ainfo = echo_cancel.clean_mic(mic, system, sr)
        info["echo"] = {k: v for k, v in ainfo.items() if k != "lag_track_ms"}
        info["echo"]["lags_ms"] = sorted({lg for _, lg in ainfo.get("lag_track_ms", [])})
    info["echo_seconds"] = round(time.time() - t0, 1)

    mic_path = _write_mono(mic, sr)
    sys_path = _write_mono(system, sr)
    try:
        # Los dos canales a la vez: antes iban uno despues del otro y el STT
        # de una reunion de 2 h tardaba el doble.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as ex:
            f_mic = ex.submit(transcribe_mono, mic_path)
            f_sys = ex.submit(transcribe_mono, sys_path)
            mic_segs, duration = f_mic.result()
            sys_segs, sys_duration = f_sys.result()
    finally:
        for p in (mic_path, sys_path):
            try:
                os.unlink(p)
            except OSError:
                pass

    if diar_thread is not None:
        diar_thread.join(timeout=1800)
    turns = turns_box.get("turns") or []
    info["diarization_seconds"] = turns_box.get("seconds")

    text, minfo = meeting_merge.build_transcript(
        clean_segments(mic_segs), clean_segments(sys_segs), mic_label, system_label, turns)
    info.update(minfo)
    print(f"[Reunion] Transcript armado: {info}")
    return text, float(duration or sys_duration or len(mic) / float(sr)), info


def read_stereo(path: str) -> tuple[np.ndarray, np.ndarray, int] | None:
    with wave.open(str(path), "rb") as wf:
        if wf.getnchannels() != 2:
            return None
        sr = wf.getframerate()
        n = wf.getnframes()
        # Por bloques directo a dos arrays mono preasignados: readframes() de
        # todo el archivo + los .copy() de cada canal llegaban a ~2x el tamano
        # del WAV en RAM (reuniones de horas).
        left = np.empty(n, dtype=np.int16)
        right = np.empty(n, dtype=np.int16)
        pos = 0
        block = sr * 60
        while pos < n:
            raw = wf.readframes(min(block, n - pos))
            if not raw:
                break
            frames = np.frombuffer(raw, dtype=np.int16).reshape(-1, 2)
            k = frames.shape[0]
            left[pos:pos + k] = frames[:, 0]
            right[pos:pos + k] = frames[:, 1]
            pos += k
    if pos < n:  # el header prometia mas frames de los que habia
        left, right = left[:pos].copy(), right[:pos].copy()
    return left, right, sr
