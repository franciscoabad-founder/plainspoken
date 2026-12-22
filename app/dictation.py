"""
Plainspoken - Desktop dictation app with overlay, push-to-talk, hands-free mode,
brain-note hotkey, and tray icon.
"""

import sys
import os

# Register NVIDIA DLL dirs before any transitive import of ctranslate2.
if sys.platform == "win32":
    import site
    from pathlib import Path as _Path
    _dll_dirs = []
    for _sp in site.getsitepackages():
        _nvidia_root = _Path(_sp) / "nvidia"
        if _nvidia_root.is_dir():
            for _pkg in _nvidia_root.iterdir():
                _bin = _pkg / "bin"
                if _bin.is_dir():
                    try:
                        os.add_dll_directory(str(_bin))
                    except Exception:
                        pass
                    _dll_dirs.append(str(_bin))
    if _dll_dirs:
        os.environ["PATH"] = os.pathsep.join(_dll_dirs) + os.pathsep + os.environ.get("PATH", "")

import io
import re
import time
import wave
import threading
from dataclasses import dataclass
import tempfile
import numpy as np
import sounddevice as sd
import pyperclip
from pynput import keyboard
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from app import whisper_service, llm_service, vocabulary, media_control, recorder
from app import paste_service, live_learning
from app.audio_watchdog import AudioWatchdog
from app.stt import hallucination, vad
from app.stt.elevenlabs_realtime import RealtimeSession, strip_spurious_quotes

# Sesion de STT en streaming (ElevenLabs realtime) de la grabacion en curso.
# None = proveedor "default" o modo privado. La toma _stop_worker al soltar la
# tecla y se la pasa a process_audio; si la grabacion se abandona se cancela.
_rt_session: RealtimeSession | None = None

# ---------------------------------------------------------------------------
# Audio state
# ---------------------------------------------------------------------------
SAMPLE_RATE = 16000
CHANNELS = 1
DTYPE = "int16"

recording = False
audio_frames: list[np.ndarray] = []
stream: sd.InputStream | None = None
# Stream pre-abierto (sin arrancar) para que el push-to-talk no pague el costo
# de abrir el dispositivo WASAPI en cada grabacion (~100-300ms).
_prepared_stream: sd.InputStream | None = None
# Serializa el acceso al modelo Whisper entre el preview streaming y la
# transcripcion final (el modelo no es thread-safe).
_asr_lock = threading.Lock()
# Generacion de grabacion + watchdog de audio (detecta que el callback de
# PortAudio dejo de entregar frames sin lanzar excepcion).
_record_gen = 0
_record_started_at = 0.0
_audio_watchdog: AudioWatchdog | None = None
_swaps_this_recording = 0
# Tope de duracion del dictado (dictation_max_seconds, default 600). Incidente
# real: una grabacion de 19.7 h ocupo ~2 GB de RAM. `_rec_samples` cuenta las
# muestras de la grabacion en curso; al pasar `_max_samples` se corta sola y se
# procesa normal. `_max_len_latch` evita que, con las teclas aun apretadas, el
# auto-repeat de on_press arranque otra grabacion de inmediato.
DEFAULT_MAX_SECONDS = 600
_rec_samples = 0
_max_samples = DEFAULT_MAX_SECONDS * SAMPLE_RATE
_max_stop_fired = False
_max_len_latch = False
# Paradas de grabacion en vuelo (el trabajo pesado de on_release corre en un
# thread aparte, ver _schedule_stop). start_recording espera a que no haya
# ninguna: sin esto una grabacion nueva podria cerrarle el stream a la vieja.
_pending_stops = 0
_pending_stops_lock = threading.Lock()
_no_pending_stop = threading.Event()
_no_pending_stop.set()
# Nombre del microfono que esta grabando ahora mismo (no el default del
# sistema): _swap_recording_device lo usa como `dead_name` para no reabrir el
# mismo dispositivo trabado. None cuando no hay grabacion.
_current_mic_name: str | None = None
keys_pressed: set = set()
lock = threading.Lock()
overlay = None
tray_icon = None

# Listener global de pynput. Se guarda para poder recrearlo desde la web app:
# Windows puede soltar el low-level keyboard hook (si un callback tarda mas de
# LowLevelHooksTimeout) sin que el objeto Listener muera, y en ese estado el
# hotkey no responde mas hasta reiniciar el proceso.
_listener = None
_listener_started_at: float = 0.0
_last_key_event_ts: float = 0.0  # Ultimo evento recibido: delata un hook muerto
# Resultado de la ultima verificacion activa del listener (ver _verify_listener).
# None = nunca se verifico en este proceso (nadie llamo a reset_dictation()).
_listener_verified: bool | None = None
_listener_verified_at: float = 0.0
# Watchdog del listener (ver start_listener_watchdog_thread).
_watchdog_last_check_at: float = 0.0
_watchdog_recoveries: int = 0
# Escalacion: recrear el Listener en el mismo proceso NO revive un hook
# low-level que Windows ya mato; solo un reinicio real del proceso lo hace.
_last_auto_restart_at: float = 0.0
# Si este proceso lo lanzo _restart_flow_process (mas abajo), heredar el
# cooldown de 1h del padre que lo lanzo. Sin esto, un hijo nuevo arranca con
# este global en 0.0 (falsy) - el guard de "1 por hora" de la linea de abajo
# nunca bloquea nada en el hijo, y una falla persistente (ej. pantalla
# bloqueada, donde la sonda F24 no puede llegar al desktop seguro y siempre
# "falla") reinicia el proceso sin limite, cada ~130s toda la noche.
if os.environ.get("FLOW_RESTART") == "1":
    _last_auto_restart_at = time.time()
_auto_restarts: int = 0
# Si el usuario toco el teclado hace menos que esto, el hook esta vivo por
# definicion y el watchdog no inyecta nada. Deja la inyeccion de F24 solo para
# los ratos de inactividad, que es justo cuando ocurre la falla.
WATCHDOG_RECENT_KEY_WINDOW = 90.0
# Aunque haya actividad reciente de teclado, cada tanto forzamos la inyeccion
# de F24 para no quedarnos ciegos: sin esto, un usuario que teclea seguido nunca
# gatilla la verificacion activa y un hook a medio morir pasaria desapercibido.
WATCHDOG_FORCED_PROBE_INTERVAL = 300.0
# Si el usuario insiste con el PTT mientras el modelo carga, la segunda
# pulsacion graba igual y la transcripcion espera al modelo.
_model_warned_at: float = 0.0
FORCE_RECORD_WINDOW = 6.0  # segundos para "insistir" y grabar igual

# ---------------------------------------------------------------------------
# Mode tracking
# ---------------------------------------------------------------------------
hands_free_active = False   # True while hands-free recording is active
brain_note_active = False   # True while brain-note hotkey recording is active
private_active = False      # True while private-mode recording is active (no trace)
# Cuando se prendio el ultimo modo (hands_free/brain_note/private) en on_press,
# no cuando arranco la ultima grabacion (_record_started_at): entre que
# on_press prende el flag y el thread de start_recording corre y actualiza
# _record_started_at, ese timestamp todavia refleja la grabacion ANTERIOR
# (potencialmente minutos atras). _check_dictation_state_sane usa ESTE
# timestamp como guard para no apagar un modo que recien se esta prendiendo.
_mode_flag_set_at: float = 0.0
_hf_triggered = False       # Prevents re-toggle while combo is still held
_brain_triggered = False    # Prevents re-trigger while brain combo is still held
_private_triggered = False  # Prevents re-trigger while private combo is still held
_ptt_start_timer = None     # threading.Timer - delays PTT start to allow extension combos
_ptt_timer_started_at: float = 0.0  # Cuando se armo _ptt_start_timer: delata un timer pegado
_consecutive_dropped_ptt = 0  # PTT seguidos que no capturaron audio; a los 3 se reinicia el dictado
# Esc cancela la grabacion en curso (cancel_key). El latch evita que, con la
# tecla de dictado aun apretada, el auto-repeat de on_press vuelva a grabar;
# se limpia al soltar la tecla de dictado (igual que _max_len_latch).
_cancel_latch = False
# Generaciones canceladas con Esc. El hook la marca AL INSTANTE (antes de que
# un on_release pueda agendar una parada normal); _stop_worker la consulta y
# toma la rama de cancelacion aunque la parada la haya agendado el release.
_cancelled_gens: set = set()
# Un arranque de PTT ya salio del timer pero start_recording aun no publico
# recording=True: Esc tiene que poder cancelarlo igual.
_start_in_flight = False
# Generacion de la grabacion duena del stream y de la sesion de streaming
# actuales. _record_gen avanza tambien al cancelar; esta no, asi una parada
# vieja (stop worker) solo toca recursos de SU grabacion.
_active_gen = 0
# Primer bloque de audio de la grabacion en curso: (generacion, Event). El
# callback de PortAudio solo marca el Event; un thread muestra el overlay.
_first_audio: tuple | None = None
# Sin audio a los 1.5 s el overlay avisa "el microfono no responde" (el
# AudioWatchdog recien cambia de mic a los 2.5 s).
MIC_SILENT_WARN_SECONDS = 1.5


def _note_dropped_ptt() -> None:
    """Un PTT termino sin audio. Al tercero seguido, reinicia el dictado."""
    global _consecutive_dropped_ptt
    _consecutive_dropped_ptt += 1
    if _consecutive_dropped_ptt >= 3:
        _consecutive_dropped_ptt = 0
        print("[Plainspoken] 3 PTT seguidos sin audio - reiniciando el dictado")
        # Off-thread: _note_dropped_ptt corre bajo `lock` en el callback del
        # listener; reset_dictation -> _verify_listener inyecta F24 y espera a
        # que otro callback lo reciba, callback que se colgaria en el mismo
        # `lock`. Ademas evita el self-join del thread del listener.
        threading.Thread(
            target=reset_dictation, kwargs={"reason": "3 PTT sin audio"}, daemon=True
        ).start()


def _note_successful_ptt() -> None:
    """Un PTT capturo audio: corta la racha de fallos."""
    global _consecutive_dropped_ptt
    _consecutive_dropped_ptt = 0


# ---------------------------------------------------------------------------
# Hotkey parsing
# ---------------------------------------------------------------------------
def _parse_hotkey(hotkey_str: str) -> tuple[set, set]:
    """Parse a two-key hotkey like 'ctrl+alt' into two modifier sets (legacy PTT parser)."""
    parts = hotkey_str.lower().split("+")
    ctrl_keys: set = set()
    other_keys: set = set()
    for p in parts:
        p = p.strip()
        if p == "ctrl":
            ctrl_keys = {keyboard.Key.ctrl_l, keyboard.Key.ctrl_r}
        elif p == "alt":
            other_keys = {keyboard.Key.alt_l, keyboard.Key.alt_r}
        elif p == "win":
            other_keys = {keyboard.Key.cmd, keyboard.Key.cmd_l, keyboard.Key.cmd_r}
        elif p == "shift":
            other_keys = {keyboard.Key.shift_l, keyboard.Key.shift_r}
    return ctrl_keys, other_keys


def _key_vk(key):
    """Virtual-key code de una tecla de pynput (KeyCode.vk o Key.<x>.value.vk);
    None si no se puede (objetos raros, strings de tests)."""
    vk = getattr(key, "vk", None)
    if vk is None:
        vk = getattr(getattr(key, "value", None), "vk", None)
    return vk if isinstance(vk, int) else None


def _discard_pressed(key) -> None:
    """Saca `key` de keys_pressed. Con Ctrl apretado pynput reporta la tecla
    como caracter de control ('\\x16') al presionar y como otro objeto al soltar,
    y KeyCode.__eq__ compara por char: el discard() no la encontraba y quedaba
    una "tecla fantasma" (41 casos medidos). Se elimina tambien por vk."""
    keys_pressed.discard(key)
    vk = _key_vk(key)
    if vk is not None:
        for k in [k for k in keys_pressed if _key_vk(k) == vk]:
            keys_pressed.discard(k)


def is_hotkey_active() -> bool:
    hotkey = config.get("hotkey")
    set_a, set_b = _parse_hotkey(hotkey)
    has_a = bool(keys_pressed & set_a) if set_a else True
    has_b = bool(keys_pressed & set_b) if set_b else True
    return has_a and has_b


def is_combo_active(hotkey_str: str) -> bool:
    """Return True when ALL keys in hotkey_str are currently pressed.
    Handles: ctrl, alt, shift, win, space, any single char, or named Key attrs.
    """
    for part in hotkey_str.lower().split("+"):
        part = part.strip()
        if part == "ctrl":
            if not (keys_pressed & {keyboard.Key.ctrl_l, keyboard.Key.ctrl_r}):
                return False
        elif part == "alt":
            if not (keys_pressed & {keyboard.Key.alt_l, keyboard.Key.alt_r}):
                return False
        elif part == "shift":
            if not (keys_pressed & {keyboard.Key.shift_l, keyboard.Key.shift_r}):
                return False
        elif part == "win":
            if not (keys_pressed & {keyboard.Key.cmd, keyboard.Key.cmd_l, keyboard.Key.cmd_r}):
                return False
        elif part == "space":
            if keyboard.Key.space not in keys_pressed:
                return False
        elif len(part) == 1:
            if keyboard.KeyCode.from_char(part) not in keys_pressed:
                return False
        else:
            try:
                if getattr(keyboard.Key, part) not in keys_pressed:
                    return False
            except AttributeError:
                return False
    return True


# ---------------------------------------------------------------------------
# PTT delayed start (80 ms buffer lets extension combos cancel it)
# ---------------------------------------------------------------------------
def _cancel_ptt_timer():
    global _ptt_start_timer
    if _ptt_start_timer is not None:
        _ptt_start_timer.cancel()
        _ptt_start_timer = None


def _warn_model_not_ready(local: bool = False):
    """Shown when the user triggers a recording hotkey before Whisper has
    finished loading + warming up.

    Ademas de avisar, pide la carga del modelo: si algo lo dejo descargado
    (cambio de modelo en Settings, unload por idle, un load fallido), esta es
    la que hace que el dictado se recupere solo en vez de quedar muerto hasta
    reiniciar Plainspoken.
    """
    global _model_warned_at
    _model_warned_at = time.time()
    if local:
        # Modo privado: solo sirve el modelo LOCAL (nunca la nube).
        whisper_service.ensure_local_model_async()
        print("[Plainspoken] Modelo local de Whisper no listo: el modo privado "
              "no usa la nube, cargando")
        if overlay:
            overlay.show_loading_model()
        return
    whisper_service.ensure_model_async()
    state = whisper_service.get_state()
    if state["error"]:
        print(f"[Plainspoken] Whisper no cargo ({state['error']}), reintentando; hotkey ignorado")
    else:
        print("[Plainspoken] Modelo de Whisper aun cargando, hotkey ignorado "
              "(insiste con el hotkey para grabar igual)")
    if overlay:
        overlay.show_loading_model()


def _should_force_record() -> bool:
    """True si el usuario ya recibio el aviso de 'modelo cargando' hace poco:
    la segunda pulsacion graba igual y la transcripcion espera al modelo."""
    return bool(_model_warned_at) and (time.time() - _model_warned_at) <= FORCE_RECORD_WINDOW


