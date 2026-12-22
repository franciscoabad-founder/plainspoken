"""
Plainspoken - Meeting recorder: captures mic and/or system audio (WASAPI loopback).
Uses soundcard library for loopback (system audio) and sounddevice for mic.

Diseno de robustez:
- Cada canal (mic / sistema) escribe sus frames a un WAV "inflight" en disco
  (recordings/inflight/) cada ~1s, no se acumula todo en RAM. Si el proceso
  muere, el audio sobrevive y web/api.py lo recupera al arrancar.
- Si un canal muere a mitad de grabacion (mic desconectado, audifonos BT
  apagados), el otro canal sigue grabando. El canal muerto intenta
  reconectarse al dispositivo default actual; el hueco se rellena con
  silencio para que los dos canales queden alineados en el mix estereo.
- Solo si TODOS los canales activos llevan >30s muertos se auto-detiene la
  grabacion, con la razon real (no "silence" 10 minutos despues).
"""

import os
import sys
import time
import wave
import struct
import threading
import tempfile
import numpy as np
try:
    import sounddevice as sd
except OSError:
    if not sys.platform.startswith("linux"):
        raise
    # Browser dictation still works on systems without native PortAudio.
    sd = None

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config

SAMPLE_RATE = 16000
CHANNELS = 1
DTYPE = "int16"

SILENCE_THRESHOLD = 300     # RMS threshold for int16 audio (above = sound detected)
SILENCE_TIMEOUT = 600       # 10 minutes in seconds
PROGRESS_LOG_INTERVAL = 300  # log captured-audio progress every 5 minutes
MIC_STALL_SECONDS = 10      # no frames from mic for this long = mic is dead
RECONNECT_INTERVAL = 10     # seconds between reconnection attempts of a dead channel
ALL_DEAD_GRACE = 30         # all channels dead for this long -> auto-stop
MONITOR_TICK = 5
FLUSH_INTERVAL = 1.0

INFLIGHT_DIR = config.RECORDINGS_DIR / "inflight"

# Techo del tap de transcripcion en vivo: 5 min de audio por canal. Solo se
# alcanza si el consumidor murio; en operacion normal se drena cada ~20s.
LIVE_TAP_MAX_SAMPLES = SAMPLE_RATE * 300


