"""
Plainspoken - Armado del transcript de una reunion a partir de los dos canales.

Ultima capa contra el eco: aunque el audio ya paso por app/echo_cancel.py,
un segmento del mic que repite casi textual lo que dijo la otra parte en el
mismo momento es eco residual y se borra. Regla de OpenWhispr
(meetingMicHoldback.js): la evidencia de AUDIO solo sospecha; lo que borra es
la coincidencia de TEXTO (vieron voz real del usuario con correlacion 0.73-0.81
contra el loopback, asi que borrar por energia sola se come al usuario).

Tambien limpia transcripts viejos (sin audio) por texto: lineas "[Yo] ..." que
repiten la linea vecina del otro hablante.
"""

import re

try:
    from rapidfuzz import fuzz
except ImportError:  # dependencia opcional: fallback aproximado con difflib
    import difflib as _difflib

    class _FuzzFallback:
        @staticmethod
        def partial_ratio(a: str, b: str) -> float:
            if not a or not b:
                return 0.0
            short, long_ = (a, b) if len(a) <= len(b) else (b, a)
            n = len(short)
            best = 0.0
            for i in range(0, max(1, len(long_) - n + 1)):
                r = _difflib.SequenceMatcher(None, short, long_[i:i + n]).ratio()
                if r > best:
                    best = r
                    if best == 1.0:
                        break
            return best * 100.0

    fuzz = _FuzzFallback()

from app import diarization
from app.stt import hallucination

WINDOW_S = 3.0          # solape temporal para buscar el texto del otro
MIN_WORDS = 3
MATCH_SCORE = 85        # partial_ratio sobre texto normalizado
LEGACY_MATCH_SCORE = 88
LEGACY_MIN_WORDS = 4
LEGACY_NEIGHBORS = 2


def _norm(t: str) -> str:
    t = re.sub(r"[^\w\s]", " ", (t or "").lower())
    return re.sub(r"\s+", " ", t).strip()


def is_echo(mic_text: str, other_text: str, min_words: int = MIN_WORDS) -> bool:
    m, o = _norm(mic_text), _norm(other_text)
    if not m or not o:
        return False
    words = m.split()
    # Menos de `min_words` palabras nunca se borra: "No se.", "Si.", "Claro"
    # del usuario coinciden por azar con palabras del otro y son justo lo que
    # mas se perderia (revision 18-oct-2026). El AEC ya limpia esos restos.
    if len(words) < min_words:
        return False
    if True:
        # El mic tiene que estar CONTENIDO en lo que dijo el otro: si el mic
        # es mucho mas largo, partial_ratio alinearia el texto del otro dentro
        # del mic y se borraria tambien lo que dijo el usuario.
        if len(m) > 1.3 * len(o):
            return False
        return fuzz.partial_ratio(m, o) >= MATCH_SCORE
    return False


def dedupe_mic(mic_segs: list[dict], sys_segs: list[dict]) -> tuple[list[dict], int]:
    """Quita del mic los segmentos que repiten lo que el sistema dijo en el
    mismo momento (+-WINDOW_S). Devuelve (segmentos, cuantos se quitaron)."""
    kept, dropped = [], 0
    for s in mic_segs:
        near = " ".join(t["text"] for t in sys_segs
                        if t["end"] >= s["start"] - WINDOW_S and t["start"] <= s["end"] + WINDOW_S)
        if near and is_echo(s["text"], near):
            dropped += 1
            continue
        kept.append(s)
    return kept, dropped


def build_transcript(mic_segs: list[dict], sys_segs: list[dict], mic_label: str,
                     system_label: str, turns: list | None = None) -> tuple[str, dict]:
    """Transcript "[Hablante] texto" ordenado por tiempo, con el eco textual
    quitado y el canal sistema separado por voz si hay diarizacion."""
    mic_segs = [s for s in mic_segs if (s.get("text") or "").strip()]
    sys_segs = [s for s in sys_segs if (s.get("text") or "").strip()]
    mic_segs, dropped = dedupe_mic(mic_segs, sys_segs)
    n_spk = len({k for _, _, k in turns}) if turns else 1
    items = [(s["start"], s["text"].strip(), mic_label or "Yo") for s in mic_segs]
    for s in sys_segs:
        idx = diarization.speaker_for(s["start"], s["end"], turns) if turns else None
        items.append((s["start"], s["text"].strip(), diarization.label(system_label, idx, n_spk)))
    items.sort(key=lambda x: x[0])
    lines, cur, parts = [], None, []
    for _, text, spk in items:
        if spk != cur:
            if parts:
                lines.append(f"[{cur}] {' '.join(parts)}")
            cur, parts = spk, [text]
        else:
            parts.append(text)
    if parts:
        lines.append(f"[{cur}] {' '.join(parts)}")
    return "\n".join(lines), {"echo_segments_removed": dropped, "system_speakers": n_spk}


_LINE = re.compile(r"^\[([^\]]+)\]\s*(.*)$")


def clean_legacy_transcript(text: str, mic_label: str | None) -> tuple[str, dict]:
    """Limpieza por texto de un transcript ya guardado (sin audio):
    - lineas del usuario (mic_label) que repiten la linea vecina del otro;
    - lineas que son solo una alucinacion tipica ("Gracias por ver el video.").
    Conservador: ante la duda la linea se queda."""
    if not text:
        return text, {"echo_lines_removed": 0, "hallucination_lines_removed": 0}
    rows = []
    for raw in text.splitlines():
        m = _LINE.match(raw.strip())
        rows.append((m.group(1), m.group(2)) if m else (None, raw))
    echo = halluc = 0
    out = []
    for i, (spk, body) in enumerate(rows):
        if spk is not None and hallucination.is_known_hallucination(body):
            halluc += 1
            continue
        if spk is not None and mic_label and spk == mic_label:
            neigh = [_norm(rows[j][1]) for j in range(max(0, i - LEGACY_NEIGHBORS), min(len(rows), i + LEGACY_NEIGHBORS + 1))
                     if j != i and rows[j][0] not in (None, spk) and rows[j][1]]
            if neigh:
                # Oracion por oracion: solo se quita la oracion del usuario que
                # esta contenida casi textual en una linea vecina del otro.
                sentences = [x for x in re.split(r"(?<=[.!?])\s+", body) if x.strip()]
                keep_s = []
                for sent in sentences:
                    ns = _norm(sent)
                    if len(ns.split()) >= LEGACY_MIN_WORDS and any(
                            len(ns) <= 1.2 * len(n) and fuzz.partial_ratio(ns, n) >= LEGACY_MATCH_SCORE
                            for n in neigh):
                        echo += 1
                        continue
                    keep_s.append(sent)
                if not keep_s:
                    continue
                body = " ".join(keep_s)
        out.append((spk, body))
    # Re-unir lineas consecutivas del mismo hablante que quedaron pegadas.
    merged = []
    for spk, body in out:
        if merged and spk is not None and merged[-1][0] == spk:
            merged[-1] = (spk, merged[-1][1] + " " + body)
        else:
            merged.append((spk, body))
    lines = [f"[{s}] {b}" if s is not None else b for s, b in merged]
    return "\n".join(lines), {"echo_lines_removed": echo, "hallucination_lines_removed": halluc}