def _make_listener():
    """Crea (sin arrancar) un listener de teclado nuevo. Aislado para poder
    inyectarlo en los tests."""
    return keyboard.Listener(on_press=on_press, on_release=on_release)


def _listener_is_alive(listener) -> bool:
    if listener is None:
        return False
    return bool(getattr(listener, "running", False))


def _verify_listener(timeout: float = 1.5) -> bool:
    """Confirma que el listener actual de verdad recibe eventos, en vez de
    confiar en que el hook siga activo.

    `listener.running` (lo que usa `_listener_is_alive`) solo dice si el
    thread de pynput sigue vivo: se pone en True al arrancar y pynput nunca lo
    limpia solo. Windows, en cambio, puede soltar el low-level keyboard hook
    por su cuenta (si un callback tarda mas que LowLevelHooksTimeout, o en
    ciertos cambios de sesion/escritorio) sin que el thread se entere - y en
    ese estado `running` sigue en True aunque el hotkey ya no responda a nada.

    Esta funcion inyecta F24 (una tecla que ninguna app ni combo de Plainspoken usa)
    y confirma que on_press/on_release realmente se disparan. Nunca lanza: un
    fallo de inyeccion se reporta como "no verificado", no como excepcion.
    """
    global _last_key_event_ts
    if not _listener_is_alive(_listener):
        return False

    def _probe_once() -> bool:
        baseline = _last_key_event_ts
        try:
            controller = keyboard.Controller()
            controller.press(keyboard.Key.f24)
            controller.release(keyboard.Key.f24)
        except Exception as e:
            print(f"[Plainspoken] Verificacion del listener: no se pudo inyectar la tecla de prueba: {e}")
            return False
        deadline = time.time() + timeout
        while time.time() < deadline:
            if _last_key_event_ts > baseline:
                return True
            time.sleep(0.05)
        return False

    if _probe_once():
        return True
    time.sleep(0.3)
    if _probe_once():
        return True
    # Ambas sondas fallaron. Si igual estan llegando eventos reales de teclado
    # (el usuario tecleo hace <5s), el hook esta vivo: lo que fallo fue el
    # SendInput de la tecla de prueba, tipico cuando el foreground es una
    # ventana elevada o la sesion esta bloqueada.
    if _last_key_event_ts and (time.time() - _last_key_event_ts) < 5.0:
        print("[Plainspoken] Verificacion del listener: la tecla de prueba no se "
              "confirmo pero SI llegan eventos reales - lo trato como vivo")
        return True
    return False


# Segundos que el proceso viejo espera antes de salir, para darle al hijo
# tiempo de arrancar (y verificar que no murio al toque). Constante para que
# los tests lo bajen.
_RESTART_GRACE_SECONDS = 2.0


def _session_is_interactive() -> bool:
    """False si no hay ninguna ventana con foco (pantalla bloqueada,
    screensaver activo, UAC, cambio de sesion) - un estado normal en el que la
    sonda F24 de _verify_listener no puede funcionar (Windows aisla el
    desktop seguro a proposito), no un hook muerto. Cualquier ventana con
    foco - incluso una que no sea de Plainspoken - ya cuenta como interactiva; solo
    un foreground window nulo (0) dice "no hay sesion interactiva"."""
    if sys.platform != "win32":
        return True
    import ctypes
    try:
        return bool(ctypes.windll.user32.GetForegroundWindow())
    except Exception:
        return True  # no bloquear el flujo normal si el check falla


def _restart_flow_process(reason: str, force: bool = False) -> bool:
    """Ultimo recurso: recrear el Listener de pynput en el mismo proceso NO
    revive un hook low-level que Windows ya mato (confirmado en los logs de
    ago 2026). Relanza `pythonw run.py` como proceso nuevo y sale.
    Guardas, en orden: config, nunca durante una grabacion, sesion interactiva,
    y 1 por hora - todas salteables con `force` (boton manual del tray, el
    usuario sabe lo que hace) salvo la de grabacion en curso."""
    global _last_auto_restart_at, _auto_restarts
    if not force and not config.get("dictation_auto_restart_enabled"):
        return False
    if recording or hands_free_active or brain_note_active or private_active or recorder.is_recording():
        print("[Plainspoken] Auto-restart pospuesto: hay una grabacion en curso")
        return False
    if not force and not _session_is_interactive():
        print("[Plainspoken] Auto-restart bloqueado: la sesion no es interactiva "
              "(pantalla bloqueada / screensaver / UAC) - probable falso "
              "negativo de la sonda F24, no un hook muerto")
        return False
    if not force and _last_auto_restart_at and (time.time() - _last_auto_restart_at) < 3600:
        print("[Plainspoken] Auto-restart bloqueado: ya se reinicio hace menos de 1h")
        return False

    _last_auto_restart_at = time.time()
    _auto_restarts += 1
    print(f"[Plainspoken] AUTO-RESTART del proceso: {reason}")
    _beep()

    try:
        import subprocess
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if not os.path.exists(pythonw):
            pythonw = sys.executable
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        env = os.environ.copy()
        env["FLOW_RESTART"] = "1"
        proc = subprocess.Popen(
            [pythonw, os.path.join(repo_root, "run.py")],
            cwd=repo_root, env=env, creationflags=flags, close_fds=True,
        )
    except Exception as e:
        print(f"[Plainspoken] Auto-restart: no se pudo lanzar el proceso nuevo: {e}")
        return False

    def _bye():
        time.sleep(_RESTART_GRACE_SECONDS)
        # run.py:main() puede tener imports rotos que pasan pytest y revientan
        # al arrancar de verdad (ver MEMORY.md). Si el hijo ya murio, NO salir:
        # dejar vivo el proceso viejo es mejor que quedarse sin Plainspoken.
        try:
            dead = proc.poll() is not None
        except Exception:
            dead = False
        if dead:
            print("[Plainspoken] AUTO-RESTART abortado: el proceso nuevo murio al arrancar")
            _beep()
            return
        # Si arranco una grabacion durante la ventana de 2s, no matarla.
        if recording or hands_free_active or brain_note_active or private_active or recorder.is_recording():
            print("[Plainspoken] AUTO-RESTART abortado: hay una grabacion en curso")
            return
        os._exit(0)

    threading.Thread(target=_bye, daemon=True).start()
    return True


def reset_dictation(reason: str = "la UI", allow_restart_escalation: bool = False) -> dict:
    """Reinicia el subsistema de dictado sin cerrar Plainspoken.

    Recrea el listener de teclado, limpia el estado pegado de una grabacion
    colgada y vuelve a pedir el modelo de Whisper. Es lo que antes solo se
    conseguia cerrando la app desde el tray y volviendo a abrirla.

    `reason` solo cambia el texto del log: sirve para distinguir un reset que
    pidio el usuario desde Settings de uno que disparo el watchdog solo.

    `allow_restart_escalation` solo lo pasa el watchdog (no atendido): si la
    verificacion del listener falla despues de recrearlo, escala a un reinicio
    completo del proceso. Los resets que pide el usuario (boton de Settings,
    item del tray) lo dejan en False: un falso negativo de la sonda F24 no
    debe matarle Plainspoken al usuario. Para ese caso el status devuelto trae
    `restart_recommended` para que la UI le sugiera "Reiniciar Plainspoken".
    """
    global _listener, _listener_started_at, _model_warned_at
    global recording, hands_free_active, brain_note_active, private_active
    global _hf_triggered, _brain_triggered, _private_triggered, _ptt_start_timer
    global _prepared_stream, _record_gen

    print(f"[Plainspoken] Reset de dictado solicitado desde {reason}")

    # Invalidar cualquier _on_audio_stall en vuelo de la grabacion que este
    # reset esta por descartar: _audio_watchdog.stop() (via stop_recording, mas
    # abajo) es fire-and-forget y no hace join, asi que un callback que ya paso
    # su propio chequeo de generacion podria seguir corriendo y pisar el estado
    # que este reset esta por dejar limpio.
    _record_gen += 1

    # 1. Cortar cualquier grabacion colgada: si `recording` queda en True, el
    #    guard de on_press bloquea todo dictado posterior.
    was_recording = recording
    if was_recording:
        try:
            stop_recording()
        except Exception as e:
            print(f"[Plainspoken] Reset: fallo al detener la grabacion colgada: {e}")
    _cancel_rt_session()
    recording = False
    hands_free_active = False
    brain_note_active = False
    private_active = False
    _hf_triggered = False
    _brain_triggered = False
    _private_triggered = False
    _model_warned_at = 0.0
    global _cancel_latch
    _cancel_latch = False

    if _ptt_start_timer is not None:
        try:
            _ptt_start_timer.cancel()
        except Exception:
            pass
        _ptt_start_timer = None

    keys_pressed.clear()

    # 2. Soltar el stream preparado: puede apuntar a un device que ya no existe.
    if _prepared_stream is not None:
        try:
            _prepared_stream.close()
        except Exception:
            pass
        _prepared_stream = None

    # 3. Recrear el listener. Un hook ya muerto puede reventar al pararlo, y
    #    eso no debe impedir que se cree el nuevo.
    old = _listener
    if old is not None:
        try:
            old.stop()
        except Exception as e:
            print(f"[Plainspoken] Reset: el listener viejo no se pudo detener ({e}), sigo igual")
        # join() best-effort: sin esto, si el thread viejo queda trabado, su
        # hook puede seguir instalado a la vez que el nuevo (dos listeners
        # compitiendo por los mismos eventos). No es fatal si no termina a
        # tiempo - solo significa que no pudimos confirmar que se libero.
        try:
            old.join(timeout=1.0)
            if old.is_alive():
                print("[Plainspoken] Reset: el thread del listener viejo no termino a tiempo, sigo igual")
        except Exception:
            pass

    listener_error = None
    try:
        _listener = _make_listener()
        _listener.start()
        _listener_started_at = time.time()
        print("[Plainspoken] Listener de teclado recreado")
    except Exception as e:
        listener_error = str(e)
        _listener = None
        print(f"[Plainspoken] Reset: no se pudo crear el listener: {e}")

    # 3b. Confirmar que el listener nuevo de verdad recibe eventos, no solo
    #     que su thread sigue vivo (ver _verify_listener). Es la unica forma
    #     de que este boton diga la verdad en vez de mostrar verde siempre.
    global _listener_verified, _listener_verified_at
    if listener_error is None:
        _listener_verified = _verify_listener()
        _listener_verified_at = time.time()
        print(f"[Plainspoken] Verificacion del listener: "
              f"{'OK, recibe eventos' if _listener_verified else 'NO responde a la tecla de prueba'}")
    else:
        _listener_verified = False
        _listener_verified_at = time.time()

    # 4. Volver a dejar el modelo caliente y el stream de mic preparado.
    whisper_service.ensure_model_async()
    threading.Thread(target=_prepare_stream, daemon=True).start()

    # Si el listener se recreo sin error pero la verificacion activa dice que
    # NO responde, recrearlo de nuevo no ayuda: escalar a reinicio del proceso.
    restart_recommended = listener_error is None and not _listener_verified
    if allow_restart_escalation and restart_recommended:
        _restart_flow_process("reset_dictation no pudo verificar el listener")

    status = dictation_status()
    status["was_recording"] = was_recording
    status["listener_error"] = listener_error
    status["restart_recommended"] = restart_recommended
    return status


def start_idle_unload_thread():
    """Descarga el modelo tras N minutos sin usarlo, para devolver GPU/RAM.

    Opt-in: `whisper_idle_unload_minutes` = 0 (default) lo deja apagado. Es
    seguro porque cualquier pulsacion posterior dispara ensure_model_async()
    y, si insistis, graba igual mientras el modelo vuelve.
    """
    def _run():
        while True:
            time.sleep(60)
            try:
                minutes = float(config.get("whisper_idle_unload_minutes") or 0)
            except (TypeError, ValueError):
                minutes = 0
            if minutes <= 0:
                continue
            if recording or _asr_lock.locked():
                continue
            state = whisper_service.get_state()
            if not state["ready"]:
                continue
            idle = state["idle_seconds"]
            if idle is not None and idle >= minutes * 60:
                whisper_service.unload_model()

    threading.Thread(target=_run, daemon=True).start()


def _check_dictation_state_sane() -> str:
    """Detecta y arregla estado interno corrupto que deja el PTT muerto sin que
    el hook este caido: un _ptt_start_timer pegado (el guard '_ptt_start_timer
    is None' queda False para siempre), keys_pressed con teclas fantasma
    (is_hotkey_active() nunca vuelve True), o recording=True sin stream. No
    inyecta nada ni llama a _verify_listener; corre en cada tick del watchdog.
    Devuelve "state_fixed" si toco algo, si no "ok".
    """
    global _ptt_start_timer, recording
    global hands_free_active, brain_note_active, private_active, _mode_flag_set_at
    fixed = []

    got = lock.acquire(timeout=2.0)
    if not got:
        # Un callback del hook lleva >2s con el lock tomado: es justo el tipo de
        # fallo que esta funcion existe para detectar. No se puede corregir
        # estado sin el lock; se avisa y se sigue (el caller cae a la sonda).
        print("[Watchdog] lock ocupado >2s")
        return "lock_busy"
    try:
        if _ptt_start_timer is not None:
            stuck = (not _ptt_start_timer.is_alive()) or (
                _ptt_timer_started_at and time.time() - _ptt_timer_started_at > 5.0
            )
            if stuck:
                try:
                    _ptt_start_timer.cancel()
                except Exception:
                    pass
                _ptt_start_timer = None
                fixed.append("ptt_timer")

        if keys_pressed and _last_key_event_ts and (
            time.time() - _last_key_event_ts > 60.0
        ):
            stale = ", ".join(sorted(str(k) for k in keys_pressed))
            keys_pressed.clear()
            # Que tecla quedo pegada dice de donde vino (Win+L, UAC, Alt+Tab
            # a una ventana elevada): sin esto el log solo cuenta cuantas veces.
            fixed.append(f"phantom_keys[{stale}]")
    finally:
        lock.release()

    # Solo si la grabacion lleva un rato "viva" sin stream: asi no se pisa un
    # start_recording en curso (pone recording=True antes de asignar stream).
    # Durante un swap de mic el global `stream` queda transitoriamente en None
    # y eso NO es un huerfano: se salta la correccion mientras hubo swaps.
    if (recording and stream is None and _record_started_at
            and _swaps_this_recording == 0
            and time.time() - _record_started_at > 10.0):
        recording = False
        fixed.append("orphan_recording")

    # Un modo (privado/manos libres/nota de brain) se prende ANTES de que el
    # thread de start_recording ponga recording=True, y si ese thread aborta
    # temprano (mic no disponible) nadie lo apaga: queda pegado en True para
    # siempre y bloquea _start_ptt_delayed, que exige los 4 flags en False.
    # Margen de 10s, pero medido desde _mode_flag_set_at (cuando on_press
    # prendio el flag), NO desde _record_started_at (cuando arranco la ULTIMA
    # grabacion, que puede ser de minutos atras si el thread de
    # start_recording todavia no corrio para esta). Usar _record_started_at
    # aca corria el riesgo real de apagar un modo (ej. private_active) que
    # recien se esta prendiendo, dejando el routing de on_release creer que
    # no es privado y pegar/guardar/procesar audio dictado en modo privado.
    if (not recording and (hands_free_active or brain_note_active or private_active)
            and (_mode_flag_set_at == 0.0 or time.time() - _mode_flag_set_at > 10.0)):
        hands_free_active = False
        brain_note_active = False
        private_active = False
        fixed.append("orphan_mode_flags")

    if fixed:
        print(f"[Watchdog] Estado de dictado corregido: {', '.join(fixed)}")
        return "state_fixed"
    return "ok"