class _Channel:
    """State for one capture channel (mic or system)."""

    def __init__(self, name: str):
        self.name = name              # "mic" | "system"
        self.enabled = False
        self.alive = False
        self.error: str | None = None
        self.device_label: str | None = None
        self.lock = threading.Lock()
        self.pending: list[np.ndarray] = []
        self.wav: wave.Wave_write | None = None
        self.wav_path: str | None = None
        self.written_samples = 0      # samples already flushed to disk
        self.pending_samples = 0
        self.last_frame_time = 0.0
        self.last_sound_time = 0.0
        self.died_at = 0.0
        self.last_reconnect_attempt = 0.0
        self.reconnects = 0
        # Tap para transcripcion en vivo: copia paralela de los frames que el
        # consumidor (app/live_transcript.py) drena cada pocos segundos. Vive
        # aparte de `pending` porque ese se vacia al disco cada ~1s.
        self.live_pending: list[np.ndarray] = []
        self.live_samples = 0

    def reset(self):
        self.__init__(self.name)

    def push(self, frames: np.ndarray, rms: float | None = None):
        now = time.time()
        if _paused:
            # En pausa el audio se descarta (no va al WAV ni al en vivo), pero
            # el canal sigue "vivo" para el monitor: sin esto la pausa se
            # leeria como mic trabado o silencio y auto-detendria la reunion.
            self.last_frame_time = now
            self.last_sound_time = now
            return
        with self.lock:
            self.pending.append(frames)
            self.pending_samples += len(frames)
            if _live_tap_enabled:
                self.live_pending.append(frames)
                self.live_samples += len(frames)
                # Si el consumidor se cuelga, tirar lo mas viejo antes que
                # crecer sin techo durante una reunion de horas.
                while self.live_samples > LIVE_TAP_MAX_SAMPLES and self.live_pending:
                    self.live_samples -= len(self.live_pending.pop(0))
        self.last_frame_time = now
        if rms is None:
            rms = float(np.sqrt(np.mean(frames.astype(np.float32) ** 2)))
        if rms > SILENCE_THRESHOLD:
            self.last_sound_time = now

    def captured_samples(self) -> int:
        with self.lock:
            return self.written_samples + self.pending_samples

    def mark_dead(self, error: str):
        # Record the error even if the channel never got to alive (a capture
        # thread that dies during setup must still be visible/diagnosable).
        self.alive = False
        if self.died_at == 0:
            self.died_at = time.time()
        if error != self.error:
            print(f"[Recorder] Canal {self.name} MUERTO: {error}")
        self.error = error

    def mark_alive(self, device_label: str | None = None):
        was_dead = self.died_at > 0
        self.alive = True
        self.error = None
        if device_label:
            self.device_label = device_label
        self.last_frame_time = time.time()
        if was_dead:
            self.reconnects += 1
            print(f"[Recorder] Canal {self.name} RECONECTADO"
                  f" ({device_label or self.device_label}), reconexion #{self.reconnects}")

    def fill_gap_to_now(self, start_time: float):
        """Pad with silence so this channel stays time-aligned after an outage."""
        expected = int((_timeline_now() - start_time) * SAMPLE_RATE)
        gap = expected - self.captured_samples()
        if gap > 0:
            print(f"[Recorder] Canal {self.name}: rellenando hueco de "
                  f"{round(gap / SAMPLE_RATE, 1)}s con silencio")
            with self.lock:
                self.pending.append(np.zeros(gap, dtype=np.int16))
                self.pending_samples += gap
                # El tap en vivo tambien recibe el relleno: sin esto la muestra
                # N del mic y la N del sistema dejan de ser el mismo instante y
                # la compuerta anti-eco en vivo compara tramos desalineados.
                if _live_tap_enabled:
                    self.live_pending.append(np.zeros(gap, dtype=np.int16))
                    self.live_samples += gap

    def flush(self):
        # Snapshot atomico de chunks + wav: si un stop()/start() nos gana la
        # carrera (reset, wav nuevo), este flush escribe al wav VIEJO (peor
        # caso: ValueError sobre wav cerrado, tragado) y nunca contamina la
        # grabacion siguiente con audio de esta.
        with self.lock:
            chunks, n = self.pending, self.pending_samples
            self.pending, self.pending_samples = [], 0
            wav = self.wav
        if chunks and wav:
            data = np.concatenate([c.reshape(-1) for c in chunks]).astype(np.int16)
            try:
                wav.writeframes(data.tobytes())
                self.written_samples += n
            except ValueError:
                pass  # wav cerrado por stop() durante un stall: se pierde ese ~1s

    def drain_live(self) -> np.ndarray | None:
        """Devuelve (y vacia) el audio acumulado en el tap de live. None si no hay."""
        with self.lock:
            chunks, n = self.live_pending, self.live_samples
            self.live_pending, self.live_samples = [], 0
        if not chunks or n == 0:
            return None
        return np.concatenate([c.reshape(-1) for c in chunks]).astype(np.int16)

    def close_wav(self):
        self.flush()
        if self.wav:
            try:
                self.wav.close()
            except Exception:
                pass
            self.wav = None


_recording = False
# Generation counter: los threads de una grabacion vieja (monitor/loopback
# en pleno sleep durante el stop) ven cambiar la generacion y salen, en vez
# de "adoptar" la grabacion siguiente y duplicarse.
_generation = 0
_start_time: float = 0
# Pausa: mientras _paused, push() descarta los frames. Al reanudar, _start_time
# se corre hacia adelante lo que duro la pausa, asi la linea de tiempo (y el
# relleno de huecos de fill_gap_to_now) no cuenta el tramo pausado.
_paused = False
_paused_at: float = 0.0
_paused_total: float = 0.0
_max_duration_seconds: float | None = None
_stop_callback = None
_stop_reason: str | None = None
_lock = threading.Lock()
_mic = _Channel("mic")
_system = _Channel("system")
_mic_stream = None
_mic_device_index: int | None = None   # user-selected device (None = default)
_system_device_id: str | None = None
_loopback_thread: threading.Thread | None = None
_flusher_thread: threading.Thread | None = None
_mix_error: str | None = None
# Mientras esta en True, cada push() deja una copia de los frames en el tap
# que consume la transcripcion en vivo. Se prende/apaga con set_live_tap().
_live_tap_enabled = False


