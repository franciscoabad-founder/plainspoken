"""
Plainspoken - Compuerta anti-eco del microfono en reuniones.

Problema (reportado 16-oct-2026): con el mic de la laptop y sin audifonos, el
microfono capta por los parlantes la voz de la otra persona. Como cada canal se
transcribe por separado, lo que dijo "Pepe" aparece dos veces: una bien
etiquetada (canal sistema) y otra etiquetada como el usuario (canal mic). En la
transcripcion se ve como si los dos se alternaran diciendo lo mismo.

Solucion: half-duplex por ventanas cortas. Donde el canal sistema tiene voz
(la otra persona hablando), el mic se silencia, con un "hangover" para cubrir el
retardo y la reverberacion del parlante al mic. Cuando la otra persona calla,
el mic pasa intacto.

Costo conocido: si los dos hablan a la vez, se pierde lo que dijo el usuario en
ese tramo. En reuniones el solapamiento es corto y es mucho mejor que duplicar
todo lo que dice la otra parte. Se desactiva con `meeting_bleed_gate_enabled`.
"""

import numpy as np

import config

# Ventana de analisis (ms). 20ms es lo usual para energia de voz.
WINDOW_MS = 20
# RMS (int16) por encima del cual el canal sistema "tiene voz". El loopback es
# digital: el silencio real da ~0, asi que un umbral bajo es seguro.
SYSTEM_ACTIVE_RMS = 150.0
# Tiempo que el mic sigue silenciado despues de que el sistema calla: cubre la
# latencia de salida del parlante + eco de la sala.
HANGOVER_MS = 300
# Antes de que el sistema arranque tambien se silencia un poco: el audio sale
# por el parlante con algo de retardo respecto al loopback, nunca antes.
PRE_MS = 0


def enabled() -> bool:
    try:
        v = config.get("meeting_bleed_gate_enabled")
        return True if v is None else bool(v)
    except Exception:
        return True


# Bloque de procesamiento: una reunion de 2h son ~115M muestras; pasar todo el
# canal a float32 de una vez se comia ~1.5 GB. Por bloques el pico es chico.
_BLOCK_SAMPLES = 16000 * 60


def _window_activity(system: np.ndarray, win: int) -> np.ndarray:
    """Booleano por ventana: True si el sistema tiene voz. Por bloques."""
    n = len(system)
    n_win = (n + win - 1) // win
    active = np.zeros(n_win, dtype=bool)
    block = max(win, (_BLOCK_SAMPLES // win) * win)
    for b in range(0, n, block):
        chunk = system[b:b + block].astype(np.float32)
        k = (len(chunk) + win - 1) // win
        padded = np.zeros(k * win, dtype=np.float32)
        padded[:len(chunk)] = chunk
        rms = np.sqrt(np.mean(padded.reshape(k, win) ** 2, axis=1))
        active[b // win: b // win + k] = rms > SYSTEM_ACTIVE_RMS
    return active


def _dilate(active: np.ndarray) -> np.ndarray:
    """Una ventana activa enciende las `hang` siguientes y las `pre` anteriores."""
    hang = int(np.ceil(HANGOVER_MS / WINDOW_MS))
    pre = int(np.ceil(PRE_MS / WINDOW_MS))
    n_win = len(active)
    idx = np.flatnonzero(active)
    if not len(idx) or not (hang or pre):
        return active
    dil = np.zeros(n_win + 1, dtype=np.int32)
    np.add.at(dil, np.clip(idx - pre, 0, n_win), 1)
    np.add.at(dil, np.clip(idx + hang + 1, 0, n_win), -1)
    return np.cumsum(dil[:n_win]) > 0


def system_activity_mask(system: np.ndarray, sample_rate: int) -> np.ndarray:
    """Mascara booleana por muestra: True donde el canal sistema tiene voz
    (dilatada con el hangover). Solo para senales cortas: gate_mic no la usa."""
    if len(system) == 0:
        return np.zeros(0, dtype=bool)
    win = max(1, int(sample_rate * WINDOW_MS / 1000))
    active = _dilate(_window_activity(system, win))
    return np.repeat(active, win)[:len(system)]


def gate_mic(mic: np.ndarray, system: np.ndarray, sample_rate: int) -> np.ndarray:
    """Devuelve una copia del mic con ceros donde el sistema tiene voz.

    Si los largos difieren, solo se compuerta el tramo comun (el resto del mic
    pasa tal cual). Nunca lanza: ante cualquier problema devuelve el mic
    original, porque perder la compuerta es mejor que perder el audio."""
    try:
        if mic is None or system is None or len(mic) == 0 or len(system) == 0:
            return mic
        n = min(len(mic), len(system))
        win = max(1, int(sample_rate * WINDOW_MS / 1000))
        active = _dilate(_window_activity(system[:n], win))
        out = np.array(mic, copy=True)
        block = max(win, (_BLOCK_SAMPLES // win) * win)
        for b in range(0, n, block):
            e = min(n, b + block)
            w0 = b // win
            mask = np.repeat(active[w0: w0 + (e - b + win - 1) // win], win)[: e - b]
            out[b:e][mask] = 0
        return out
    except Exception as e:
        print(f"[BleedGate] Error aplicando la compuerta (se usa el mic sin filtrar): {e}")
        return mic
