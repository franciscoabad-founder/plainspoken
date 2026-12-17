"""
Plainspoken - Cancelacion de eco del mic en reuniones (alineacion + WebRTC AEC3).

Problema: con el mic de la laptop y parlantes, el mic capta la voz de la otra
parte y sale transcrita como si la hubiera dicho el usuario.

Medicion real (reunion 182, 65 min, 17-oct-2026, correlacion de envolventes):
el desfase entre el eco en el mic y el canal sistema NO es fijo, salta en la
misma reunion: +280 ms al inicio, ~0 a los 17 min y -550 ms desde el min 32
(soundcard rellena el loopback con ceros cuando no suena nada y el contenido se
corre aunque el conteo de muestras siga al reloj). Una compuerta con desfase
fijo (app/bleed_gate.py) silencia el tramo equivocado y el eco se cuela en los
bordes de las frases: justo lo que el usuario veia ("al terminar una frase
cambia a lo que yo digo").

Pipeline:
1. estimate_lag_track(): desfase por ventanas de 30 s (paso 15 s) con
   correlacion de envolventes log-RMS de 10 ms, +-800 ms. Robusto a la
   reverberacion de la sala, que confunde a GCC-PHAT sobre la forma de onda.
2. align_reference(): corre el canal sistema por tramos para que coincida con
   el eco del mic.
3. aec3(): WebRTC AEC3 (livekit.rtc.AudioProcessingModule, el mismo de
   Chrome/Meet) con la referencia alineada; su estimador interno corrige el
   residuo fino.
Si livekit no esta disponible o falla, clean_mic() cae a la compuerta
half-duplex de bleed_gate sobre la referencia ALINEADA (igual mejor que antes).

Referencias de diseno: anarlog/hyprnote (alinea con GCC-PHAT antes del AEC,
desfase max 600 ms), OpenWhispr (WebRTC AEC3 + deteccion de fuga por
correlacion 0-500 ms), screenpipe (AEC3 con 60 ms por defecto).
"""

import numpy as np

SR = 16000
FRAME = 160            # 10 ms: unidad que exige WebRTC APM
_HOP = 160             # envolvente de 10 ms
_MAX_LAG_HOPS = 80     # +-800 ms
_WIN_HOPS = 3000       # 30 s
_STEP_HOPS = 1500      # 15 s
_MIN_CORR = 0.30
_MIN_SYS_ACTIVE = 0.15
_SYS_ACTIVE_RMS = 300.0
# AEC3 tolera que la referencia llegue ANTES que el eco pero no despues:
# medido (revision 18-oct) -38 dB en tiempo, -16 dB con 10-20 ms de retraso.
# El lag se cuantiza a 10 ms, asi que la referencia se adelanta 30 ms.
_CAUSAL_MARGIN_MS = 30
_REFINE_HOPS = 300            # sub-ventanas de 3 s para ubicar cada salto


def _envelope(x: np.ndarray, hop: int = _HOP) -> np.ndarray:
    """RMS por ventana de `hop` muestras, por bloques de ~1 min (una reunion
    de 3 h son 170M muestras: pasarlas enteras a float32 y elevarlas al
    cuadrado se comia ~1 GB transitorio)."""
    k = len(x) // hop
    if k == 0:
        return np.zeros(0, dtype=np.float32)
    out = np.empty(k, dtype=np.float32)
    step = max(1, 6000)  # ventanas por bloque (~60 s con hop de 10 ms)
    for b in range(0, k, step):
        e = min(k, b + step)
        fr = x[b * hop: e * hop].astype(np.float32).reshape(e - b, hop)
        out[b:e] = np.sqrt(np.mean(fr * fr, axis=1))
    return out


def _best_lag(m: np.ndarray, y: np.ndarray) -> tuple[int, float]:
    """Lag (en hops) que maximiza la correlacion de m (mic) contra y (sistema).
    Lag positivo = el eco en el mic llega DESPUES que el sistema."""
    m = m - m.mean()
    y = y - y.mean()
    best_c, best_l = -1.0, 0
    for lag in range(-_MAX_LAG_HOPS, _MAX_LAG_HOPS + 1):
        if lag >= 0:
            a, b = m[lag:], y[: len(y) - lag]
        else:
            a, b = m[:lag], y[-lag:]
        den = np.linalg.norm(a) * np.linalg.norm(b)
        if den <= 0:
            continue
        c = float(np.dot(a, b) / den)
        if c > best_c:
            best_c, best_l = c, lag
    return best_l, best_c