# ---------------------------------------------------------------------------
# Device discovery
# ---------------------------------------------------------------------------
def list_devices() -> dict:
    """Enumerate input mics (sounddevice/WASAPI) and output speakers
    (soundcard, used as loopback sources)."""
    mics = []
    if sd is None:
        return {"mics": [], "speakers": []}
    try:
        try:
            default_name = sd.query_devices(kind="input").get("name") or ""
        except Exception:
            default_name = ""
        hostapis = sd.query_hostapis()
        wasapi_idx = next(
            (i for i, h in enumerate(hostapis) if "WASAPI" in h.get("name", "")), None
        )
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] <= 0:
                continue
            if wasapi_idx is not None and d["hostapi"] != wasapi_idx:
                continue
            # MME truncates names to 31 chars; WASAPI names are complete, so
            # the default (reported via MME) is matched by prefix.
            is_default = bool(default_name) and (
                d["name"].startswith(default_name) or default_name.startswith(d["name"])
            )
            mics.append({"id": i, "name": d["name"], "is_default": is_default})
    except Exception as e:
        print(f"[Recorder] Error enumerando microfonos: {e}")

    speakers = []
    try:
        import soundcard as sc
        try:
            default_id = sc.default_speaker().id
        except Exception:
            default_id = None
        for s in sc.all_speakers():
            speakers.append({"id": str(s.id), "name": s.name, "is_default": s.id == default_id})
    except Exception as e:
        print(f"[Recorder] Error enumerando parlantes: {e}")

    return {"mics": mics, "speakers": speakers}


def resolve_mic_index(name: str | None) -> int | None:
    """Map a stored device name back to a current index. None = default."""
    if not name:
        return None
    for m in list_devices()["mics"]:
        if m["name"] == name:
            return m["id"]
    return None


def get_mic_status() -> dict:
    if sd is None:
        return {"available": False, "device": None,
                "message": "Para el micrófono nativo instala libportaudio2 o usa Dictar en el navegador."}
    try:
        device = sd.query_devices(kind="input")
        return {"available": True, "device": device.get("name")}
    except Exception as e:
        return {"available": False, "device": None, "message": str(e)}


def get_loopback_status() -> dict:
    try:
        import soundcard as sc
        speaker = sc.default_speaker()
        if speaker:
            return {"available": True, "device": speaker.name, "method": "WASAPI loopback"}
    except Exception:
        pass
    return {
        "available": False,
        "device": None,
        "method": None,
        "message": "No se pudo detectar dispositivo de salida de audio para loopback.",
    }


# ---------------------------------------------------------------------------
# Mic capture
# ---------------------------------------------------------------------------
def _mic_callback(indata, frames, time_info, status):
    if not (_recording and _mic.alive):
        return
    _mic.push(indata.reshape(-1).copy())


def _mic_finished():
    """PortAudio closed the stream on its own (device unplugged/changed)."""
    if _recording and _mic.enabled and _mic.alive:
        _mic.mark_dead("stream de microfono cerrado por el sistema (dispositivo desconectado?)")


def _open_mic_stream(device_index: int | None):
    """Open + start an input stream. Raises on failure."""
    stream = sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=CHANNELS,
        dtype=DTYPE,
        callback=_mic_callback,
        finished_callback=_mic_finished,
        blocksize=1024,
        device=device_index,
    )
    stream.start()
    return stream


def _mic_device_label(device_index: int | None) -> str:
    try:
        if device_index is not None:
            return sd.query_devices(device_index).get("name") or f"device {device_index}"
        return sd.query_devices(kind="input").get("name") or "default"
    except Exception:
        return "default"


def _try_reconnect_mic():
    global _mic_stream
    if not _recording:
        return False
    _mic.last_reconnect_attempt = time.time()
    if _mic_stream:
        try:
            _mic_stream.close()
        except Exception:
            pass
        _mic_stream = None
    # Try the user-selected device first, then whatever the current default is.
    for device in ([_mic_device_index] if _mic_device_index is not None else []) + [None]:
        try:
            stream = _open_mic_stream(device)
        except Exception:
            continue
        _mic_stream = stream
        if not _recording:
            # stop() gano la carrera mientras abriamos: no dejar un stream
            # huerfano capturando para siempre.
            try:
                stream.close()
            except Exception:
                pass
            _mic_stream = None
            return False
        _mic.fill_gap_to_now(_start_time)
        _mic.mark_alive(_mic_device_label(device))
        return True
    return False


