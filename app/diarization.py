"""
Plainspoken - Diarizacion del canal SISTEMA (la otra parte de la reunion).

El canal mic siempre es el usuario. El canal sistema puede traer a varias
personas (una llamada con 3 del otro lado); aca se separan por voz para
etiquetarlas "<label> (voz A)", "(voz B)"...

Motor: sherpa-onnx (pyannote segmentation 3.0 + embeddings CAM++ VoxCeleb),
todo local en CPU, sin torch ni token de Hugging Face. Mismo enfoque que
Granola (pyannote local por canal) y que OpenWhispr (sherpa-onnx + CAM++).

Calibracion (17-oct-2026, reuniones reales): con threshold 0.5 (default de
sherpa) una llamada de UNA persona salia con 40 "hablantes"; 0.9 junta la voz
principal. Ademas se exige que una segunda voz hable >=12 s y >=10% del total
del canal para aceptarla (anarlog descarta clusters <12 s). Si no, queda un
solo hablante con el label que puso el usuario: mejor no separar que inventar
personas. ~2.7 s de CPU por minuto de audio.
"""

from pathlib import Path

import numpy as np

import config

_MODELS = Path(__file__).resolve().parent.parent / "models" / "diarization"
_SEG_MODEL = _MODELS / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
_EMB_MODEL = _MODELS / "campplus_en_voxceleb.onnx"
THRESHOLD = 0.9
MIN_SPEAKER_SECONDS = 12.0
MIN_SPEAKER_SHARE = 0.10
MIN_CHANNEL_SPEECH = 3.0

_engine = None
# 8 hilos: 72 s -> 36 s por cada 10 min de audio (medido 18-oct, 16 CPUs).
import os as _os
_THREADS = max(2, min(8, (_os.cpu_count() or 4) // 2))
import threading as _threading
_engine_lock = _threading.Lock()  # sherpa no garantiza uso concurrente


def available() -> bool:
    if not (_SEG_MODEL.exists() and _EMB_MODEL.exists()):
        return False
    try:
        import sherpa_onnx  # noqa: F401
        return True
    except Exception:
        return False


def enabled() -> bool:
    v = config.get("meeting_diarization_enabled")
    return (True if v is None else bool(v)) and available()


def _get_engine():
    global _engine
    if _engine is None:
        import sherpa_onnx as so
        cfg = so.OfflineSpeakerDiarizationConfig(
            segmentation=so.OfflineSpeakerSegmentationModelConfig(
                pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(_SEG_MODEL)),
                num_threads=_THREADS),
            embedding=so.SpeakerEmbeddingExtractorConfig(model=str(_EMB_MODEL), num_threads=_THREADS),
            clustering=so.FastClusteringConfig(num_clusters=-1, threshold=THRESHOLD),
            min_duration_on=0.3, min_duration_off=0.5)
        if not cfg.validate():
            raise RuntimeError("configuracion de sherpa-onnx invalida")
        _engine = so.OfflineSpeakerDiarization(cfg)
    return _engine


def diarize(samples: np.ndarray, sr: int = 16000) -> list[tuple[float, float, int]]:
    """[(inicio_s, fin_s, hablante)] del canal sistema, con hablantes ya
    filtrados (los menores pasan al hablante principal mas cercano en el
    tiempo). Lista vacia si no hay suficiente voz o algo falla."""
    try:
        if sr != 16000 or samples is None or len(samples) < sr * MIN_CHANNEL_SPEECH:
            return []
        x = samples.astype(np.float32) / 32768.0
        with _engine_lock:
            res = _get_engine().process(x).sort_by_start_time()
        segs = [(float(s.start), float(s.end), int(s.speaker)) for s in res]
    except Exception as e:
        print(f"[Diarizacion] Error (se usa un solo hablante del otro lado): {e}")
        return []
    if not segs:
        return []
    total = sum(e - s for s, e, _ in segs)
    if total < MIN_CHANNEL_SPEECH:
        return []
    per = {}
    for s, e, k in segs:
        per[k] = per.get(k, 0.0) + (e - s)
    keep = {k for k, v in per.items() if v >= MIN_SPEAKER_SECONDS and v >= MIN_SPEAKER_SHARE * total}
    if not keep:
        keep = {max(per, key=per.get)}
    out = []
    for i, (s, e, k) in enumerate(segs):
        if k not in keep:
            # al hablante aceptado mas cercano en el tiempo
            best, dist = None, 1e18
            for s2, e2, k2 in segs:
                if k2 in keep:
                    d = 0.0 if (s2 <= e and e2 >= s) else min(abs(s - e2), abs(s2 - e))
                    if d < dist:
                        best, dist = k2, d
            k = best if best is not None else next(iter(keep))
        out.append((s, e, k))
    # Renumerar por orden de aparicion: A, B, C...
    order = []
    for _, _, k in out:
        if k not in order:
            order.append(k)
    remap = {k: i for i, k in enumerate(order)}
    return [(s, e, remap[k]) for s, e, k in out]


def speaker_for(start: float, end: float, turns: list[tuple[float, float, int]]) -> int | None:
    """Hablante con mas solape con [start, end] (como assign_word_speakers de
    whisperX). None si no hay turnos."""
    if not turns:
        return None
    best, best_ov = None, 0.0
    for s, e, k in turns:
        ov = min(e, end) - max(s, start)
        if ov > best_ov:
            best, best_ov = k, ov
    if best is None:
        mid = (start + end) / 2
        best = min(turns, key=lambda t: min(abs(mid - t[0]), abs(mid - t[1])))[2]
    return best


def label(system_label: str, idx: int | None, n_speakers: int) -> str:
    base = system_label or "Participante"
    if n_speakers <= 1 or idx is None:
        return base
    return f"{base} (voz {chr(ord('A') + idx)})"