def _watchdog_tick() -> str:
    """Una pasada del watchdog del listener. Devuelve que hizo (para el log y
    los tests). Nunca lanza.

    Motivo: Windows puede soltar el low-level keyboard hook por su cuenta y
    dejar el dictado muerto EN SILENCIO - `listener.running` sigue en True y
    no hay ninguna excepcion. Verificado en la maquina del usuario el
    2026-08-15: a las 03:03 un reinicio de Windows Update hizo que pythonw.exe
    vetara el apagado, el sistema entro y salio de suspension en 6 segundos, y
    desde ese momento no volvio a registrarse un solo dictado hasta que el
    proceso se reinicio 41 minutos despues.
    """
    global _watchdog_last_check_at, _watchdog_recoveries
    global _listener_verified, _listener_verified_at
    _watchdog_last_check_at = time.time()

    # Corre ANTES del early-return de abajo (Important I2): si algun mode flag
    # queda pegado en True por un huerfano real (start_recording aborto
    # temprano, ej. mic no disponible), el early-return de "hay una grabacion
    # en curso" salia SIEMPRE en esta rama y el repair de abajo nunca se
    # alcanzaba - el flag quedaba pegado para siempre y de paso tapaba el
    # resto del watchdog (nunca se detectaba un hook caido mientras tanto).
    # Es seguro llamarlo primero: _check_dictation_state_sane() ya tiene sus
    # propios guards internos (_mode_flag_set_at/_record_started_at con
    # margen de 10s, _swaps_this_recording == 0) para no tocar una grabacion
    # legitima que recien empezo.
    _sane = _check_dictation_state_sane()
    if _sane == "state_fixed":
        return "state_fixed"
    if _sane == "lock_busy":
        print("[Watchdog] estado no verificable (lock ocupado); sigo a la sonda")

    # Durante una grabacion de verdad (no huerfana - eso ya lo filtro el check
    # de arriba) el hook esta vivo por definicion, e inyectar una tecla ahi
    # puede romper el combo que el usuario mantiene.
    if recording or hands_free_active or brain_note_active or private_active:
        return "skipped_recording"

    if not _listener_is_alive(_listener):
        _watchdog_recoveries += 1
        print("[Watchdog] El listener no esta vivo - recreando el dictado")
        reset_dictation(reason="el watchdog (listener caido)", allow_restart_escalation=True)
        return "recovered"

    # Si el usuario tecleo hace poco, el hook responde y no hace falta
    # inyectar nada. Asi el F24 solo se inyecta en ratos de inactividad.
    forced = (
        not _listener_verified_at
        or (time.time() - _listener_verified_at) > WATCHDOG_FORCED_PROBE_INTERVAL
    )
    recent = bool(_last_key_event_ts) and (time.time() - _last_key_event_ts) < WATCHDOG_RECENT_KEY_WINDOW
    if recent and not forced:
        return "skipped_recent_activity"

    if _verify_listener():
        _listener_verified = True
        _listener_verified_at = time.time()
        return "ok"

    _watchdog_recoveries += 1
    print("[Watchdog] El hook de teclado dejo de recibir eventos - recreando el dictado")
    reset_dictation(reason="el watchdog (hook sordo)", allow_restart_escalation=True)
    return "recovered"


def start_listener_watchdog_thread():
    """Vigila que el hotkey siga respondiendo y lo recupera solo.

    Cada `dictation_watchdog_interval_seconds` corre `_watchdog_tick()`, que
    solo inyecta la tecla de prueba cuando hay inactividad real (ver
    WATCHDOG_RECENT_KEY_WINDOW). Encendido por default: sin esto, la unica
    salida a un hook muerto era que el usuario lo notara y apretara "Reiniciar
    dictado" o reiniciara la PC.
    """
    def _run():
        while True:
            try:
                interval = float(config.get("dictation_watchdog_interval_seconds") or 120)
            except (TypeError, ValueError):
                interval = 120
            time.sleep(max(30.0, interval))
            if not config.get("dictation_watchdog_enabled"):
                continue
            try:
                _watchdog_tick()
            except Exception as e:
                # Un watchdog que se cae por una excepcion es peor que no
                # tenerlo: deja de vigilar justo cuando mas hace falta.
                print(f"[Watchdog] Error en la verificacion (ignorado): {e}")

    threading.Thread(target=_run, daemon=True).start()


def dictation_status() -> dict:
    """Estado del dictado para el panel 'Estado del sistema'.

    `listener_alive` es optimista (solo mira el thread de pynput, ver
    `_verify_listener`); no se re-verifica en cada poll porque eso significaria
    inyectar una tecla cada pocos segundos. `listener_verified`/`_at` reflejan
    la ultima vez que alguien pidio `POST /api/dictation/reset` y de verdad se
    confirmo que el hook responde - None si todavia no paso en este proceso.
    """
    return {
        "listener_alive": _listener_is_alive(_listener),
        "listener_uptime_seconds": (
            round(time.time() - _listener_started_at, 1) if _listener_started_at else None
        ),
        "seconds_since_last_key": (
            round(time.time() - _last_key_event_ts, 1) if _last_key_event_ts else None
        ),
        "listener_verified": _listener_verified,
        "listener_verified_seconds_ago": (
            round(time.time() - _listener_verified_at, 1) if _listener_verified_at else None
        ),
        "watchdog_enabled": bool(config.get("dictation_watchdog_enabled")),
        "watchdog_last_check_seconds_ago": (
            round(time.time() - _watchdog_last_check_at, 1) if _watchdog_last_check_at else None
        ),
        "watchdog_recoveries": _watchdog_recoveries,
        "auto_restarts": _auto_restarts,
        "last_auto_restart_seconds_ago": (
            round(time.time() - _last_auto_restart_at, 1) if _last_auto_restart_at else None
        ),
        "recording": recording,
        "hands_free_active": hands_free_active,
        "hotkey": config.get("hotkey"),
        "whisper": whisper_service.get_state(),
    }


def _start_ptt_delayed():
    """Called 80 ms after PTT combo activates. Aborts if an extension combo fired."""
    global _ptt_start_timer, _start_in_flight
    # Marcar "arranque en vuelo" ANTES de soltar el timer: sin esto hay una
    # ventana en la que Esc no ve nada activo y el arranque sigue.
    _start_in_flight = True
    _ptt_start_timer = None
    launched = False
    try:
        launched = _start_ptt_delayed_inner()
    finally:
        if not launched:
            _start_in_flight = False


def _start_ptt_delayed_inner() -> bool:
    if _check_dictation_state_sane() == "state_fixed":
        if overlay:
            try:
                overlay.show_result("Dictado se recupero, volve a intentar")
            except Exception:
                pass
        return False
    with lock:
        if recording or hands_free_active or brain_note_active or private_active:
            return False
        if _cancel_latch:
            return False  # Esc con la tecla de dictado aun apretada
        if not is_hotkey_active():
            return False
        hf = config.get("hands_free_hotkey")
        bn = config.get("brain_note_hotkey")
        pv = config.get("private_hotkey")
        if is_combo_active(hf) or is_combo_active(bn) or is_combo_active(pv):
            return False
        if not whisper_service.is_model_ready():
            # Primera pulsacion: avisar y pedir la carga. Si el usuario insiste
            # dentro de la ventana, grabamos igual (el mic no necesita a
            # Whisper; solo la transcripcion final lo espera).
            if not _should_force_record():
                _warn_model_not_ready()
                return False
            print("[Plainspoken] Grabando sin modelo listo: la transcripcion esperara a Whisper")
            whisper_service.ensure_model_async()
        threading.Thread(target=media_control.pause_playing, daemon=True).start()
        threading.Thread(target=start_recording, kwargs={"expected_gen": _record_gen},
                         daemon=True).start()
        return True


# ---------------------------------------------------------------------------
# Audio recording
# ---------------------------------------------------------------------------
def audio_callback(indata, frames, time_info, status):
    global _rec_samples, _max_stop_fired
    if status:
        print(f"[Plainspoken] audio_callback status: {status}")
    if recording:
        audio_frames.append(indata.copy())
        fa = _first_audio
        if fa is not None:
            fa[1].set()   # solo marca: el overlay lo muestra otro thread
        rt = _rt_session
        if rt is not None:
            rt.feed(indata)   # solo encola, nunca bloquea el callback de PortAudio
        wd = _audio_watchdog
        if wd is not None:
            wd.note_frames(frames)
        _rec_samples += frames
        if _rec_samples >= _max_samples and not _max_stop_fired:
            _max_stop_fired = True
            # Nada pesado en el callback de PortAudio: el corte va en un thread.
            threading.Thread(target=_auto_stop_max, args=(_record_gen,), daemon=True).start()


def _auto_stop_max(my_gen: int) -> None:
    """Corta una grabacion que paso dictation_max_seconds y la procesa normal
    (mismo ruteo que soltar la tecla: PTT, manos libres, nota o privado)."""
    global hands_free_active, brain_note_active, private_active, _max_len_latch
    with lock:
        if not recording or _record_gen != my_gen:
            return
        if private_active:
            kind = "pv"
        elif brain_note_active:
            kind = "bn"
        elif hands_free_active:
            kind = "hf"
        else:
            kind = "ptt"
        print(f"[Plainspoken] Dictado supero el tope de {_max_samples // SAMPLE_RATE}s "
              f"(dictation_max_seconds): se corta y se procesa")
        hands_free_active = False
        brain_note_active = False
        private_active = False
        _max_len_latch = True
        _cancel_ptt_timer()
        _schedule_stop(kind)


def _schedule_stop(kind: str) -> None:
    """Parada de grabacion para llamar DESDE EL HOOK (bajo `lock`): solo baja
    `recording` y encola el trabajo pesado (cerrar PortAudio, codificar el WAV,
    transcribir) en un thread. Windows desconecta los hooks de teclado cuyo
    callback tarda (LowLevelHooksTimeout); antes on_release hacia todo eso
    inline. `kind`: ptt | hf | bn | pv | cancel (Esc: se descarta el audio)."""
    global recording, _pending_stops
    recording = False
    gen = _active_gen  # la grabacion que se esta parando (dueña de stream/rt)
    # Stream y frames de ESTA grabacion: el worker cierra estos objetos y no
    # los globales, que una grabacion nueva ya pudo reemplazar.
    owned = (stream, audio_frames)
    with _pending_stops_lock:
        _pending_stops += 1
        _no_pending_stop.clear()
    threading.Thread(target=_stop_worker, args=(kind, gen, owned), daemon=True,
                     name="stop-recording").start()


def _stop_worker(kind: str, gen: int | None = None, owned: tuple | None = None) -> None:
    global _pending_stops
    audio_bytes = None
    if gen is not None and gen in _cancelled_gens:
        _cancelled_gens.discard(gen)
        kind = "cancel"  # Esc gano aunque la parada la haya agendado un release
    # Una parada vieja (otra grabacion ya publico su stream/sesion) no toca
    # nada: esos recursos son de la grabacion nueva.
    with lock:
        mine = gen is None or gen == _active_gen
        # Se toma la sesion ANTES de marcar la parada como terminada: la
        # grabacion siguiente espera a _no_pending_stop y no puede pisarla.
        rt = _detach_rt_session() if mine else None
    if rt is not None and kind != "cancel":
        rt.mark_released()
    try:
        if mine:
            audio_bytes = stop_recording(owned=owned) if owned is not None else stop_recording()
        else:
            print("[Plainspoken] Parada vieja ignorada: ya hay otra grabacion")
    except Exception as e:
        print(f"[Plainspoken] Error al detener la grabacion: {e}")
    finally:
        with _pending_stops_lock:
            _pending_stops = max(0, _pending_stops - 1)
            if _pending_stops == 0:
                _no_pending_stop.set()
    threading.Thread(target=media_control.resume_paused, daemon=True).start()
    if kind == "cancel":
        # Esc: sin overlay de procesamiento, sin transcripcion y sin contar
        # como "pulsacion perdida". El audio se descarta.
        if rt is not None:
            rt.cancel()
        audio_bytes = None
        print("[Plainspoken] Dictado cancelado (Esc): audio descartado")
        if overlay:
            overlay.hide()
        return
    if not mine:
        return
    if kind == "ptt":
        print("[Plainspoken] Recording stopped")
    if overlay:
        overlay.show_processing()
    if audio_bytes:
        if kind == "ptt":
            _note_successful_ptt()
        target = {"pv": process_audio_private, "bn": process_audio_brain_note}.get(kind, process_audio)
        if rt is not None and kind != "pv":
            target(audio_bytes, rt=rt)
        else:
            if rt is not None:
                rt.cancel()
            target(audio_bytes)
    else:
        if rt is not None:
            rt.cancel()
        if kind == "ptt":
            print("[Plainspoken] No audio captured")
            _note_dropped_ptt()
        if overlay:
            overlay.hide()


def _detach_rt_session() -> RealtimeSession | None:
    global _rt_session
    rt, _rt_session = _rt_session, None
    return rt


def _cancel_rt_session() -> None:
    rt = _detach_rt_session()
    if rt is not None:
        rt.cancel()


def _maybe_start_rt_session(private: bool) -> RealtimeSession | None:
    """Arranca la sesion de streaming si el proveedor esta activo. Nunca en modo
    privado (privado = solo modelo local) y nunca lanza ni bloquea."""
    try:
        if private or private_active:
            return None
        if config.get("dictation_stt_provider") != "elevenlabs_realtime":
            return None
        key = config.get("elevenlabs_api_key")
        if not key:
            return None
        sess = RealtimeSession(
            api_key=key,
            model=config.get("elevenlabs_realtime_model") or "scribe_v2_realtime",
            max_seconds=_max_samples / SAMPLE_RATE,
            language=_realtime_language(),
        )
        sess.start()
        return sess
    except Exception as e:
        print(f"[Plainspoken] No se pudo iniciar el STT en streaming: {type(e).__name__}")
        return None


def _wav_seconds(audio_bytes: bytes) -> float:
    return max(0.0, (len(audio_bytes) - 44) / 2.0 / SAMPLE_RATE)


def _rt_final_text(rt: RealtimeSession, wav_path: str, duration: float) -> str | None:
    """Texto final del streaming, "" si no hubo voz, o None para caer al STT
    normal (Groq y luego local) sobre el WAV grabado. Camino con el filtro por
    volumen (vad_enabled=false o Silero no disponible)."""
    try:
        voiced = hallucination.voiced_seconds_wav(wav_path)
        if voiced is not None and voiced < hallucination.MIN_VOICED_SECONDS:
            rt.cancel()
            return ""
        text = rt.finish(_rt_finish_timeout())
        if text is None:
            print(f"[Plainspoken] STT streaming sin resultado ({rt.error or 'timeout/vacio'}): "
                  "se usa el STT normal")
            return None
        return hallucination.strip_known(text, duration, voiced)
    except Exception as e:
        print(f"[Plainspoken] STT streaming fallo: {type(e).__name__}")
        return None