# ---------------------------------------------------------------------------
# Loopback (system audio) capture
# ---------------------------------------------------------------------------
def _still_mine(gen: int) -> bool:
    return _recording and gen == _generation


def _loopback_capture(system_device_id: str | None, gen: int):
    """Capture system audio via soundcard WASAPI loopback. Retries with the
    current default speaker if the chosen device dies mid-recording."""
    # soundcard solo inicializa COM en el thread que lo importa por primera
    # vez. Cada grabacion corre en un thread nuevo: sin este CoInitializeEx
    # explicito, la SEGUNDA reunion de la sesion muere con 0x800401f0.
    import ctypes
    com_hr = -1
    try:
        com_hr = ctypes.windll.ole32.CoInitializeEx(None, 0)  # MTA
    except Exception:
        pass
    try:
        _loopback_capture_inner(system_device_id, gen)
    finally:
        if com_hr in (0, 1):  # S_OK / S_FALSE: nos toca despejar
            try:
                ctypes.windll.ole32.CoUninitialize()
            except Exception:
                pass


def _loopback_capture_inner(system_device_id: str | None, gen: int):
    import soundcard as sc
    prefer_selected = True
    attempts = 0
    while _still_mine(gen):
        speaker = None
        try:
            if prefer_selected and system_device_id:
                try:
                    speaker = next(
                        s for s in sc.all_speakers() if str(s.id) == str(system_device_id)
                    )
                except StopIteration:
                    speaker = None
            if speaker is None:
                speaker = sc.default_speaker()
            if not speaker:
                raise RuntimeError("no hay parlante default para loopback")

            loopback_mic = sc.get_microphone(speaker.id, include_loopback=True)
            with loopback_mic.recorder(samplerate=SAMPLE_RATE, channels=1) as rec:
                if not _still_mine(gen):
                    break
                # Siempre, incluida la PRIMERA conexion: el setup del thread
                # (import, COM, abrir WASAPI) tarda ~0.3-1.5s y sin este pad
                # el canal sistema queda adelantado ese delta todo el archivo.
                _system.fill_gap_to_now(_start_time)
                _system.mark_alive(speaker.name)
                while _still_mine(gen):
                    data = rec.record(numframes=1024)
                    if not _still_mine(gen):
                        break
                    int_data = np.clip(data.reshape(-1) * 32767, -32768, 32767).astype(np.int16)
                    _system.push(int_data)
        except Exception as e:
            _system.mark_dead(f"loopback error: {e}")
            _system.last_reconnect_attempt = time.time()
            # After the selected device fails once, fall back to the default
            # speaker on every retry (the user may have unplugged it for good).
            prefer_selected = False
            attempts += 1
            # WASAPI a veces rechaza el open justo despues de otro cierre;
            # los primeros reintentos van rapido, luego cada RECONNECT_INTERVAL.
            delay = 2 if attempts <= 3 else RECONNECT_INTERVAL
            waited = 0.0
            while _still_mine(gen) and waited < delay:
                time.sleep(0.5)
                waited += 0.5


# ---------------------------------------------------------------------------
# Monitor: progress, max-duration, silence, channel health, auto-stop
# ---------------------------------------------------------------------------
def set_live_tap(enabled: bool):
    """Prende/apaga la copia de frames para transcripcion en vivo. Al apagarlo
    se descarta lo que quedaba, para que la siguiente reunion arranque limpia."""
    global _live_tap_enabled
    _live_tap_enabled = enabled
    if not enabled:
        for ch in (_mic, _system):
            ch.drain_live()


def drain_live() -> dict:
    """Audio nuevo desde el ultimo drain, por canal. Los canales deshabilitados
    (o sin audio nuevo) vienen en None. `generation` permite al consumidor
    detectar que empezo otra grabacion y descartar su buffer."""
    return {
        "generation": _generation,
        "sample_rate": SAMPLE_RATE,
        "mic": _mic.drain_live() if _mic.enabled else None,
        "system": _system.drain_live() if _system.enabled else None,
    }


def generation() -> int:
    return _generation


def set_stop_callback(cb):
    """cb(reason: str) runs in a background thread when the recorder
    auto-stops. reason: "silence" | "max_duration" | "audio_error"."""
    global _stop_callback
    _stop_callback = cb