def estimate_lag_track(mic: np.ndarray, system: np.ndarray, sr: int = SR) -> list[tuple[int, int]]:
    """[(muestra_inicio, lag_en_muestras)] por tramos. Tramos sin evidencia
    (el otro no hablo) heredan el lag vecino; sin ninguna evidencia: [(0, 0)]."""
    n = min(len(mic), len(system))
    env_m = _envelope(mic[:n])
    env_s = _envelope(system[:n])
    lm, ls = np.log1p(env_m), np.log1p(env_s)
    k = len(lm)
    hop_samples = int(sr * _HOP / SR) if sr != SR else _HOP
    points: list[tuple[int, int | None]] = []
    starts = list(range(0, max(1, k - _WIN_HOPS + 1), _STEP_HOPS)) or [0]
    for s in starts:
        e = min(k, s + _WIN_HOPS)
        if e - s < 200:
            continue
        if (env_s[s:e] > _SYS_ACTIVE_RMS).mean() < _MIN_SYS_ACTIVE:
            points.append((s, None))
            continue
        lag, c = _best_lag(lm[s:e], ls[s:e])
        points.append((s, lag if c >= _MIN_CORR else None))
    valid = [p for p in points if p[1] is not None]
    if not valid:
        return [(0, 0)]
    # Suavizado: mediana de 3 entre mediciones validas vecinas (descarta un
    # pico espurio aislado sin perder un salto real que persiste).
    lags = [v for _, v in valid]
    smooth = []
    for i in range(len(lags)):
        # En los extremos la mediana de 2 promediaria un lag que no es de
        # ninguno; ahi se usa el valor medido.
        if i == 0 or i == len(lags) - 1:
            smooth.append(int(lags[i]))
            continue
        win = lags[i - 1: i + 2]
        smooth.append(int(np.median(win)))
    vmap = {valid[i][0]: smooth[i] for i in range(len(valid))}
    track = []
    last = smooth[0]
    for s, v in points:
        if v is not None:
            last = vmap[s]
        # El tramo cubre el centro de la ventana hacia adelante.
        start_hop = s + (_WIN_HOPS - _STEP_HOPS) // 2 if track else 0
        track.append((start_hop * hop_samples, last * hop_samples))
    # Compactar tramos con el mismo lag.
    out = [track[0]]
    for st, lg in track[1:]:
        if lg != out[-1][1]:
            out.append((st, lg))
    # Ubicar cada salto con sub-ventanas de 3 s: la grilla de 15 s dejaba
    # hasta ~15 s de eco mal alineado por salto (revision 18-oct).
    refined = [out[0]]
    for (st_prev, lag_a), (st, lag_b) in zip(out, out[1:]):
        h = st // hop_samples
        lo = max(st_prev // hop_samples, h - _WIN_HOPS // 2)
        hi = min(k, h + _WIN_HOPS // 2)
        diffs = []
        for w0 in range(lo, max(lo + 1, hi - _REFINE_HOPS + 1), _REFINE_HOPS // 2):
            w1 = min(k, w0 + _REFINE_HOPS)
            if (env_s[w0:w1] > _SYS_ACTIVE_RMS).mean() < _MIN_SYS_ACTIVE:
                diffs.append((w0, 0.0))
                continue
            ca = _corr_at(lm, ls, w0, w1, lag_a // hop_samples)
            cb = _corr_at(lm, ls, w0, w1, lag_b // hop_samples)
            diffs.append((w0, cb - ca))
        if diffs:
            # frontera que maximiza: antes conviene lag_a, despues lag_b
            best_k, best_score = 0, -1e18
            for i in range(len(diffs) + 1):
                score = -sum(d for _, d in diffs[:i]) + sum(d for _, d in diffs[i:])
                if score > best_score:
                    best_k, best_score = i, score
            if best_k < len(diffs):
                st = diffs[best_k][0] * hop_samples
            else:
                st = hi * hop_samples
        refined.append((max(st, refined[-1][0] + 1), lag_b))
    return refined


def _corr_at(lm: np.ndarray, ls: np.ndarray, w0: int, w1: int, lag: int) -> float:
    """Correlacion de envolventes mic/sistema en [w0, w1) con un lag fijo."""
    a0, a1 = w0, w1
    b0, b1 = w0 - lag, w1 - lag
    if b0 < 0:
        a0 += -b0
        b0 = 0
    if b1 > len(ls):
        a1 -= b1 - len(ls)
        b1 = len(ls)
    if a1 - a0 < 50:
        return 0.0
    a = lm[a0:a1] - lm[a0:a1].mean()
    b = ls[b0:b1] - ls[b0:b1].mean()
    den = np.linalg.norm(a) * np.linalg.norm(b)
    return float(np.dot(a, b) / den) if den > 0 else 0.0


def align_reference(system: np.ndarray, track: list[tuple[int, int]], n: int | None = None) -> np.ndarray:
    """ref[t] = system[t - lag(t)]: el sistema corrido para coincidir con el eco."""
    n = len(system) if n is None else n
    out = np.zeros(n, dtype=np.int16)
    bounds = [st for st, _ in track[1:]] + [n]
    for (st, lag), en in zip(track, bounds):
        st, en = max(0, st), min(n, en)
        if en <= st:
            continue
        src_st, src_en = st - lag, en - lag
        lo, hi = max(0, src_st), min(len(system), src_en)
        if hi > lo:
            out[st + (lo - src_st): st + (lo - src_st) + (hi - lo)] = system[lo:hi]
    return out


class AEC3:
    """WebRTC AEC3 con estado. Una instancia por reunion (en vivo se reusa
    entre chunks para que el filtro adaptativo no arranque de cero)."""

    def __init__(self, sr: int = SR, delay_ms: int = 0):
        from livekit import rtc  # import diferido: dependencia opcional
        self._rtc = rtc
        self.sr = sr
        self.frame = sr // 100
        self.apm = rtc.AudioProcessingModule(echo_cancellation=True, high_pass_filter=True)
        self.apm.set_stream_delay_ms(int(delay_ms))

    def process(self, mic: np.ndarray, ref: np.ndarray) -> np.ndarray:
        rtc, f = self._rtc, self.frame
        n = (min(len(mic), len(ref)) // f) * f
        out = np.array(mic, dtype=np.int16, copy=True)
        mic16 = np.ascontiguousarray(mic[:n], dtype=np.int16)
        ref16 = np.ascontiguousarray(ref[:n], dtype=np.int16)
        for i in range(0, n, f):
            rf = rtc.AudioFrame(ref16[i:i + f].tobytes(), self.sr, 1, f)
            self.apm.process_reverse_stream(rf)
            mf = rtc.AudioFrame(mic16[i:i + f].tobytes(), self.sr, 1, f)
            self.apm.process_stream(mf)
            out[i:i + f] = np.frombuffer(bytes(mf.data), dtype=np.int16)
        return out


_RES_FRAME = 160            # 10 ms
_RES_ACTIVE_RMS = 300.0     # el otro "esta hablando" en la referencia alineada
_RES_DT_FACTOR = 2.0        # tu voz encima: salida > 2x el eco esperado
_RES_HOLD_FRAMES = 15       # 150 ms de mantenimiento de la decision
_RES_BLOCK_FRAMES = 30000   # ganancia del eco re-estimada cada 5 min


def suppress_residual(out: np.ndarray, mic: np.ndarray, ref: np.ndarray) -> tuple[np.ndarray, dict]:
    """Segunda etapa tras AEC3. Medido en la reunion 182: AEC3 deja el eco en
    ~1% del original en la mitad de los tramos, pero en ~10% queda un resto tan
    fuerte como el eco (y Whisper lo transcribe como "Yo"). Aca se silencian
    los tramos donde el otro habla y lo que queda en el mic es mas bajo que
    _RES_DT_FACTOR x el eco esperado (g x referencia): eso es resto de eco.
    Si el mic queda MAS fuerte, sos vos hablando encima (doble habla, ~8% de
    esos tramos) y se conserva: a diferencia de la compuerta half-duplex, no
    se pierde tu voz cuando hablan los dos."""
    f = _RES_FRAME
    n = (min(len(out), len(mic), len(ref)) // f) * f
    if n == 0:
        return out, {"suppressed_pct": 0.0}

    def env(x):
        return _envelope(x[:n], f)

    em, es, eo = env(mic), env(ref), env(out)
    # Referencia "reciente": maximo de los ultimos _RES_HOLD_FRAMES. Cubre la
    # cola del eco (reverberacion de la sala) cuando el otro ya termino la
    # frase: justo el borde donde antes se colaba "lo que dijo el otro" como
    # si fuera del usuario.
    es_recent = es.copy()
    for k in range(1, _RES_HOLD_FRAMES + 1):
        es_recent[k:] = np.maximum(es_recent[k:], es[:-k])
    active = es_recent > _RES_ACTIVE_RMS
    suppress = np.zeros(len(es), dtype=bool)
    gains = []
    for b in range(0, len(es), _RES_BLOCK_FRAMES):
        sl = slice(b, b + _RES_BLOCK_FRAMES)
        core = es[sl] > _RES_ACTIVE_RMS
        if core.sum() < 100:
            g = float(np.median(gains)) if gains else 0.5
        else:
            g = float(np.median(em[sl][core] / es[sl][core]))
            gains.append(round(g, 3))
        suppress[sl] = active[sl] & (eo[sl] < _RES_DT_FACTOR * g * es_recent[sl])
    result = np.array(out, dtype=np.int16, copy=True)
    mask = np.repeat(suppress, f)
    result[:n][mask] = 0
    return result, {"suppressed_pct": round(float(suppress.mean()) * 100, 1), "echo_gain": gains[:12]}


def estimate_single_lag(mic: np.ndarray, system: np.ndarray, sr: int = SR) -> int | None:
    """Un solo lag (muestras) para un tramo corto (chunk en vivo de 20 s).
    None si el otro no hablo lo suficiente o la correlacion es pobre."""
    n = min(len(mic), len(system))
    env_s = _envelope(system[:n])
    if len(env_s) < 200 or (env_s > _SYS_ACTIVE_RMS).mean() < _MIN_SYS_ACTIVE:
        return None
    lag, c = _best_lag(np.log1p(_envelope(mic[:n])), np.log1p(env_s))
    return lag * _HOP if c >= _MIN_CORR else None


class LiveEchoCanceller:
    """Anti-eco para la transcripcion en vivo, chunk a chunk. Mantiene el AEC3
    (filtro adaptado), el ultimo lag valido y buffers absolutos de mic y
    sistema. Con lag negativo (el eco aparece en el mic ANTES que en el
    loopback, -550 ms medido) la referencia de los ultimos |lag| ms del chunk
    todavia no llego: esas muestras del mic se retienen y salen con el chunk
    siguiente, en vez de procesarse contra ceros y dejar pasar el eco
    (revision 18-oct: la cola de 0.5 s conservaba 80-95% del eco)."""

    def __init__(self, sr: int = SR):
        self.sr = sr
        self.lag = 0
        self._margin = int(sr * _CAUSAL_MARGIN_MS / 1000)
        self._keep = int(1.0 * sr)
        self._sys = np.zeros(0, dtype=np.int16)
        self._sys_start = 0          # indice absoluto de _sys[0]
        self._sys_end = 0            # muestras de sistema recibidas
        self._mic = np.zeros(0, dtype=np.int16)
        self._mic_start = 0          # indice absoluto de _mic[0] (pendiente)
        self._aec = None
        self._aec_failed = False

    def _ensure_aec(self):
        if not self._aec_failed and self._aec is None and aec_available():
            try:
                self._aec = AEC3(self.sr)
            except Exception as e:
                print(f"[EchoCancel] AEC3 no disponible en vivo: {e}")
                self._aec_failed = True

    def _run(self, upto: int) -> np.ndarray:
        """Procesa el mic pendiente hasta el indice absoluto `upto`."""
        count = max(0, min(upto - self._mic_start, len(self._mic)))
        if count == 0:
            return np.zeros(0, dtype=np.int16)
        mic = self._mic[:count]
        lag_eff = self.lag - self._margin
        ref = np.zeros(count, dtype=np.int16)
        src0 = self._mic_start - lag_eff - self._sys_start
        lo, hi = max(0, src0), min(len(self._sys), src0 + count)
        if hi > lo:
            ref[lo - src0: lo - src0 + (hi - lo)] = self._sys[lo:hi]
        self._ensure_aec()
        if self._aec is not None:
            out = self._aec.process(mic, ref)
            out, _ = suppress_residual(out, mic, ref)
        else:
            from app import bleed_gate
            out = bleed_gate.gate_mic(mic, ref, self.sr)
        self._mic = self._mic[count:]
        self._mic_start += count
        # recortar sistema que ya no hace falta (con margen para lags +-800 ms)
        need_from = self._mic_start - max(0, self.lag) - self._keep
        drop = max(0, min(len(self._sys), need_from - self._sys_start))
        if drop:
            self._sys = self._sys[drop:]
            self._sys_start += drop
        return out

    def process(self, mic: np.ndarray, system: np.ndarray) -> np.ndarray:
        """Devuelve el mic limpio disponible hasta ahora (puede ser hasta
        |lag| mas corto que la entrada; lo retenido sale en el proximo
        process() o en flush())."""
        try:
            n = min(len(mic), len(system))
            lag = estimate_single_lag(mic[:n], system[:n], self.sr) if n else None
            if lag is not None:
                self.lag = lag
            self._sys = np.concatenate([self._sys, np.asarray(system, dtype=np.int16)])
            self._sys_end += len(system)
            self._mic = np.concatenate([self._mic, np.asarray(mic, dtype=np.int16)])
            # mic[t] necesita sys[t - lag_eff] < sys_end
            upto = self._sys_end + (self.lag - self._margin)
            return self._run(upto)
        except Exception as e:
            print(f"[EchoCancel] Error en vivo (mic sin filtrar): {e}")
            out = np.concatenate([self._mic, np.asarray(mic, dtype=np.int16)]) \
                if len(self._mic) else np.asarray(mic, dtype=np.int16)
            self._mic = np.zeros(0, dtype=np.int16)
            self._mic_start += len(out)
            return out

    def flush(self) -> np.ndarray:
        """Procesa lo retenido (fin de la reunion): sin referencia futura."""
        try:
            return self._run(self._mic_start + len(self._mic))
        except Exception:
            out, self._mic = self._mic, np.zeros(0, dtype=np.int16)
            return out


def aec_available() -> bool:
    try:
        from livekit import rtc  # noqa: F401
        return True
    except Exception:
        return False


def clean_mic(mic: np.ndarray, system: np.ndarray, sr: int = SR) -> tuple[np.ndarray, dict]:
    """Mic sin el eco de la otra parte. Nunca lanza: ante cualquier fallo
    devuelve el mic original (perder el anti-eco es mejor que perder audio)."""
    info: dict = {"method": "none"}
    try:
        n = min(len(mic), len(system))
        if n == 0:
            return mic, info
        track = estimate_lag_track(mic[:n], system[:n], sr)
        info["lag_track_ms"] = [(round(st / sr, 1), round(lg / sr * 1000)) for st, lg in track]
        margin = int(sr * _CAUSAL_MARGIN_MS / 1000)
        ref = align_reference(system[:n], [(st, lg - margin) for st, lg in track], n)
        if aec_available():
            try:
                cleaned = AEC3(sr).process(mic[:n], ref)
                cleaned, rinfo = suppress_residual(cleaned, mic[:n], ref)
                info.update(rinfo)
                info["method"] = "aec3+residual"
                out = np.array(mic, dtype=np.int16, copy=True)
                out[: len(cleaned)] = cleaned
                return out, info
            except Exception as e:
                info["aec_error"] = str(e)
        from app import bleed_gate
        info["method"] = "gate"
        return bleed_gate.gate_mic(mic, np.concatenate([ref, system[n:]]) if len(system) > n else ref, sr), info
    except Exception as e:
        print(f"[EchoCancel] Error (se usa el mic sin filtrar): {e}")
        info["error"] = str(e)
        return mic, info