def _rt_finish_timeout() -> float:
    try:
        return float(config.get("elevenlabs_finish_timeout_seconds") or 2.0)
    except (TypeError, ValueError):
        return 2.0


# Presupuesto para esperar al detector de voz DESPUES de que ElevenLabs ya
# confirmo (el detector arranca a la vez que rt.finish(), que tarda 0.2-0.5 s).
# Medido 16-dic-2026 en CPU: 60 s de audio = ~170 ms en caliente, 10 s = ~25 ms
# (carga del modelo ~0.5 s, se hace al arrancar con vad.warmup()). Si no
# termino a tiempo se usa el filtro por volumen: el pegado nunca espera mas.
VAD_JOIN_TIMEOUT = 0.15


def _rt_final_text_vad(rt: RealtimeSession, wav_path: str, audio_bytes: bytes,
                       duration: float):
    """Como _rt_final_text pero con Silero. (texto | "" | None, VadResult | None).
    El detector corre EN PARALELO a rt.finish(): nunca retrasa la confirmacion
    del streaming; solo decide despues si el texto se descarta por no haber voz."""
    box: dict = {}

    def _run_vad():
        box["r"] = vad.analyze_wav_bytes(audio_bytes)

    th = threading.Thread(target=_run_vad, daemon=True, name="vad-dictado")
    th.start()
    try:
        text = rt.finish(_rt_finish_timeout())
    except Exception as e:
        print(f"[Plainspoken] STT streaming fallo: {type(e).__name__}")
        text = None
    th.join(VAD_JOIN_TIMEOUT)
    res = box.get("r")
    try:
        if res is None:
            # Silero no disponible, fallo o tardo: filtro por volumen.
            voiced = hallucination.voiced_seconds_wav(wav_path)
            if voiced is not None and voiced < hallucination.MIN_VOICED_SECONDS:
                return "", None
        else:
            voiced = res.speech_seconds
            print(f"[VAD] voz={res.speech_seconds:.2f}s de {res.duration:.1f}s "
                  f"({res.elapsed * 1000:.0f} ms)")
            if not res.has_speech:
                print("[VAD] Sin voz: se descarta el texto del streaming")
                return "", res
        if text is None:
            print(f"[Plainspoken] STT streaming sin resultado ({rt.error or 'timeout/vacio'}): "
                  "se usa el STT normal")
            return None, res
        return hallucination.strip_known(
            text, duration, voiced,
            speech_confirmed=res is not None and res.has_speech), res
    except Exception as e:
        print(f"[Plainspoken] STT streaming fallo: {type(e).__name__}")
        return None, res


def _transcribe_dictation(wav_path: str, audio_bytes: bytes, rt: RealtimeSession | None):
    """(texto, duracion, ruta). Primero el streaming si hay sesion; si no da
    texto, el camino de siempre (Groq y luego local) sobre el WAV.

    Detector de voz (vad_enabled): sin voz no se transcribe nada; con voz y
    Groq se le manda el WAV sin el silencio largo. Al Whisper local se le
    manda completo (ya filtra con vad_filter)."""
    dur = _wav_seconds(audio_bytes)
    use_vad = vad.is_enabled()
    vad_res = None
    if rt is not None:
        if use_vad:
            text, vad_res = _rt_final_text_vad(rt, wav_path, audio_bytes, dur)
        else:
            text = _rt_final_text(rt, wav_path, dur)
        if text is not None:
            return strip_spurious_quotes(text), dur, "elevenlabs-rt"
    elif use_vad:
        vad_res = vad.analyze_wav_bytes(audio_bytes)
        if vad_res is not None:
            print(f"[VAD] voz={vad_res.speech_seconds:.2f}s de {vad_res.duration:.1f}s "
                  f"({vad_res.elapsed * 1000:.0f} ms)")
    if vad_res is not None and not vad_res.has_speech:
        print("[VAD] Sin voz: no se transcribe")
        return "", dur, "vad"

    stt_wav = wav_path
    trimmed_path = None
    if vad_res is not None and config.get("stt_provider") == "groq":
        trimmed = vad.trim_wav_bytes(audio_bytes, vad_res)
        if trimmed:
            try:
                t = tempfile.NamedTemporaryFile(suffix=".vad.wav", delete=False)
                t.write(trimmed)
                t.close()
                trimmed_path = stt_wav = t.name
                print(f"[VAD] Recorte antes de Groq: {dur:.1f}s -> {_wav_seconds(trimmed):.1f}s")
            except Exception as e:
                print(f"[VAD] No se pudo escribir el WAV recortado ({type(e).__name__})")
                stt_wav = wav_path
    try:
        with _asr_lock:
            with whisper_service.dictation_context() as info:
                text, duration = whisper_service.transcribe_audio(stt_wav, _dictation_language())
    finally:
        if trimmed_path:
            try:
                os.unlink(trimmed_path)
            except OSError:
                pass
    if trimmed_path:
        duration = dur  # el Inbox guarda lo que de verdad duro el dictado
    return text, duration, info.get("path")


def _beep():
    """Beep de error de Windows. No-op fuera de Windows o si winsound falta."""
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONHAND)
    except Exception:
        pass


def _swap_recording_device(my_gen: int | None = None) -> bool:
    """Cierra el stream muerto y abre uno nuevo sobre el mic de reemplazo.
    Reasigna el global `stream` y conserva `audio_frames`. Devuelve True si
    quedo un stream nuevo andando.

    `my_gen` es la generacion de la grabacion que pidio el swap: si cambia a
    mitad (el usuario solto el PTT o arranco otra grabacion) se aborta antes de
    tocar el global `stream`, para no instalar un stream vivo en una grabacion
    que ya termino ni tumbar una grabacion fresca."""
    global stream, _current_mic_name
    # (la sesion de streaming `_rt_session` NO se toca aqui: el callback es el
    # mismo y sigue alimentandola con el stream nuevo.)
    # El dispositivo que esta grabando, no el default del sistema: si el mic
    # muerto no era el default (headset USB/BT en selective suspend con Realtek
    # de default) `dead_name` seria erroneo y _pick_replacement_mic podria
    # devolver el mismo dispositivo trabado.
    dead_name = _current_mic_name
    if dead_name is None:
        try:
            if stream is not None:
                dead_name = sd.query_devices(kind="input").get("name")
        except Exception:
            pass
    # Desconectar el stream muerto del global bajo lock, re-chequeando la
    # generacion en el mismo lock: si cambio mientras tanto (otra grabacion ya
    # instalo un stream nuevo), este cierre NO debe pisarlo. El cierre en si
    # (bloqueante) queda fuera del lock.
    with lock:
        if my_gen is not None and (_record_gen != my_gen or not recording):
            return False  # la grabacion que pidio el swap ya no es la actual
        dead_stream, stream = stream, None
    try:
        if dead_stream is not None:
            dead_stream.stop()
            dead_stream.close()
    except Exception:
        pass

    sel = _pick_replacement_mic(dead_name)
    if sel is None:
        print("[Plainspoken] No hay microfono de reemplazo disponible")
        return False
    try:
        new_stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=CHANNELS, dtype=DTYPE,
            callback=audio_callback, blocksize=1024, device=sel,
        )
        new_stream.start()
    except Exception as e:
        print(f"[Plainspoken] No se pudo abrir el microfono de reemplazo: {e}")
        return False
    try:
        name = sd.query_devices(sel).get("name", "otro microfono")
    except Exception:
        name = "otro microfono"
    # La grabacion pudo terminar mientras se abria el stream (segundos sobre un
    # dispositivo trabado): no pisar el global `stream` de otra grabacion.
    with lock:
        if my_gen is not None and (_record_gen != my_gen or not recording):
            try:
                new_stream.stop()
                new_stream.close()
            except Exception:
                pass
            print("[Plainspoken] Swap de mic descartado: la grabacion ya no es la misma")
            return False
        stream = new_stream
        _current_mic_name = name
    print(f"[Plainspoken] Microfono cambiado a: {name}")
    if overlay:
        try:
            overlay.show_partial(f"Mic cambiado a {name}")
        except Exception:
            pass
    return True


def _fail_recording(reason: str, my_gen: int | None = None) -> None:
    """Corta la grabacion limpio cuando el mic no se pudo recuperar: para el
    watchdog, beep, overlay rojo, guarda el audio capturado a
    recordings/dictation-<ts>.wav, deja una fila en el Inbox
    (source=dictation_error) y entrega igual lo que haya a process_audio.

    `my_gen`: si la generacion cambio, una grabacion mas nueva ya es duena del
    estado; se sale sin tocar nada."""
    global recording, _audio_watchdog, stream, _current_mic_name
    global hands_free_active, brain_note_active, private_active
    global _swaps_this_recording, audio_frames
    with lock:
        if my_gen is not None and _record_gen != my_gen:
            return
        if not recording:
            return  # ya se corto: idempotente
        recording = False
        # Capturar el modo activo ANTES de resetear los flags, para rutear bien.
        was_private = private_active
        was_brain_note = brain_note_active
        hands_free_active = False
        brain_note_active = False
        private_active = False
        _swaps_this_recording = 0

        # Desconectar el stream de captura vivo del global bajo lock: en la
        # ruta de rendicion y en la de excepcion nadie mas lo para y quedaria
        # corriendo hasta el GC. El cierre (bloqueante) queda fuera del lock -
        # si el device esta trabado esto puede colgar, y sostener el lock ahi
        # es justo el escenario que esta rama existe para evitar (el callback
        # del hook de pynput podria necesitar el mismo lock mientras tanto).
        dead_stream, stream = stream, None
        _current_mic_name = None

    try:
        if dead_stream is not None:
            dead_stream.stop()
            dead_stream.close()
    except Exception:
        pass
    # Mic caido: el WAV rescatado se transcribe por el camino normal.
    _cancel_rt_session()

    if _audio_watchdog is not None:
        try:
            _audio_watchdog.stop()
        except Exception:
            pass
        _audio_watchdog = None

    held =time.time() - _record_started_at if _record_started_at else 0.0

    # Modo privado: nada sensible toca disco ni clipboard. Solo aviso.
    if was_private:
        _beep()
        msg = "Dictado privado cortado: se cayo el microfono"
        print(f"[Plainspoken] {msg} (reason={reason})")
        if overlay:
            try:
                overlay.show_result(msg)
            except Exception:
                pass
        audio_frames = []
        return

    frames = list(audio_frames)
    audio_bytes = b""
    saved_path = None
    if frames:
        try:
            data = np.concatenate(frames, axis=0)
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(CHANNELS)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(data.tobytes())
            audio_bytes = buf.getvalue()
        except Exception as e:
            print(f"[Plainspoken] No se pudo armar el wav de rescate: {e}")
            audio_bytes = b""
        if audio_bytes:
            try:
                config.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
                ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
                saved_path = config.RECORDINGS_DIR / f"dictation-{ts}.wav"
                saved_path.write_bytes(audio_bytes)
            except Exception as e:
                print(f"[Plainspoken] No se pudo guardar el wav de rescate: {e}")
                saved_path = None

    _beep()
    audio_lost = bool(frames) and not audio_bytes
    if audio_lost:
        msg = "Dictado cortado: no se pudo recuperar el audio"
        print(f"[Plainspoken] ERROR: {msg} (reason={reason}, held={held:.0f}s)")
    else:
        msg = f"Dictado cortado: se cayo el microfono a los {held:.0f}s"
        if saved_path:
            msg += f" (audio en {saved_path.name})"
        print(f"[Plainspoken] {msg} (reason={reason})")
    if overlay:
        try:
            overlay.show_result(msg)
        except Exception:
            pass

    if audio_lost:
        note = f"[dictado cortado a los {held:.0f}s: no se pudo recuperar el audio]"
    else:
        note = f"[dictado cortado a los {held:.0f}s por caida del mic"
        if saved_path:
            note += f" - audio en recordings/{saved_path.name}"
        note += "]"
    threading.Thread(
        target=_save_to_inbox,
        args=(InboxItem(
            text=note,
            raw_text=note,
            was_pasted=False,
            app_target=_get_active_window_title(),
            duration_seconds=held,
            source="dictation_error"
        ),),
        daemon=True,
    ).start()

    if audio_bytes:
        # Brain-note va a su webhook y no pega; el resto pega en la ventana.
        target = process_audio_brain_note if was_brain_note else process_audio
        threading.Thread(target=target, args=(audio_bytes,), daemon=True).start()


def _on_audio_stall():
    """Invocado desde el thread daemon del AudioWatchdog, que NO atrapa
    excepciones: este cuerpo NUNCA debe propagar. Hasta 2 swaps de mic por
    grabacion; si no hay recuperacion posible, corte limpio."""
    global _swaps_this_recording
    my_gen = _record_gen
    try:
        # Chequeo de generacion + incremento del contador de swaps atomicos
        # bajo lock: sin esto, otro thread (stop_recording/_fail_recording)
        # puede cambiar generacion/recording justo entre ambos y el swap
        # terminaria actuando sobre una grabacion que ya no es la actual.
        # _fail_recording toma el mismo lock, asi que se llama DESPUES de
        # soltarlo (con threading.Lock no reentrante, llamarla adentro colgaria).
        with lock:
            if _record_gen != my_gen or not recording:
                return
            if _swaps_this_recording >= 2:
                exhausted = True
            else:
                exhausted = False
                _swaps_this_recording += 1
        if exhausted:
            _fail_recording("mic_stall", my_gen=my_gen)
            return
        swapped = _swap_recording_device(my_gen)
        if not swapped:
            print(f"[Plainspoken] Swap de mic #{_swaps_this_recording} fallo")
        # Si el usuario solto el PTT o arranco otra grabacion durante el swap,
        # no re-armar el watchdog ni cortar: esa grabacion ya no es nuestra.
        if _record_gen != my_gen or not recording:
            return
        # Re-armar el watchdog: el thread viejo ya salio tras disparar
        # on_stall. Con stream nuevo, vigila el nuevo mic; si el swap fallo,
        # vuelve a disparar tras stall_seconds y el proximo tick corta.
        wd = _audio_watchdog
        if wd is not None and recording:
            wd.start(
                generation=_record_gen,
                is_recording=lambda: recording,
                current_generation=lambda: _record_gen,
                on_stall=_on_audio_stall,
            )
    except Exception as e:
        print(f"[Plainspoken] _on_audio_stall error inesperado: {e}")
        try:
            if _record_gen == my_gen and recording:
                _fail_recording("mic_stall", my_gen=my_gen)
        except Exception as e2:
            print(f"[Plainspoken] _fail_recording tambien fallo: {e2}")


def _default_mic_name() -> str | None:
    try:
        return sd.query_devices(kind="input").get("name")
    except Exception:
        return None