def _fire_stop_callback(reason: str):
    global _stop_reason
    _stop_reason = reason
    cb = _stop_callback
    if cb:
        threading.Thread(target=cb, args=(reason,), daemon=True).start()


def _flusher_loop(gen: int):
    while _still_mine(gen):
        time.sleep(FLUSH_INTERVAL)
        for ch in (_mic, _system):
            if ch.enabled:
                try:
                    ch.flush()
                except Exception as e:
                    print(f"[Recorder] Error escribiendo {ch.name} a disco: {e}")


def _monitor_loop(gen: int):
    global _mic_stream
    last_progress_log = time.time()
    all_dead_since = 0.0
    while _still_mine(gen):
        time.sleep(MONITOR_TICK)
        if not _still_mine(gen):
            break
        now = time.time()

        # Mic stall: callbacks stopped arriving but PortAudio never told us.
        if _mic.enabled and _mic.alive and (now - _mic.last_frame_time) > MIC_STALL_SECONDS:
            _mic.mark_dead(
                f"microfono sin entregar audio por {MIC_STALL_SECONDS}s (desconectado?)"
            )

        # Mic reconnection (loopback reconnects inside its own thread).
        if (_mic.enabled and not _mic.alive
                and (now - _mic.last_reconnect_attempt) >= RECONNECT_INTERVAL):
            if _try_reconnect_mic():
                all_dead_since = 0.0

        # All enabled channels dead -> nothing is being captured. Give the
        # reconnection loops a grace period, then stop with the real reason.
        enabled = [ch for ch in (_mic, _system) if ch.enabled]
        if enabled and all(not ch.alive for ch in enabled):
            if all_dead_since == 0.0:
                all_dead_since = now
            elif (now - all_dead_since) > ALL_DEAD_GRACE:
                print("[Recorder] Todos los canales muertos - deteniendo grabacion")
                _fire_stop_callback("audio_error")
                break
        else:
            all_dead_since = 0.0

        if now - last_progress_log >= PROGRESS_LOG_INTERVAL:
            last_progress_log = now
            cap = captured_seconds()
            states = ", ".join(
                f"{ch.name}={'vivo' if ch.alive else 'MUERTO'}"
                for ch in (_mic, _system) if ch.enabled
            )
            print(f"[Recorder] Progreso: {round(now - _start_time)}s transcurridos, "
                  f"capturado mic={cap['mic']}s sistema={cap['system']}s ({states})")

        if _max_duration_seconds and (_timeline_now() - _start_time) >= _max_duration_seconds:
            print("[Recorder] Max duration reached - auto-stopping")
            _fire_stop_callback("max_duration")
            break

        # Silence: only live channels count (a dead channel's stale timestamp
        # must not keep the recording open, nor kill it early).
        live_sounds = [ch.last_sound_time for ch in enabled if ch.alive]
        if live_sounds and all(
            t > 0 and (now - t) > SILENCE_TIMEOUT for t in live_sounds
        ):
            print("[Recorder] Silence timeout - auto-stopping")
            _fire_stop_callback("silence")
            break


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def start(use_mic: bool = True, use_system: bool = True,
          max_duration_seconds: float | None = None,
          mic_device_index: int | None = None,
          system_device_id: str | None = None) -> tuple[bool, str | None]:
    """Start recording the requested channel(s). Returns (ok, error_message)."""
    global _recording, _start_time, _max_duration_seconds, _stop_reason
    global _mic_stream, _loopback_thread, _flusher_thread
    global _mic_device_index, _system_device_id, _generation, _mix_error

    with _lock:
        if _recording:
            return False, "Ya hay una grabacion en curso"
        if not use_mic and not use_system:
            return False, "Hay que activar al menos un canal (microfono o sistema)"

        if use_mic and sd is None:
            return False, get_mic_status()["message"]
        if use_system:
            status = get_loopback_status()
            if not status["available"]:
                return False, status.get("message") or \
                    "No hay dispositivo de audio del sistema disponible"

        _mic.reset()
        _system.reset()
        _mic.enabled = use_mic
        _system.enabled = use_system
        _max_duration_seconds = max_duration_seconds
        _stop_reason = None
        _mix_error = None
        _mic_device_index = mic_device_index
        _system_device_id = system_device_id

        try:
            INFLIGHT_DIR.mkdir(parents=True, exist_ok=True)
            ts = time.strftime("%Y%m%d_%H%M%S")
            for ch in (_mic, _system):
                if not ch.enabled:
                    continue
                ch.wav_path = str(INFLIGHT_DIR / f"{ts}_{ch.name}.wav")
                wf = wave.open(ch.wav_path, "wb")
                wf.setnchannels(CHANNELS)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                ch.wav = wf
        except Exception as e:
            for ch in (_mic, _system):
                ch.close_wav()
                _remove_quiet(ch.wav_path)
            _mic.reset()
            _system.reset()
            print(f"[Recorder] No se pudo crear el buffer en disco: {e}")
            return False, f"No se pudo crear el buffer de grabacion en disco: {e}"

        if use_mic:
            try:
                _mic_stream = _open_mic_stream(mic_device_index)
            except Exception as e_mic:
                if mic_device_index is not None:
                    # Selected device failed - fall back to system default (and
                    # remember it, so reconnections don't retry the dead device).
                    try:
                        _mic_stream = _open_mic_stream(None)
                        mic_device_index = None
                        _mic_device_index = None
                    except Exception:
                        _mic_stream = None
                else:
                    _mic_stream = None
                if _mic_stream is None:
                    for ch in (_mic, _system):
                        ch.close_wav()
                        _remove_quiet(ch.wav_path)
                    _mic.reset()
                    _system.reset()
                    print(f"[Recorder] Failed to open mic input: {e_mic}")
                    return False, f"No se pudo abrir el microfono: {e_mic}"
            _mic.mark_alive(_mic_device_label(mic_device_index))
            _mic.last_sound_time = time.time()

        # La generacion sube ANTES de _recording=True: un thread viejo que
        # despierte en medio ve gen distinta y sale, nunca adopta esta grabacion.
        _generation += 1
        gen = _generation
        _recording = True
        _start_time = time.time()
        _reset_pause_state()

        if use_system:
            _system.last_sound_time = time.time()
            _loopback_thread = threading.Thread(
                target=_loopback_capture, args=(system_device_id, gen), daemon=True
            )
            _loopback_thread.start()

        _flusher_thread = threading.Thread(target=_flusher_loop, args=(gen,), daemon=True)
        _flusher_thread.start()
        threading.Thread(target=_monitor_loop, args=(gen,), daemon=True).start()

        mic_dev = _mic.device_label or "-"
        print(f"[Recorder] Grabacion iniciada: mic={'ON (' + mic_dev + ')' if use_mic else 'off'}"
              f" sistema={'ON' if use_system else 'off'}"
              f" max={max_duration_seconds or 'sin limite'}")
        return True, None