def _names_match(a: str | None, b: str | None) -> bool:
    """Compara nombres de mic tolerando el truncado a 31 caracteres que
    PortAudio/MME aplica en Windows: sd.query_devices() puede devolver un
    nombre truncado mientras que config.get("dictation_backup_mic_name")
    (elegido en Settings via recorder.list_devices(), que es WASAPI sin
    truncar) trae el nombre completo. Mismo criterio de match por prefijo que
    ya usa app/recorder.py para este problema."""
    if not a or not b:
        return False
    return a.startswith(b) or b.startswith(a)


def _pick_replacement_mic(dead_name: str | None) -> int | None:
    """Elige un device de entrada para reemplazar a `dead_name` cuando su
    stream se cae a mitad de grabacion. Devuelve un indice valido para
    sd.InputStream(device=...) o None si no hay nada usable."""
    try:
        devices = sd.query_devices()
    except Exception:
        return None

    def _is_input(d):
        return d.get("max_input_channels", 0) > 0

    backup = (config.get("dictation_backup_mic_name") or "").strip()
    if backup and not _names_match(backup, dead_name):
        for i, d in enumerate(devices):
            if _is_input(d) and _names_match(d.get("name"), backup):
                return i

    try:
        default_in = sd.query_devices(kind="input")
        if default_in and not _names_match(default_in.get("name"), dead_name):
            for i, d in enumerate(devices):
                if _is_input(d) and _names_match(d.get("name"), default_in.get("name")):
                    return i
    except Exception:
        pass

    for i, d in enumerate(devices):
        if _is_input(d) and not _names_match(d.get("name"), dead_name):
            return i
    return None


_prepared_stream_mic: str | None = None


def _prepare_stream():
    """Deja un InputStream abierto (sin arrancar) listo para la proxima
    grabacion. Si el dispositivo cambio o falla, queda en None y
    start_recording() crea uno fresco como siempre."""
    global _prepared_stream, _prepared_stream_mic
    try:
        _prepared_stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=CHANNELS,
            dtype=DTYPE,
            callback=audio_callback,
            blocksize=1024,
        )
        _prepared_stream_mic = _default_mic_name()
    except Exception as e:
        _prepared_stream = None
        _prepared_stream_mic = None
        print(f"[Plainspoken] No se pudo preparar el stream de mic (no fatal): {e}")


def _prewarm_cloud() -> None:
    """Abre la conexion TLS a Groq mientras el usuario habla, para que al
    soltar la tecla el POST de STT (y el del cleanup) encuentren el socket
    caliente. Best-effort, nunca lanza."""
    try:
        uses_groq = (config.get("stt_provider") == "groq"
                     or (config.get("cleanup_before_paste")
                         and config.get("dictation_llm_provider") == "groq"))
        if uses_groq:
            from app.llm import cloud
            cloud.prewarm_groq()
    except Exception:
        pass


def _abort_start(my_gen: int, own_stream=None, own_rt=None) -> None:
    """Una grabacion cancelada (Esc) o pisada mientras arrancaba: suelta SOLO
    sus propios recursos y reanuda la musica que se pauso al apretar."""
    global stream, recording, _current_mic_name, _rt_session
    with lock:
        if own_stream is not None and stream is own_stream:
            stream = None
            _current_mic_name = None
        if own_rt is not None and _rt_session is own_rt:
            _rt_session = None
        if _active_gen == my_gen:
            recording = False
    for closer in (getattr(own_stream, "stop", None), getattr(own_stream, "close", None)):
        try:
            if closer:
                closer()
        except Exception:
            pass
    if own_rt is not None:
        try:
            own_rt.cancel()
        except Exception:
            pass
    threading.Thread(target=media_control.resume_paused, daemon=True).start()
    print("[Plainspoken] Arranque de grabacion cancelado")


def start_recording(private: bool = False, expected_gen: int | None = None):
    global _start_in_flight
    try:
        _start_recording(private, expected_gen)
    finally:
        _start_in_flight = False


def _start_recording(private: bool = False, expected_gen: int | None = None):
    """`expected_gen`: el _record_gen visto al agendar este arranque (desde el
    hook). Si cambio (Esc, reset), el arranque se descarta sin grabar."""
    global recording, stream, audio_frames, _prepared_stream, _active_gen, _first_audio
    global _record_gen, _record_started_at, _audio_watchdog, _swaps_this_recording
    global _current_mic_name, _rec_samples, _max_samples, _max_stop_fired, _rt_session
    # Si una parada anterior sigue cerrando su stream en otro thread, esperarla
    # (no se debe pisar el global `stream` de la grabacion que se esta cerrando).
    _no_pending_stop.wait(2.0)
    with lock:
        if expected_gen is not None and _record_gen != expected_gen:
            print("[Plainspoken] Arranque de grabacion descartado (cancelado antes de empezar)")
            threading.Thread(target=media_control.resume_paused, daemon=True).start()
            return
        _record_gen += 1
        my_gen = _record_gen
    if not private:
        _prewarm_cloud()
    _record_started_at = time.time()
    _swaps_this_recording = 0
    audio_frames = []
    _rec_samples = 0
    _max_stop_fired = False
    try:
        _max_samples = int(max(10.0, float(config.get("dictation_max_seconds")
                                           or DEFAULT_MAX_SECONDS)) * SAMPLE_RATE)
    except (TypeError, ValueError):
        _max_samples = DEFAULT_MAX_SECONDS * SAMPLE_RATE
    # Sesion de streaming: ANTES de `recording = True` para que el callback la
    # alimente desde el primer frame. Una sesion huerfana de una grabacion
    # abandonada se cancela. start() no bloquea (conecta en su thread).
    new_rt = _maybe_start_rt_session(private)
    first = threading.Event()
    with lock:
        if _record_gen != my_gen:
            cancelled = True
        else:
            cancelled = False
            old_rt, _rt_session = _rt_session, new_rt
            _active_gen = my_gen
            _first_audio = (my_gen, first)
            recording = True
    if cancelled:
        _abort_start(my_gen, own_rt=new_rt)
        return
    if old_rt is not None:
        old_rt.cancel()  # sesion huerfana de una grabacion abandonada
    opened = None
    s = _prepared_stream
    prepared_mic = _prepared_stream_mic
    _prepared_stream = None
    # Si Windows cambio el mic default desde que se preparo el stream, el
    # stream viejo sigue "sano" pero apunta al dispositivo equivocado:
    # descartarlo y abrir uno fresco sobre el default actual.
    if s is not None and _prepared_stream_mic and _default_mic_name() != _prepared_stream_mic:
        print(f"[Plainspoken] Mic default cambio ({_prepared_stream_mic} -> "
              f"{_default_mic_name()}), descartando stream preparado")
        try:
            s.close()
        except Exception:
            pass
        s = None
    if s is not None:
        try:
            s.start()
            stream = opened = s
            _current_mic_name = prepared_mic or _default_mic_name()
        except Exception as e:
            # Dispositivo cambiado/desconectado desde que se preparo: fresco.
            print(f"[Plainspoken] Stream preparado fallo al arrancar, creando fresco: {e}")
            try:
                s.close()
            except Exception:
                pass
            s = None
    if s is None:
        try:
            stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=CHANNELS,
                dtype=DTYPE,
                callback=audio_callback,
                blocksize=1024,
            )
            stream.start()
            opened = stream
            _current_mic_name = _default_mic_name()
        except Exception as e:
            # Sin microfono disponible: avisar en el overlay y abortar limpio
            # en vez de reventar el handler del hotkey.
            recording = False
            stream = None
            _current_mic_name = None
            _cancel_rt_session()
            print(f"[Plainspoken] No se pudo abrir el microfono: {e}")
            if overlay:
                overlay.show_result("Error: microfono no disponible")
            return
    # Esc (o un reset) mientras se abria el microfono: soltar lo propio.
    with lock:
        cancelled = _record_gen != my_gen
    if cancelled:
        _abort_start(my_gen, own_stream=opened, own_rt=new_rt)
        return
    # El preview usa whisper_service.get_model() directo (necesita el objeto
    # WhisperModel crudo para llamar .transcribe() a mano) - eso solo existe
    # para el proveedor local. Con un proveedor en la nube activo, se salta
    # en silencio en vez de reventar el hilo del preview.
    if (config.get("streaming_preview_enabled") and not private
            and config.get("stt_provider") in (None, "local")):
        threading.Thread(target=_preview_loop, daemon=True).start()
    # El watchdog es best-effort: si no arranca, la grabacion sigue igual (sin
    # deteccion de caida de mic) en vez de reventar el handler del hotkey.
    try:
        _audio_watchdog = AudioWatchdog(
            stall_seconds=float(config.get("dictation_audio_stall_seconds") or 2.5)
        )
        _audio_watchdog.start(
            generation=_record_gen,
            is_recording=lambda: recording,
            current_generation=lambda: _record_gen,
            on_stall=_on_audio_stall,
        )
    except Exception as e:
        print(f"[Plainspoken] No se pudo arrancar el watchdog de audio (no fatal): {e}")
        _audio_watchdog = None
    # El overlay de "grabando" aparece con el primer bloque de audio real, no
    # al apretar la tecla (asi no se habla antes de que el mic entregue audio).
    threading.Thread(target=_signal_recording_start, args=(my_gen, first, private),
                     daemon=True, name="rec-signal").start()
    print("[Plainspoken] Recording (private)..." if private else "[Plainspoken] Recording...")


def _recording_is(gen: int) -> bool:
    return recording and _record_gen == gen


def _signal_recording_start(gen: int, first: threading.Event, private: bool) -> None:
    """Espera el primer bloque de audio de la grabacion `gen` y muestra el
    overlay de grabando. Si a los MIC_SILENT_WARN_SECONDS no llego nada,
    avisa que el microfono no responde (y sigue esperando: tras un cambio de
    mic del AudioWatchdog el primer bloque del mic nuevo muestra el overlay).
    Nunca muestra nada si la grabacion ya termino o se cancelo."""
    try:
        deadline = time.monotonic() + MIC_SILENT_WARN_SECONDS
        warned = False
        while not first.wait(0.05):
            if not _recording_is(gen):
                return
            if not warned and time.monotonic() >= deadline:
                warned = True
                print("[Plainspoken] El microfono no entrega audio todavia")
                if overlay:
                    overlay.show_mic_warning(still_valid=lambda: _recording_is(gen))
        if _recording_is(gen) and overlay:
            overlay.show_recording(private=private, still_valid=lambda: _recording_is(gen))
    except Exception as e:
        print(f"[Plainspoken] Senal de inicio de grabacion fallo (no fatal): {e}")


def _preview_loop():
    """Preview streaming estilo FluidVoice (sin VAD): cada ~2s re-transcribe
    el buffer acumulado con beam_size=1 y muestra el parcial en el overlay.
    Con backpressure: si un chunk tarda mas que el intervalo, se salta el
    siguiente en lugar de encolar trabajo."""
    interval = 2.0
    last_text = ""
    while recording:
        time.sleep(interval)
        if not recording:
            return
        try:
            frames = list(audio_frames)
            if not frames:
                continue
            audio = np.concatenate(frames, axis=0).flatten().astype(np.float32) / 32768.0
            if audio.shape[0] < SAMPLE_RATE:  # menos de 1s: nada util aun
                continue
            start = time.time()
            with _asr_lock:
                if not recording:
                    return
                model = whisper_service.get_model()
                _lang = _dictation_language()
                segments, _info = model.transcribe(
                    audio,
                    language=None if _lang == "auto" else _lang,
                    beam_size=1,
                    vad_filter=False,
                    condition_on_previous_text=False,
                )
                text = " ".join(s.text.strip() for s in segments).strip()
            if not recording:
                return
            if text and text != last_text:
                last_text = text
                if overlay:
                    overlay.show_partial(text)
            elapsed = time.time() - start
            if elapsed > interval:
                time.sleep(min(elapsed, 4.0))  # backpressure
        except Exception as e:
            print(f"[Preview] Error (no fatal): {e}")
            return


def _warmup_audio():
    """Open and immediately close a dummy input stream so PortAudio/WASAPI
    pays its device-init cost now instead of during the user's first real
    push-to-talk recording (which otherwise clips the first ~100-300ms)."""
    try:
        dummy = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=CHANNELS,
            dtype=DTYPE,
            blocksize=1024,
        )
        dummy.start()
        dummy.stop()
        dummy.close()
        print("[Plainspoken] Audio warmup done")
    except Exception as e:
        print(f"[Plainspoken] Audio warmup failed (non-fatal): {e}")
    # Con el dispositivo ya inicializado, deja un stream preparado para que
    # la primera grabacion arranque casi instantanea.
    _prepare_stream()


def stop_recording(owned: tuple | None = None) -> bytes | None:
    """`owned` = (stream, lista de frames) capturados al agendar la parada:
    solo se cierran/leen ESOS objetos; el global `stream` se suelta solo si
    sigue siendo el mismo (una grabacion nueva no pierde su stream)."""
    global recording, stream, _audio_watchdog, _current_mic_name, _swaps_this_recording
    frames = audio_frames
    if owned is not None:
        own_stream, frames = owned
        with lock:
            fresh = stream is not None and stream is not own_stream
            if not fresh:
                stream = None
                recording = False
                _current_mic_name = None
                _swaps_this_recording = 0
        if not fresh and _audio_watchdog is not None:
            _audio_watchdog.stop()
            _audio_watchdog = None
        if own_stream is not None:
            try:
                own_stream.stop()
                own_stream.close()
            except Exception as e:
                print(f"[Plainspoken] Error cerrando el stream: {e}")
    else:
        recording = False
        _current_mic_name = None
        _swaps_this_recording = 0
        if _audio_watchdog is not None:
            _audio_watchdog.stop()
            _audio_watchdog = None
        if stream is not None:
            stream.stop()
            stream.close()
            stream = None

    # Prepara el stream de la proxima grabacion en background.
    threading.Thread(target=_prepare_stream, daemon=True).start()

    if not frames:
        return None

    audio_data = np.concatenate(frames, axis=0)
    # Liberar los frames en el mismo objeto lista (no rebindear el global: una
    # grabacion nueva ya pudo crear la suya). Cubre tambien el modo privado.
    frames.clear()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(audio_data.tobytes())
    held = time.time() - _record_started_at if _record_started_at else 0.0
    captured = len(audio_data) / SAMPLE_RATE
    if held - captured > 3.0 and captured < 0.7 * held:
        print(f"[Plainspoken] WARNING: sostuviste {held:.1f}s pero solo se capturaron "
              f"{captured:.1f}s de audio (posible caida del mic)")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Active window detection
# ---------------------------------------------------------------------------
def _get_active_window_title() -> str:
    try:
        if sys.platform == "win32":
            import ctypes
            hwnd = ctypes.windll.user32.GetForegroundWindow()
            length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(length + 1)
            ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
            return buf.value or ""
    except Exception:
        pass
    return ""


# ---------------------------------------------------------------------------
# Inbox persistence - direct SQLite write (fast, reliable, no HTTP needed)
# ---------------------------------------------------------------------------
@dataclass
class InboxItem:
    text: str
    raw_text: str
    was_pasted: bool
    app_target: str
    duration_seconds: float
    source: str = "dictation"