def stop(reason: str = "manual") -> dict | None:
    """Stop recording and produce the final WAV.
    Returns {path, duration, channels, mic_seconds, system_seconds,
    stop_reason, channel_errors} or None if no audio was captured."""
    global _recording, _mic_stream, _loopback_thread, _stop_callback, _stop_reason
    with _lock:
        if not _recording:
            return None
        _recording = False
        if _stop_reason is None:
            _stop_reason = reason
        duration = _timeline_now() - _start_time
        _reset_pause_state()

        if _mic_stream:
            try:
                _mic_stream.stop()
                _mic_stream.close()
            except Exception:
                pass
            _mic_stream = None

        if _loopback_thread:
            _loopback_thread.join(timeout=3)
            _loopback_thread = None
        if _flusher_thread:
            _flusher_thread.join(timeout=3)

        _stop_callback = None

        for ch in (_mic, _system):
            ch.close_wav()

        channel_errors = {
            ch.name: ch.error for ch in (_mic, _system) if ch.enabled and ch.error
        }
        mic_secs = round(_mic.written_samples / SAMPLE_RATE, 1)
        sys_secs = round(_system.written_samples / SAMPLE_RATE, 1)

        try:
            result = _mix_files(
                _mic.wav_path if _mic.enabled and _mic.written_samples > 0 else None,
                _system.wav_path if _system.enabled and _system.written_samples > 0 else None,
            )
        except Exception as e:
            # Disco lleno, MemoryError, lo que sea: NO tirar la excepcion (el
            # caller debe poder limpiar su estado) y NO borrar los inflight -
            # el audio esta intacto en disco y recover_inflight() lo salva en
            # el proximo arranque.
            global _mix_error
            _mix_error = f"fallo el mezclado final: {e}"
            print(f"[Recorder] ERROR en mix final ({e}) - audio preservado en {INFLIGHT_DIR}")
            return None
        # The inflight copies only matter for crash recovery; the mix succeeded,
        # so remove them (also remove empty files from channels that never captured).
        for ch in (_mic, _system):
            _remove_quiet(ch.wav_path)

        if result is None:
            print(f"[Recorder] Stop ({_stop_reason}): sin audio capturado")
            return None

        path, channels_used = result
        print(f"[Recorder] Stop ({_stop_reason}): {channels_used}, "
              f"mic={mic_secs}s sistema={sys_secs}s, {round(duration)}s totales")
        return {
            "path": path,
            "duration": duration,
            "channels": channels_used,
            "mic_seconds": mic_secs,
            "system_seconds": sys_secs,
            "stop_reason": _stop_reason,
            "channel_errors": channel_errors,
        }