def _save_to_inbox(item: InboxItem):
    """Write dictation directly to SQLite. Never blocks the UI thread."""
    word_count = len(item.text.split())
    try:
        from db.models import init_db, Dictation
        Session = init_db(str(config.DB_PATH))
        session = Session()
        d = Dictation(
            text=item.text,
            raw_text=item.raw_text,
            source=item.source,
            was_pasted=item.was_pasted,
            app_target=item.app_target,
            duration_seconds=item.duration_seconds,
            word_count=word_count,
        )
        session.add(d)
        session.commit()
        session.close()
        print("[Plainspoken] Saved to inbox")
    except Exception as e:
        print(f"[Plainspoken] Failed to save to inbox: {e}")


# ---------------------------------------------------------------------------
# Transcription + paste pipeline (PTT and hands-free)
# ---------------------------------------------------------------------------
def _preserve_failed_audio(src_path: str, label: str = "dictado") -> str | None:
    """Un dictado cuya transcripcion fallo (Groq caido Y sin respaldo local)
    NO se borra: se mueve a recordings/failed_dictations/ para poder
    reprocesarlo, se avisa en el overlay y queda una fila en el Inbox.
    Devuelve la ruta destino o None si ni eso se pudo."""
    import shutil
    try:
        dest_dir = config.RECORDINGS_DIR / "failed_dictations"
        dest_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        dest = dest_dir / f"dictation-{ts}.wav"
        shutil.move(src_path, str(dest))
    except Exception as e:
        print(f"[Plainspoken] No se pudo conservar el audio fallido: {e}")
        return None
    msg = f"Error de transcripcion: audio guardado en {dest.name}"
    print(f"[Plainspoken] {msg} ({dest})")
    if overlay:
        try:
            overlay.show_result(msg)
        except Exception:
            pass
    note = f"[{label} no transcrito - audio en recordings/failed_dictations/{dest.name}]"
    threading.Thread(
        target=_save_to_inbox,
        args=(InboxItem(
            text=note, raw_text=note, was_pasted=False,
            app_target=_get_active_window_title(), duration_seconds=0.0,
            source="dictation_error",
        ),),
        daemon=True,
    ).start()
    return str(dest)


def process_audio(audio_bytes: bytes, rt: RealtimeSession | None = None):
    if overlay:
        overlay.show_processing()

    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.write(audio_bytes)
    tmp.close()

    stt_path = None
    try:
        t_whisper = time.time()
        text, duration, stt_path = _transcribe_dictation(tmp.name, audio_bytes, rt)
        whisper_s = time.time() - t_whisper
    except Exception as e:
        print(f"[Plainspoken] Transcription error: {e}")
        if not _preserve_failed_audio(tmp.name):
            if overlay:
                overlay.hide()
        return
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass

    if not text or not text.strip():
        print("[Plainspoken] No speech detected")
        if overlay:
            overlay.hide()
        return

    raw_text = text
    print(f"[Plainspoken] Raw: {text}")

    # --- Comando de voz para vocabulario (opt-in via voice_commands_enabled) ---
    if config.get("voice_commands_enabled"):
        # Ej: "Plainspoken aprende: jolpraize se escribe Hult Prize", "aprende que jolpraize se escribe Hult Prize"
        # O en ingles: "Plainspoken learn: ... is written/spelled ..."
        voice_cmd = re.search(
            r"^(?:plainspoken\s+|flow\s+)?(?:aprende|registra|agrega)(?:\s+que)?[:,\s]+(.+?)\s+(?:se\s+escribe|es)\s+(.+)$",
            raw_text.strip(),
            re.IGNORECASE
        )
        if not voice_cmd:
            voice_cmd = re.search(
                r"^(?:plainspoken\s+|flow\s+)?(?:learn|add)(?:\s+that)?[:,\s]+(.+?)\s+(?:is\s+written|is\s+spelled|is)\s+(.+)$",
                raw_text.strip(),
                re.IGNORECASE
            )
        if voice_cmd:
            wrong_candidate = voice_cmd.group(1).strip().strip("\"'.,;:")
            correct_candidate = voice_cmd.group(2).strip().strip("\"'.,;:")
            ok, msg = vocabulary.add_vocabulary_pair(wrong_candidate, correct_candidate, source="voice")
            status_msg = f"Vocabulario: {msg}" if ok else f"Error vocab: {msg}"
            print(f"[Plainspoken] {status_msg}")
            if overlay:
                overlay.show_result(status_msg)
            # Guardar en inbox para registro, pero NO pegar en la ventana activa
            threading.Thread(
                target=_save_to_inbox,
                args=(InboxItem(
                    text=f"[Comando Vocabulario] {msg}",
                    raw_text=raw_text,
                    was_pasted=False,
                    app_target=_get_active_window_title(),
                    duration_seconds=duration,
                    source="voice_command",
                ),),
                daemon=True,
            ).start()
            return

    t_vocab = time.time()
    try:
        text = vocabulary.apply_vocabulary(text)
        if text != raw_text:
            print(f"[Plainspoken] Vocab: {text}")
    except Exception as e:
        print(f"[Plainspoken] Vocab error (using raw): {e}")
    vocab_s = time.time() - t_vocab

    app_target = _get_active_window_title()

    # --- Refinamiento LLM pre-pegado (estilo Wispr Flow) ---
    cleanup_s = 0.0
    CLEANUP_MIN_WORDS = 4
    if config.get("cleanup_before_paste") and len(text.split()) >= CLEANUP_MIN_WORDS:
        t_clean = time.time()
        prompt_name = config.resolve_cleanup_prompt(app_target)
        cleaned = _cleanup_with_timeout(text, prompt_name)
        if cleaned:
            print(f"[Plainspoken] Pre-paste cleanup ({prompt_name}): {cleaned}")
            text = cleaned
        cleanup_s = time.time() - t_clean

    # --- Red de seguridad: save immediately before any paste attempt ---
    threading.Thread(
        target=_save_to_inbox,
        args=(InboxItem(
            text=text,
            raw_text=raw_text,
            was_pasted=False,
            app_target=app_target,
            duration_seconds=duration,
        ),),
        daemon=True,
    ).start()

    # Show result in overlay
    if overlay:
        overlay.show_result(text)

    # Paste into active window (clipboard seguro + fallback SendInput)
    t_paste = time.time()
    method = paste_service.paste_text(text)
    paste_s = time.time() - t_paste
    if method == paste_service.BLOCKED_ELEVATED:
        print("[Plainspoken] Ventana de administrador: texto dejado en el portapapeles")
        if overlay:
            try:
                overlay.show_result("No puedo pegar en una ventana de administrador: "
                                    "el texto esta copiado, pega con Ctrl+V")
            except Exception:
                pass
    elif method == paste_service.BLOCKED_ELEVATED_NOT_COPIED:
        print("[Plainspoken] Ventana de administrador: no se pudo pegar ni copiar")
        if overlay:
            try:
                overlay.show_result("No puedo pegar en una ventana de administrador: "
                                    "el texto esta en el Inbox")
            except Exception:
                pass
    elif method == "failed":
        print("[Plainspoken] Paste failed (clipboard y SendInput fallaron)")
        # El texto NO se perdio (ya se guardo en el inbox arriba), pero el
        # usuario tiene que enterarse: si no, sigue dictando creyendo que se
        # pego y recien lo descubre al mirar la ventana.
        if overlay:
            try:
                overlay.show_result(f"No se pudo pegar - esta en el Inbox: {text}")
            except Exception:
                pass
    else:
        print(f"[Plainspoken] Text pasted to: {app_target or '(unknown)'} via {method}")

    bench_clean = f" cleanup={cleanup_s:.2f}s" if cleanup_s > 0 else ""
    bench_rt = ""
    if stt_path == "elevenlabs-rt" and rt is not None and rt.released_at:
        # Tiempo desde soltar la tecla hasta tener el transcript final.
        bench_rt = f" key_to_text={t_whisper + whisper_s - rt.released_at:.2f}s"
    print(f"[Bench] audio={duration:.1f}s whisper={whisper_s:.2f}s "
          f"vocab={vocab_s:.2f}s{bench_clean} paste={paste_s:.2f}s method={method} "
          f"stt={stt_path or '?'}{bench_rt}")

    # Aprendizaje en vivo (opt-in): observa si el usuario corrige lo pegado.
    # Nunca si no se pego (fallo o ventana de administrador).
    live_learning.observe_after_paste(text, method=method)


_PREAMBLES = ("claro", "aquí", "aqui", "por supuesto", "here is", "sure",
              "texto limpio", "el texto")


def _realtime_language() -> str:
    """Pista de idioma para ElevenLabs en tiempo real. Sin pista, la deteccion
    automatica salta a frances, polaco o portugues con dictados cortos o
    titubeantes (16-dic-2026: "Il y a ce liste p-p-p-para prooobar..."). Con
    "es" el ingles y la mezcla salen intactos (probado con audio real), asi que
    la pista no traduce: solo evita los saltos."""
    lang = _dictation_language()
    if lang != "auto":
        return lang
    return (config.get("elevenlabs_language_hint") or "es").strip() or "es"


def _dictation_language() -> str:
    """Idioma para Whisper en el dictado: "auto" por default (ver app/stt/lang.py)."""
    return (config.get("dictation_language") or "auto").strip() or "auto"


def _word_keys(text: str) -> list[str]:
    import unicodedata
    norm = unicodedata.normalize("NFKD", (text or "").lower())
    norm = "".join(c for c in norm if not unicodedata.combining(c))
    return [w for w in re.findall(r"[a-z0-9]+", norm) if len(w) >= 3]


# Fraccion minima de palabras del dictado que tiene que conservar la limpieza.
# Caso real (7-nov-2026): un dictado en ingles salio traducido y reescrito al
# espanol ("until you can't" -> "hasta impedir tu progreso"); conservaba ~5%.
CLEANUP_MIN_WORD_KEEP = 0.7


def _words_preserved(original: str, cleaned: str) -> float:
    orig = _word_keys(original)
    if not orig:
        return 1.0
    have = set(_word_keys(cleaned))
    return sum(1 for w in orig if w in have) / len(orig)


def _cleanup_output_ok(original: str, cleaned: str, prompt_name: str = "cleanup") -> bool:
    """El LLM a veces contesta en vez de limpiar ("Claro, aqui esta...") o
    resume. Se descarta lo que no parece una version limpia del mismo texto.
    El preambulo solo cuenta si el dictado original NO empezaba asi ("Claro,
    me parece bien" es legitimo), y el rango de largo solo aplica al prompt
    "cleanup": los de app_prompt_rules pueden reformatear a proposito."""
    if not cleaned or not cleaned.strip():
        return False
    c = cleaned.strip()
    low, orig_low = c.lower(), (original or "").strip().lower()
    for p in _PREAMBLES:
        if low.startswith(p) and not orig_low.startswith(p):
            return False
    if prompt_name != "cleanup":
        return True
    ratio = len(c) / max(1, len(original))
    if not 0.45 <= ratio <= 1.6:
        return False
    # La limpieza solo corrige puntuacion y errores puntuales: si cambio la
    # mayoria de las palabras, tradujo o reescribio. Se pega lo de Whisper.
    return _words_preserved(original, c) >= CLEANUP_MIN_WORD_KEEP


DEFAULT_CLEANUP_TIMEOUT = 1.5


def _cleanup_with_timeout(text: str, prompt_name: str) -> str | None:
    """Limpiado LLM con tope duro (cleanup_timeout_seconds). None = pegar el
    texto de Whisper tal cual (timeout, error o salida sospechosa)."""
    import concurrent.futures

    timeout = float(config.get("cleanup_timeout_seconds") or DEFAULT_CLEANUP_TIMEOUT)

    # Tras un 429 de Groq el cleanup se salta al instante (sin llamar a la API)
    # hasta que venza el cooldown: antes cada dictado esperaba el timeout
    # completo para nada y el reintento abandonado gastaba el cupo del siguiente.
    try:
        cooldown = float(llm_service.cleanup_cooldown_remaining())
    except Exception:
        cooldown = 0.0
    if cooldown > 0:
        print(f"[Plainspoken] Pre-paste cleanup omitido (cooldown por 429, {cooldown:.0f}s): "
              "se pega el texto de Whisper")
        return None

    def _run():
        vocab_ctx = ", ".join(vocabulary.get_top_vocab(20))
        # UN solo intento, sin sleeps de reintento (las reuniones conservan los suyos).
        with llm_service.fast_cleanup(timeout):
            if prompt_name != "cleanup":
                template = config.get_prompt(prompt_name)
                if template:
                    prompt = (template.replace("{text}", text)
                              .replace("{vocab_context}", vocab_ctx or "N/A"))
                    return llm_service.generate_raw(prompt)
            return llm_service.cleanup_text(text, vocab_context=vocab_ctx)

    # Thread daemon (no ThreadPoolExecutor): si el LLM queda colgado no debe
    # retener el cierre del proceso hasta el timeout del cliente HTTP.
    fut: concurrent.futures.Future = concurrent.futures.Future()

    def _target():
        try:
            fut.set_result(_run())
        except Exception as e:
            fut.set_exception(e)

    threading.Thread(target=_target, daemon=True, name="cleanup-llm").start()
    try:
        cleaned = fut.result(timeout=timeout)
    except concurrent.futures.TimeoutError:
        print(f"[Plainspoken] Pre-paste cleanup excedio {timeout}s: se pega el texto de Whisper")
        return None
    except Exception as e:
        print(f"[Plainspoken] Pre-paste cleanup fallo (usando texto Whisper): {e}")
        return None
    if not _cleanup_output_ok(text, cleaned or "", prompt_name):
        print(f"[Plainspoken] Pre-paste cleanup descartado (salida sospechosa): {cleaned!r}")
        return None
    return cleaned.strip()


# ---------------------------------------------------------------------------
# Brain-note pipeline (Ctrl+Alt+N: hold to record, release to send to brain)
# ---------------------------------------------------------------------------
def _post_to_brain_note(text: str, webhook_url: str):
    """POST text to brain-note webhook with up to 3 retries."""
    import httpx
    import certifi
    fecha = datetime.now(timezone.utc).isoformat()
    payload = {"texto": text, "source": "Plainspoken", "fecha": fecha}
    delays = [0, 2, 5]
    for attempt, delay in enumerate(delays):
        if delay:
            time.sleep(delay)
        try:
            with httpx.Client(verify=certifi.where()) as client:
                resp = client.post(
                    webhook_url,
                    json=payload,
                    timeout=10
                )
                if 200 <= resp.status_code < 300:
                    return True
                print(f"[BrainNote] Attempt {attempt + 1}: HTTP {resp.status_code}")
        except Exception as e:
            print(f"[BrainNote] Attempt {attempt + 1} failed: {e}")
    return False


def process_audio_brain_note(audio_bytes: bytes, rt: RealtimeSession | None = None):
    """Transcribe and send to brain webhook. Saves to inbox as local backup."""
    if overlay:
        overlay.show_processing()

    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.write(audio_bytes)
    tmp.close()

    try:
        text, duration, _stt_path = _transcribe_dictation(tmp.name, audio_bytes, rt)
    except Exception as e:
        print(f"[Plainspoken] Brain note transcription error: {e}")
        if not _preserve_failed_audio(tmp.name, label="nota brain"):
            if overlay:
                overlay.hide()
        return
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass

    if not text or not text.strip():
        print("[Plainspoken] Brain note: no speech detected")
        if overlay:
            overlay.hide()
        return

    try:
        text = vocabulary.apply_vocabulary(text)
    except Exception:
        pass

    print(f"[Plainspoken] Brain note: {text}")

    # Local backup first (always)
    threading.Thread(
        target=_save_to_inbox,
        args=(InboxItem(
            text=text,
            raw_text=text,
            was_pasted=False,
            app_target="Brain Note",
            duration_seconds=duration,
        ),),
        daemon=True,
    ).start()

    # Send to brain in a separate thread
    webhook_url = config.get("brain_note_webhook_url")

    def _send():
        ok = _post_to_brain_note(text, webhook_url)
        if ok:
            print(f"[BrainNote] Sent: {text[:60]!r}")
            if overlay:
                overlay.show_result("Enviado al cerebro")
        else:
            print("[BrainNote] Failed after retries")
            if overlay:
                overlay.show_result("Error: no se pudo enviar")

    threading.Thread(target=_send, daemon=True).start()


def process_audio_private(audio_bytes: bytes):
    """
    Private pipeline (Ctrl+Alt+P: hold to record, release to transcribe + paste).
    Leaves NO trace: no SQLite, no inbox, no webhook, no Gemma cleanup, no vocab
    write, and the transcribed text is never logged. Audio and text are wiped
    from memory as soon as the paste completes.
    """
    if overlay:
        overlay.show_processing()

    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.write(audio_bytes)
    tmp.close()

    text = None
    prev_clipboard = None
    try:
        try:
            # SOLO el modelo local: el modo privado nunca manda audio a la nube
            # (stt_provider=groq no aplica aqui) ni loguea fragmentos del texto.
            with _asr_lock:
                text, _duration = whisper_service.transcribe_audio_local(
                    tmp.name, _dictation_language(), private=True)
        except Exception as e:
            print(f"[Plainspoken] Private transcription error: {e}")
            if overlay:
                overlay.hide()
            return
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass

        if not text or not text.strip():
            print("[Plainspoken] Private: no speech detected")
            if overlay:
                overlay.hide()
            return

        # NOTE: vocabulary is intentionally skipped here. apply_vocabulary()
        # commits usage counters to SQLite, which would be a trace.
        app_target = _get_active_window_title()
        print("[Plainspoken] Private: transcribed (content not logged)")

        # Paste into active window (clipboard seguro + fallback SendInput).
        # Privado: si la ventana es de administrador NO se deja el texto en el
        # portapapeles, solo se avisa.
        method = paste_service.paste_text(text, leave_on_clipboard_if_blocked=False)
        if method == paste_service.BLOCKED_ELEVATED:
            # No se pudo sacar del portapapeles: avisar, nunca decir "no se copio".
            print("[Plainspoken] Private: ventana de administrador; el texto pudo quedar en el portapapeles")
            if overlay:
                overlay.show_result("No puedo pegar en una ventana de administrador. "
                                    "Ojo: el texto privado pudo quedar en el portapapeles")
        elif method == paste_service.BLOCKED_ELEVATED_NOT_COPIED:
            print("[Plainspoken] Private: ventana de administrador, no se pego ni se copio")
            if overlay:
                overlay.show_result("No puedo pegar en una ventana de administrador "
                                    "(privado: no se copio nada)")
        elif overlay:
            overlay.show_result("Pegado, sin guardar (privado)")
        if method in paste_service.BLOCKED_STATUSES:
            pass  # ya avisado arriba
        elif method == "failed":
            print("[Plainspoken] Private: paste failed")
        else:
            print(f"[Plainspoken] Private: pasted to {app_target or '(unknown)'} via {method}")
    finally:
        # Wipe everything from memory. bytes/str are immutable so we drop the
        # references. Los frames capturados ya los libero stop_recording() en
        # el mismo objeto lista; NO se rebindea el global `audio_frames` aqui:
        # si ya empezo otra grabacion, esa lista nueva es de ella (bug previo).
        text = None
        prev_clipboard = None
        audio_bytes = None


# ---------------------------------------------------------------------------
# Keyboard listener
# ---------------------------------------------------------------------------
_MODIFIER_NAMES = {
    keyboard.Key.ctrl_l: "ctrl", keyboard.Key.ctrl_r: "ctrl", keyboard.Key.ctrl: "ctrl",
    keyboard.Key.alt_l: "alt", keyboard.Key.alt_r: "alt", keyboard.Key.alt: "alt",
    keyboard.Key.alt_gr: "alt",
    keyboard.Key.shift_l: "shift", keyboard.Key.shift_r: "shift", keyboard.Key.shift: "shift",
    keyboard.Key.cmd: "win", keyboard.Key.cmd_l: "win", keyboard.Key.cmd_r: "win",
}


def _is_cancel_key(key) -> bool:
    """True si `key` es la tecla de cancelar (`cancel_key`, default "esc";
    "" la desactiva)."""
    name = (config.get("cancel_key") or "").strip().lower()
    if not name:
        return False
    try:
        if len(name) == 1:
            return key == keyboard.KeyCode.from_char(name)
        return key == getattr(keyboard.Key, name)
    except Exception:
        return False


def _cancel_modifiers_ok() -> bool:
    """Esc solo cancela si no hay otro modificador apretado aparte de los que
    usan las teclas de dictado (Ctrl+Shift+Esc, Win+Esc, etc. no son para
    nosotros)."""
    allowed = set()
    for hk in ("hotkey", "hands_free_hotkey", "brain_note_hotkey", "private_hotkey"):
        allowed.update(p.strip() for p in (config.get(hk) or "").lower().split("+"))
    try:
        pressed = list(keys_pressed)
    except RuntimeError:
        return False
    for k in pressed:
        name = _MODIFIER_NAMES.get(k)
        if name and name not in allowed:
            return False
    return True


def _cancel_worker() -> None:
    """Cancelacion por Esc, fuera del hook: toma el lock, invalida la
    grabacion (sube _record_gen, asi un start_recording en curso se descarta),
    corta el timer del PTT y encola la parada sin procesar el audio. La
    sesion de ElevenLabs la cancela el stop worker (nada de sockets aqui)."""
    global _record_gen, hands_free_active, brain_note_active, private_active
    with lock:
        active = (recording or hands_free_active or brain_note_active
                  or private_active or _ptt_start_timer is not None or _start_in_flight)
        if not active:
            return
        # (_record_gen ya lo subio el hook, sincronicamente)
        _cancel_ptt_timer()
        hands_free_active = False
        brain_note_active = False
        private_active = False
        was_recording = recording
        if was_recording:
            _schedule_stop("cancel")
    if not was_recording:
        print("[Plainspoken] Dictado cancelado (Esc) antes de empezar a grabar")
        if overlay:
            overlay.hide()


def on_press(key):
    global _hf_triggered, _brain_triggered, _private_triggered, _ptt_start_timer
    global hands_free_active, brain_note_active, private_active, _mode_flag_set_at
    global _last_key_event_ts, _ptt_timer_started_at, _cancel_latch, _record_gen
    _last_key_event_ts = time.time()
    # --- Esc cancela la grabacion en curso. Nada pesado ni bloqueante en el
    # hook: solo asignaciones, el latch y un thread. La decision se marca
    # AQUI (generacion cancelada + _record_gen) para que un release de
    # Ctrl/Alt que llegue antes que el worker no la transcriba y pegue.
    # pynput NO suprime la tecla: Esc tambien le llega a la app activa.
    if (_is_cancel_key(key)
            and (recording or hands_free_active or brain_note_active
                 or private_active or _ptt_start_timer is not None or _start_in_flight)
            and _cancel_modifiers_ok()):
        _cancel_latch = True
        if recording:
            _cancelled_gens.add(_active_gen)
        _record_gen += 1   # aborta un start_recording en vuelo
        threading.Thread(target=_cancel_worker, daemon=True, name="dictation-cancel").start()
        return
    with lock:
        keys_pressed.add(key)

        bn_hotkey = config.get("brain_note_hotkey")
        hf_hotkey = config.get("hands_free_hotkey")
        pv_hotkey = config.get("private_hotkey")

        # --- Private mode: hold Ctrl+Alt+P to record, release to paste (no trace) ---
        if is_combo_active(pv_hotkey) and not _private_triggered and not recording:
            _private_triggered = True
            _cancel_ptt_timer()
            if not whisper_service.is_local_ready():
                _warn_model_not_ready(local=True)
                return
            private_active = True
            _mode_flag_set_at = time.time()
            threading.Thread(target=media_control.pause_playing, daemon=True).start()
            threading.Thread(
                target=start_recording,
                kwargs={"private": True, "expected_gen": _record_gen}, daemon=True
            ).start()
            return

        # --- Brain note: hold Ctrl+Alt+N to record, release to send ---
        if is_combo_active(bn_hotkey) and not _brain_triggered and not recording:
            _brain_triggered = True
            _cancel_ptt_timer()
            if not whisper_service.is_model_ready():
                _warn_model_not_ready()
                return
            brain_note_active = True
            _mode_flag_set_at = time.time()
            threading.Thread(target=media_control.pause_playing, daemon=True).start()
            threading.Thread(target=start_recording, kwargs={"expected_gen": _record_gen},
                             daemon=True).start()
            return

        # --- Hands-free toggle: tap Ctrl+Alt+Space ---
        if is_combo_active(hf_hotkey) and not _hf_triggered:
            _hf_triggered = True
            _cancel_ptt_timer()
            if not recording:
                if not whisper_service.is_model_ready():
                    _warn_model_not_ready()
                    return
                hands_free_active = True
                _mode_flag_set_at = time.time()
                threading.Thread(target=media_control.pause_playing, daemon=True).start()
                threading.Thread(target=start_recording, kwargs={"expected_gen": _record_gen},
                                 daemon=True).start()
            elif hands_free_active:
                hands_free_active = False
                _schedule_stop("hf")
            return

        # --- PTT: schedule with 80 ms buffer so extension combos can cancel ---
        if (is_hotkey_active()
                and not recording
                and not hands_free_active
                and not brain_note_active
                and not private_active
                and not _max_len_latch
                and not _cancel_latch
                and _ptt_start_timer is None):
            _ptt_start_timer = threading.Timer(0.08, _start_ptt_delayed)
            _ptt_timer_started_at = time.time()
            _ptt_start_timer.start()


def on_release(key):
    global _hf_triggered, _brain_triggered, _private_triggered, _ptt_start_timer
    global hands_free_active, brain_note_active, private_active
    global _last_key_event_ts, _max_len_latch, _cancel_latch
    _last_key_event_ts = time.time()
    with lock:
        bn_hotkey = config.get("brain_note_hotkey")
        hf_hotkey = config.get("hands_free_hotkey")
        pv_hotkey = config.get("private_hotkey")

        was_ptt = is_hotkey_active()
        was_bn  = is_combo_active(bn_hotkey)
        was_hf  = is_combo_active(hf_hotkey)
        was_pv  = is_combo_active(pv_hotkey)

        _discard_pressed(key)

        now_ptt = is_hotkey_active()
        now_bn  = is_combo_active(bn_hotkey)
        now_hf  = is_combo_active(hf_hotkey)
        now_pv  = is_combo_active(pv_hotkey)

        if not now_ptt:
            _max_len_latch = False
            _cancel_latch = False

        # Reset one-shot triggers when their combo breaks
        if not now_hf:
            _hf_triggered = False
        if not now_bn:
            _brain_triggered = False
        if not now_pv:
            _private_triggered = False

        # Private mode: any key release that breaks the combo stops and pastes
        if was_pv and not now_pv and private_active and recording:
            private_active = False
            _schedule_stop("pv")
            return

        # Brain note: any key release that breaks the combo stops recording and sends
        if was_bn and not now_bn and brain_note_active and recording:
            brain_note_active = False
            _schedule_stop("bn")
            return

        # PTT: stop on key release (only when not in hands-free, brain-note or private mode)
        if (was_ptt and not now_ptt
                and recording
                and not hands_free_active
                and not brain_note_active
                and not private_active):
            _cancel_ptt_timer()
            _schedule_stop("ptt")
            return

        # Cancel pending PTT if the combo broke before the timer fired
        if not now_ptt and _ptt_start_timer is not None:
            _cancel_ptt_timer()