def _remove_quiet(path: str | None):
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def _wav_data_span(path: str) -> tuple[int, int] | None:
    """(byte_offset, n_samples) of the data chunk of a 16-bit mono PCM WAV,
    tolerating a broken header (a crashed process may not have patched
    nframes, so sizes are derived from the real file size, not the header)."""
    try:
        size = os.path.getsize(path)
        if size <= 44:
            return None
        with open(path, "rb") as f:
            header = f.read(12)
            if header[:4] != b"RIFF" or header[8:12] != b"WAVE":
                return None
            while True:
                chunk = f.read(8)
                if len(chunk) < 8:
                    return None
                cid, clen = chunk[:4], struct.unpack("<I", chunk[4:8])[0]
                if cid == b"data":
                    offset = f.tell()
                    n_bytes = size - offset
                    n_bytes -= n_bytes % 2
                    return (offset, n_bytes // 2) if n_bytes > 0 else None
                f.seek(clen + (clen % 2), 1)
    except Exception as e:
        print(f"[Recorder] Error leyendo {path}: {e}")
        return None


MIX_CHUNK_SAMPLES = SAMPLE_RATE * 60  # mezclar de a 1 minuto, no todo en RAM


def _read_span_chunk(f, span_end: int, n: int) -> np.ndarray:
    """Read up to n samples (never past span_end bytes), zero-padded to n."""
    avail = max(0, (span_end - f.tell()) // 2)
    take = min(n, avail)
    data = np.frombuffer(f.read(take * 2), dtype=np.int16) if take else np.empty(0, np.int16)
    if len(data) < n:
        data = np.concatenate([data, np.zeros(n - len(data), np.int16)])
    return data


def _mix_files(mic_path: str | None, system_path: str | None) -> tuple[str, str] | None:
    """Combine channel WAVs into the final file, streaming in chunks (a 3h
    meeting is ~350 MB per channel - never load it whole). Both -> stereo
    (mic left, system right), padding the shorter channel with silence (a
    channel that died mid-meeting must not truncate the other). One -> mono
    copy. Returns (path, channels_used) or None."""
    mic_span = _wav_data_span(mic_path) if mic_path else None
    sys_span = _wav_data_span(system_path) if system_path else None
    if mic_span is None and sys_span is None:
        return None

    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False, dir=tempfile.gettempdir())
    tmp.close()

    if mic_span and sys_span:
        total = max(mic_span[1], sys_span[1])
        with open(mic_path, "rb") as fm, open(system_path, "rb") as fs, \
                wave.open(tmp.name, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            fm.seek(mic_span[0])
            fs.seek(sys_span[0])
            mic_end = mic_span[0] + mic_span[1] * 2
            sys_end = sys_span[0] + sys_span[1] * 2
            done = 0
            while done < total:
                n = min(MIX_CHUNK_SAMPLES, total - done)
                left = _read_span_chunk(fm, mic_end, n)
                right = _read_span_chunk(fs, sys_end, n)
                wf.writeframes(np.column_stack((left, right)).astype(np.int16).tobytes())
                done += n
        return tmp.name, "both"

    path, span = (mic_path, mic_span) if mic_span else (system_path, sys_span)
    with open(path, "rb") as f, wave.open(tmp.name, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        f.seek(span[0])
        end = span[0] + span[1] * 2
        done = 0
        while done < span[1]:
            n = min(MIX_CHUNK_SAMPLES, span[1] - done)
            wf.writeframes(_read_span_chunk(f, end, n).tobytes())
            done += n
    return tmp.name, "mic" if mic_span else "system"


# ---------------------------------------------------------------------------
# Crash recovery
# ---------------------------------------------------------------------------
def recover_inflight() -> dict | None:
    """Salvage audio left in the inflight dir by a crashed recording.
    Returns {path, duration, channels} or None. Cleans the inflight dir."""
    if _recording or not INFLIGHT_DIR.exists():
        return None
    files = sorted(INFLIGHT_DIR.glob("*.wav"))
    if not files:
        return None
    mic_path = next((str(f) for f in files if f.stem.endswith("_mic")), None)
    system_path = next((str(f) for f in files if f.stem.endswith("_system")), None)
    result = _mix_files(mic_path, system_path)
    for f in files:
        _remove_quiet(str(f))
    if result is None:
        return None
    path, channels_used = result
    try:
        with wave.open(path, "rb") as wf:
            duration = wf.getnframes() / wf.getframerate()
    except Exception:
        duration = 0.0
    print(f"[Recorder] Audio recuperado de crash: {channels_used}, {round(duration)}s")
    return {"path": path, "duration": duration, "channels": channels_used}


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------
def is_recording() -> bool:
    return _recording


def elapsed() -> float:
    if not _recording or _start_time == 0:
        return 0.0
    return _timeline_now() - _start_time


def _timeline_now() -> float:
    """time.time() pero congelado mientras la grabacion esta en pausa."""
    return _paused_at if _paused else time.time()


def _reset_pause_state():
    global _paused, _paused_at, _paused_total
    _paused, _paused_at, _paused_total = False, 0.0, 0.0


def pause() -> bool:
    """Pausa la grabacion en curso (break en la reunion). Idempotente."""
    global _paused, _paused_at
    with _lock:
        if not _recording or _paused:
            return False
        _paused_at = time.time()
        _paused = True
    print(f"[Recorder] Grabacion en PAUSA ({round(_paused_at - _start_time)}s grabados)")
    return True


def resume() -> bool:
    """Reanuda una grabacion pausada. Idempotente."""
    global _paused, _start_time, _paused_total
    with _lock:
        if not _recording or not _paused:
            return False
        now = time.time()
        gap = now - _paused_at
        _start_time += gap
        _paused_total += gap
        _paused = False
        # Un canal que no entrego frames durante la pausa (loopback mudo) no
        # debe leerse como silencio prolongado y auto-detener la reunion.
        for ch in (_mic, _system):
            ch.last_sound_time = now
            ch.last_frame_time = now
    print(f"[Recorder] Grabacion REANUDADA tras {round(gap)}s de pausa")
    return True


def is_paused() -> bool:
    return bool(_recording and _paused)


def paused_seconds() -> float:
    """Segundos totales en pausa en esta grabacion (incluye la pausa en curso)."""
    if not _recording:
        return 0.0
    return _paused_total + ((time.time() - _paused_at) if _paused else 0.0)


def has_loopback() -> bool:
    return _system.alive


def captured_seconds() -> dict:
    return {
        "mic": round(_mic.captured_samples() / SAMPLE_RATE, 1),
        "system": round(_system.captured_samples() / SAMPLE_RATE, 1),
    }


def channel_status() -> dict:
    """Live per-channel health for the UI."""
    out = {}
    for ch in (_mic, _system):
        out[ch.name] = {
            "enabled": ch.enabled,
            "alive": ch.alive,
            "device": ch.device_label,
            "captured_seconds": round(ch.captured_samples() / SAMPLE_RATE, 1),
            "error": ch.error,
            "reconnects": ch.reconnects,
        }
    return out


def get_last_error() -> str | None:
    errors = [f"{ch.name}: {ch.error}" for ch in (_mic, _system) if ch.enabled and ch.error]
    if _mix_error:
        errors.append(_mix_error)
    return "; ".join(errors) if errors else None


def get_stop_reason() -> str | None:
    return _stop_reason


def last_sound_time() -> float:
    times = [ch.last_sound_time for ch in (_mic, _system) if ch.last_sound_time > 0]
    return max(times) if times else 0