# ---------------------------------------------------------------------------
# Overlay (customtkinter) - states: recording, processing, result
# ---------------------------------------------------------------------------
class DictationOverlay:
    def __init__(self):
        import customtkinter as ctk
        self.ctk = ctk
        ctk.set_appearance_mode("dark")

        self.root = ctk.CTk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.92)
        self.root.configure(fg_color="#1a1a1a")

        self._width = 360
        self._height = 56
        self._screen_w = self.root.winfo_screenwidth()
        self._screen_h = self.root.winfo_screenheight()
        self._reposition(self._width, self._height)

        self.frame = ctk.CTkFrame(self.root, fg_color="#1a1a1a", corner_radius=20,
                                   border_width=1, border_color="#2a2a2a")
        self.frame.pack(fill="both", expand=True, padx=1, pady=1)

        # Recording state
        self.rec_frame = ctk.CTkFrame(self.frame, fg_color="transparent")
        self.dot = ctk.CTkLabel(
            self.rec_frame, text="●", font=("Arial", 22),
            text_color="#ff4444", width=24)
        self.dot.pack(side="left", padx=(16, 8))
        self.rec_label = ctk.CTkLabel(
            self.rec_frame, text="Grabando...",
            font=("Segoe UI", 13, "bold"), text_color="#ffffff")
        self.rec_label.pack(side="left")
        self.timer_label = ctk.CTkLabel(
            self.rec_frame, text="0:00",
            font=("Segoe UI Semibold", 13), text_color="#888888", width=50)
        self.timer_label.pack(side="right", padx=(8, 16))

        # Processing state
        self.proc_frame = ctk.CTkFrame(self.frame, fg_color="transparent")
        self.spinner = ctk.CTkLabel(
            self.proc_frame, text="◠", font=("Arial", 20),
            text_color="#6366f1", width=24)
        self.spinner.pack(side="left", padx=(16, 8))
        self.proc_label = ctk.CTkLabel(
            self.proc_frame, text="Transcribiendo...",
            font=("Segoe UI", 13, "bold"), text_color="#aaaaaa")
        self.proc_label.pack(side="left", padx=(0, 16))

        # Result state
        self.result_frame = ctk.CTkFrame(self.frame, fg_color="transparent")
        self.check_icon = ctk.CTkLabel(
            self.result_frame, text="✓", font=("Arial", 16, "bold"),
            text_color="#22c55e", width=24)
        self.check_icon.pack(side="left", padx=(16, 6))
        self.result_label = ctk.CTkLabel(
            self.result_frame, text="",
            font=("Segoe UI", 12), text_color="#dddddd",
            anchor="w", wraplength=220)
        self.result_label.pack(side="left", fill="x", expand=True)
        self.copy_btn = ctk.CTkButton(
            self.result_frame, text="Copy", width=56, height=30,
            font=("Segoe UI", 11, "bold"), corner_radius=10,
            fg_color="#6366f1", hover_color="#818cf8",
            command=self._on_copy)
        self.copy_btn.pack(side="right", padx=(6, 14))

        self.root.withdraw()
        self._pulse_active = False
        self._spin_active = False
        self._visible = False
        self._timer_active = False
        self._timer_start = 0
        self._auto_hide_id = None
        self._mouse_over = False
        self._result_text = ""
        self._private_rec = False

        self._drag_start_x = 0
        self._drag_start_y = 0

        self.root.bind("<Enter>", lambda e: self._on_enter())
        self.root.bind("<Leave>", lambda e: self._on_leave())
        self.root.bind("<Escape>", lambda e: self.hide())
        self.root.bind("<Button-1>", self._on_drag_start)
        self.root.bind("<B1-Motion>", self._on_drag_motion)
        self.root.bind("<ButtonRelease-1>", self._on_drag_release)
        self.frame.bind("<Button-1>", self._on_drag_start)
        self.frame.bind("<B1-Motion>", self._on_drag_motion)
        self.frame.bind("<ButtonRelease-1>", self._on_drag_release)

    def _on_drag_start(self, event):
        self._drag_start_x = event.x_root - self.root.winfo_x()
        self._drag_start_y = event.y_root - self.root.winfo_y()

    def _on_drag_motion(self, event):
        x = event.x_root - self._drag_start_x
        y = event.y_root - self._drag_start_y
        self.root.geometry(f"+{x}+{y}")

    def _on_drag_release(self, event):
        try:
            x = self.root.winfo_x()
            y = self.root.winfo_y()
            config.update({"overlay_x": x, "overlay_y": y})
        except Exception:
            pass

    def _ensure_on_top(self):
        """Windows a veces le quita el flag -topmost a una ventana
        overrideredirect sin que Tk se entere: cambio de monitor/DPI, salir de
        suspension, o simplemente otra app que tambien pidio topmost y lo
        solto despues. `lift()` solo no lo arregla porque opera dentro del
        grupo de stacking que Tk CREE tener, no el z-order real de Windows.
        Alternar False->True es el workaround conocido en Tkinter+Windows:
        fuerza un SetWindowPos nuevo aunque el valor booleano no cambio.

        Este fue el bug real detras de "a veces no me aparece el overlay
        mientras dicto pero el texto si se pega" (2026-09-16): el resto del
        pipeline corre en threads separados del root de Tk, asi que el
        overlay podia quedar invisible (tapado, no destruido) sin afectar
        nada mas."""
        self.root.attributes("-topmost", False)
        self.root.attributes("-topmost", True)
        self._win32_topmost()

    def _win32_topmost(self):
        """SetWindowPos(HWND_TOPMOST, SWP_NOACTIVATE) directo: reafirma el
        z-order real de Windows sin robar el foco ni parpadear. Wispr Flow hace
        lo mismo (re-afirma su overlay mientras esta visible, cada 300 ms) y
        loguea cuando se le cayo. No-op fuera de Windows o si algo falla."""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            user32 = ctypes.windll.user32
            wid = self.root.winfo_id()
            hwnd = user32.GetParent(wid) or wid
            HWND_TOPMOST = -1
            SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
        except Exception:
            pass

    def _reposition(self, w, h):
        saved_x = config.get("overlay_x")
        saved_y = config.get("overlay_y")
        if saved_x is not None and saved_y is not None:
            # Limitar dentro de los bordes de la pantalla visible
            x = max(0, min(int(saved_x), self._screen_w - w))
            y = max(0, min(int(saved_y), self._screen_h - h))
        else:
            x = (self._screen_w - w) // 2
            y = self._screen_h - h - 80
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _clear_frames(self):
        self.rec_frame.pack_forget()
        self.proc_frame.pack_forget()
        self.result_frame.pack_forget()
        self._pulse_active = False
        self._spin_active = False
        self._timer_active = False
        if self._auto_hide_id:
            self.root.after_cancel(self._auto_hide_id)
            self._auto_hide_id = None

    def show_recording(self, private: bool = False, still_valid=None):
        """`still_valid`: se re-chequea en el thread de Tk antes de mostrar,
        para no pintar "grabando" tarde sobre una grabacion ya cancelada."""
        self.root.after(0, lambda: self._show_recording_main(private, still_valid))

    def _show_recording_main(self, private: bool = False, still_valid=None):
        if still_valid is not None and not still_valid():
            return
        self._clear_frames()
        self._reposition(340 if private else 300, 56)
        self.rec_frame.pack(fill="both", expand=True)
        self._private_rec = private
        if private:
            self.dot.configure(text_color="#f59e0b")
            self.rec_label.configure(text="Privado, no se guarda",
                                     text_color="#f59e0b")
        else:
            self.dot.configure(text_color="#ff4444")
            self.rec_label.configure(text="Grabando...", text_color="#ffffff")
        self.timer_label.configure(text="0:00")
        self._visible = True
        self._pulse_active = True
        self._timer_active = True
        self._timer_start = time.time()
        self.root.deiconify()
        self._ensure_on_top()
        self.root.lift()
        self._pulse()
        self._update_timer()

    def show_mic_warning(self, still_valid=None):
        self.root.after(0, lambda: self._show_mic_warning_main(still_valid))

    def _show_mic_warning_main(self, still_valid=None):
        if still_valid is not None and not still_valid():
            return
        self._clear_frames()
        self._reposition(340, 56)
        self.rec_frame.pack(fill="both", expand=True)
        self.dot.configure(text_color="#f59e0b")
        self.rec_label.configure(text="El microfono no responde...", text_color="#f59e0b")
        self.timer_label.configure(text="")
        if not self._visible:
            self.root.deiconify()
            self._visible = True
        self._ensure_on_top()
        self.root.lift()

    def show_partial(self, text: str):
        """Preview streaming: muestra el parcial dentro del estado grabando."""
        self.root.after(0, lambda: self._show_partial_main(text))

    def _show_partial_main(self, text: str):
        if not self._timer_active:
            return  # la grabacion ya termino; no pisar otro estado
        display = ("…" + text[-57:]) if len(text) > 60 else text
        self._reposition(480, 56)
        self.rec_label.configure(text=display)

    def show_processing(self):
        self.root.after(0, self._show_processing_main)

    def _show_processing_main(self):
        self._clear_frames()
        self._reposition(280, 56)
        self.proc_label.configure(text="Transcribiendo...")
        self.proc_frame.pack(fill="both", expand=True)
        self._spin_active = True
        if not self._visible:
            self.root.deiconify()
            self._visible = True
        self._ensure_on_top()
        self.root.lift()
        self._spin()

    def show_loading_model(self):
        self.root.after(0, self._show_loading_model_main)

    def _show_loading_model_main(self):
        self._clear_frames()
        self._reposition(300, 56)
        self.proc_label.configure(text="Cargando modelo de voz...")
        self.proc_frame.pack(fill="both", expand=True)
        self._spin_active = True
        if not self._visible:
            self.root.deiconify()
            self._visible = True
        self._ensure_on_top()
        self.root.lift()
        self._spin()
        self._auto_hide_id = self.root.after(2500, self._auto_hide)

    def show_result(self, text: str):
        self._result_text = text
        self.root.after(0, lambda: self._show_result_main(text))

    def _show_result_main(self, text: str):
        self._clear_frames()
        display = text if len(text) <= 80 else text[:77] + "..."
        self._reposition(420, 56)
        self.result_label.configure(text=display)
        self.result_frame.pack(fill="both", expand=True)
        if not self._visible:
            self.root.deiconify()
            self._visible = True
        self._ensure_on_top()
        self.root.lift()
        self._auto_hide_id = self.root.after(5000, self._auto_hide)

    def _auto_hide(self):
        if self._mouse_over:
            self._auto_hide_id = self.root.after(1000, self._auto_hide)
        else:
            self.hide()

    def hide(self):
        self.root.after(0, self._hide_main)

    def _hide_main(self):
        self._clear_frames()
        self._visible = False
        self.root.withdraw()

    def _on_enter(self):
        self._mouse_over = True

    def _on_leave(self):
        self._mouse_over = False

    def _on_copy(self):
        if self._result_text:
            pyperclip.copy(self._result_text)
        self.hide()

    def _pulse(self):
        if not self._pulse_active:
            return
        bright, dim = ("#f59e0b", "#7c4a06") if getattr(self, "_private_rec", False) \
            else ("#ff4444", "#661111")
        current = self.dot.cget("text_color")
        self.dot.configure(text_color=dim if current == bright else bright)
        # Mientras graba, re-afirmar que el aviso queda arriba de todo: otra
        # ventana (o Windows) puede taparlo a mitad del dictado.
        self._win32_topmost()
        self.root.after(500, self._pulse)

    def _spin(self):
        if not self._spin_active:
            return
        chars = ["◠", "◡", "◢", "◣", "◤", "◥"]
        current = self.spinner.cget("text")
        idx = (chars.index(current) + 1) % len(chars) if current in chars else 0
        self.spinner.configure(text=chars[idx])
        self.root.after(150, self._spin)

    def _update_timer(self):
        if not self._timer_active:
            return
        elapsed = int(time.time() - self._timer_start)
        self.timer_label.configure(text=f"{elapsed // 60}:{elapsed % 60:02d}")
        self.root.after(1000, self._update_timer)

    def run(self):
        self.root.mainloop()

    def stop(self):
        self.root.quit()


# ---------------------------------------------------------------------------
# System tray
# ---------------------------------------------------------------------------
def create_tray(overlay_ref):
    from pystray import Icon, MenuItem, Menu
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (64, 64), color=(26, 26, 46))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([24, 8, 40, 36], radius=8, fill=(0, 200, 100))
    draw.arc([16, 24, 48, 48], 0, 180, fill=(0, 200, 100), width=3)
    draw.line([32, 48, 32, 58], fill=(0, 200, 100), width=3)
    draw.line([22, 58, 42, 58], fill=(0, 200, 100), width=3)

    def toggle_cleanup(icon, item):
        # Controla la limpieza pre-pegado (cleanup_before_paste), que es la
        # que realmente corre; el viejo cleanup_enabled ya no hace nada.
        current = config.get("cleanup_before_paste")
        config.update({"cleanup_before_paste": not current})
        print(f"[Plainspoken] Cleanup {'ON' if not current else 'OFF'}")

    def restart_dictation(icon, item):
        threading.Thread(
            target=lambda: reset_dictation(reason="el menu del tray"), daemon=True
        ).start()

    def restart_flow(icon, item):
        threading.Thread(
            target=lambda: _restart_flow_process("boton del tray", force=True),
            daemon=True,
        ).start()

    def open_webapp(icon, item):
        try:
            import webview
            if webview.windows:
                w = webview.windows[0]
                w.show()
                w.restore()
            else:
                import webbrowser
                webbrowser.open(f"http://localhost:{config.get('web_port')}")
        except Exception as e:
            print(f"[Plainspoken] Error showing webview: {e}")
            import webbrowser
            webbrowser.open(f"http://localhost:{config.get('web_port')}")

    def quit_app(icon, item):
        icon.stop()
        if overlay_ref:
            overlay_ref.stop()
        try:
            import webview
            if webview.windows:
                webview.windows[0].destroy()
        except Exception as e:
            # Known pywebview issue: destroying the window can raise while it
            # tries to delete its user data folder. Logged instead of
            # silently swallowed so it's distinguishable from a real crash.
            print(f"[Plainspoken] Error closing webview window (non-fatal): {e}")
        os._exit(0)

    hotkey = config.get("hotkey")
    hf = config.get("hands_free_hotkey")
    bn = config.get("brain_note_hotkey")
    pv = config.get("private_hotkey")
    menu = Menu(
        MenuItem("Plainspoken - Dictado por Voz", lambda *a: None, enabled=False),
        MenuItem(f"PTT: {hotkey}", lambda *a: None, enabled=False),
        MenuItem(f"Manos libres: {hf}", lambda *a: None, enabled=False),
        MenuItem(f"Nota Brain: {bn}", lambda *a: None, enabled=False),
        MenuItem(f"Privado: {pv}", lambda *a: None, enabled=False),
        MenuItem(
            lambda item: f"Cleanup: {'ON' if config.get('cleanup_before_paste') else 'OFF'}",
            toggle_cleanup,
        ),
        MenuItem("Reiniciar dictado", restart_dictation),
        MenuItem("Reiniciar Plainspoken (completo)", restart_flow),
        MenuItem("Abrir Web App", open_webapp),
        MenuItem("Salir", quit_app),
    )

    return Icon("Plainspoken", img, "Plainspoken - Dictado por Voz", menu)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    import argparse

    parser = argparse.ArgumentParser(description="Plainspoken - Voice Dictation")
    parser.add_argument("--cleanup", action="store_true")
    parser.add_argument("--no-tray", action="store_true")
    parser.add_argument("--no-overlay", action="store_true")
    args = parser.parse_args()

    if args.cleanup:
        config.update({"cleanup_before_paste": True})

    # Preload + warm up the Whisper model in the background so it's hot by
    # the time the user first presses the hotkey.
    whisper_service.ensure_model_async()
    # Pay PortAudio/WASAPI's first-open initialization cost now instead of
    # during the user's first real recording (open+close a dummy stream).
    threading.Thread(target=_warmup_audio, daemon=True).start()
    # Silero (detector de voz del dictado) tambien se carga ahora.
    threading.Thread(target=vad.warmup, daemon=True).start()

    hotkey = config.get("hotkey")
    hf = config.get("hands_free_hotkey")
    bn = config.get("brain_note_hotkey")
    pv = config.get("private_hotkey")
    print("=" * 52)
    print("  Plainspoken - Voice Dictation (Local)")
    print("=" * 52)
    print(f"  PTT:          {hotkey} (mantener para grabar)")
    print(f"  Manos libres: {hf} (tap para iniciar/detener)")
    print(f"  Nota Brain:   {bn} (mantener para grabar)")
    print(f"  Privado:      {pv} (mantener, no se guarda)")
    print(f"  Whisper:      {config.get('whisper_model')}")
    print(f"  Ollama:       {config.get('ollama_model')}")
    print(f"  Cleanup:      {'ON' if config.get('cleanup_before_paste') else 'OFF'}")
    print("=" * 52)

    try:
        dev = sd.query_devices(kind="input")
        print(f"[Plainspoken] Mic: {dev['name']}")
    except Exception as e:
        print(f"[Plainspoken] ERROR: No mic found: {e}")
        # A USB mic may be connected after launch. Keep the keyboard listener alive.

    global overlay, _listener, _listener_started_at

    listener = _make_listener()
    listener.start()
    _listener = listener
    _listener_started_at = time.time()
    print("[Plainspoken] Listening for hotkeys...")

    start_idle_unload_thread()
    if sys.platform == "win32":
        start_listener_watchdog_thread()

    if not args.no_tray:
        tray = create_tray(overlay)
        threading.Thread(target=tray.run, daemon=True).start()

    if not args.no_overlay:
        overlay = DictationOverlay()
        overlay.run()
    else:
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass

    listener.stop()


if __name__ == "__main__":
    main()
