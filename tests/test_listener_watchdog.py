import importlib
import sys
import threading
import time

import pytest

from app import dictation


def _capture_bye_threads(monkeypatch):
    """Envuelve dictation.threading.Thread para devolver los objetos Thread
    reales creados (sin reemplazarlos por un stub): permite hacer join() sobre
    el thread de _bye() en vez de un time.sleep a ciegas. Sin esto, si el
    thread real se desprograma mas alla de un sleep fijo, el test asertea
    ANTES de que el thread haya terminado - o, peor, termina el test,
    monkeypatch revierte dictation.os._exit al real, y el thread (todavia
    vivo) lo llama de verdad, matando pytest con exit code 0 sin reportar
    nada (el bug real que motiva este helper)."""
    created = []
    orig_thread = dictation.threading.Thread

    def _tracking_thread(*a, **k):
        t = orig_thread(*a, **k)
        created.append(t)
        return t

    monkeypatch.setattr(dictation.threading, "Thread", _tracking_thread)
    return created


@pytest.fixture(autouse=True)
def _reset_dictation_globals():
    """Estos tests mutan globals del modulo dictation. Sin resetear, el estado
    se filtra a tests posteriores (orden-dependiente y fragil)."""
    saved = {
        k: getattr(dictation, k)
        for k in (
            "recording", "hands_free_active", "brain_note_active", "private_active",
            "_last_key_event_ts", "_listener_verified_at", "_listener_verified",
            "_watchdog_last_check_at", "_watchdog_recoveries",
            "_last_auto_restart_at", "_auto_restarts",
        )
    }
    yield
    for k, v in saved.items():
        setattr(dictation, k, v)


def test_verify_listener_false_negative_when_real_keys_arrive(monkeypatch):
    monkeypatch.setattr(dictation, "_listener_is_alive", lambda l: True)

    class FakeController:
        def press(self, k):
            pass

        def release(self, k):
            pass

    monkeypatch.setattr(dictation.keyboard, "Controller", lambda: FakeController())
    dictation._last_key_event_ts = time.time() - 1.0
    assert dictation._verify_listener(timeout=0.2) is True


def test_forced_probe_runs_despite_recent_activity(monkeypatch):
    ran = []
    monkeypatch.setattr(
        dictation, "_verify_listener", lambda *a, **k: (ran.append(1), True)[1]
    )
    monkeypatch.setattr(dictation, "_listener_is_alive", lambda l: True)
    monkeypatch.setattr(
        dictation, "_check_dictation_state_sane", lambda: "ok", raising=False
    )
    monkeypatch.setattr(
        dictation.config,
        "get",
        lambda k: True if k == "dictation_watchdog_enabled" else None,
    )
    dictation.recording = dictation.hands_free_active = False
    dictation.brain_note_active = dictation.private_active = False
    dictation._last_key_event_ts = time.time()
    dictation._listener_verified_at = time.time() - 400
    dictation._watchdog_tick()
    assert ran == [1]


class _FakeListener:
    running = True

    def start(self):
        pass

    def stop(self):
        pass

    def join(self, timeout=None):
        pass

    def is_alive(self):
        return False


def _mock_restart_deps(monkeypatch):
    monkeypatch.setattr(dictation, "_beep", lambda: None)
    import subprocess
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: None)
    monkeypatch.setattr(dictation.os, "_exit", lambda code: None)
    # Sin esto, estos tests dependerian del estado real del desktop de la
    # maquina que corre pytest (interactivo o no) para pasar el guard nuevo
    # de _session_is_interactive - los casos que ejercitan esa condicion a
    # proposito la mockean aparte.
    monkeypatch.setattr(dictation, "_session_is_interactive", lambda: True)

    # El thread daemon _bye() duerme 2s y recien ahi llama os._exit; para
    # entonces monkeypatch ya restauro el os._exit real y mataria a pytest.
    # Se evita que el thread llegue a arrancar.
    class _NoopThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            pass

    monkeypatch.setattr(dictation.threading, "Thread", _NoopThread)


def test_bye_aborts_exit_when_child_died(monkeypatch):
    # run.py con imports rotos: el hijo arranca y muere. _bye NO debe llamar
    # os._exit; el proceso viejo se queda vivo.
    threads = _capture_bye_threads(monkeypatch)
    monkeypatch.setattr(dictation, "_beep", lambda: None)
    monkeypatch.setattr(dictation, "_RESTART_GRACE_SECONDS", 0.02)
    import subprocess

    class DeadProc:
        def poll(self):
            return 1  # ya murio

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: DeadProc())
    exits = []
    monkeypatch.setattr(dictation.os, "_exit", lambda code: exits.append(code))
    monkeypatch.setattr(dictation.config, "get",
                        lambda k: True if k == "dictation_auto_restart_enabled" else None)
    dictation.recording = dictation.hands_free_active = False
    dictation.brain_note_active = dictation.private_active = False
    dictation._last_auto_restart_at = 0.0

    assert dictation._restart_flow_process("x", force=True) is True
    assert threads, "_restart_flow_process no lanzo el thread de _bye"
    threads[-1].join(timeout=2.0)
    assert not threads[-1].is_alive(), "el thread de _bye no termino a tiempo"
    assert exits == []


def test_bye_exits_when_child_alive(monkeypatch):
    threads = _capture_bye_threads(monkeypatch)
    monkeypatch.setattr(dictation, "_beep", lambda: None)
    monkeypatch.setattr(dictation, "_RESTART_GRACE_SECONDS", 0.02)
    import subprocess

    class LiveProc:
        def poll(self):
            return None

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: LiveProc())
    exits = []
    monkeypatch.setattr(dictation.os, "_exit", lambda code: exits.append(code))
    monkeypatch.setattr(dictation.config, "get",
                        lambda k: True if k == "dictation_auto_restart_enabled" else None)
    dictation.recording = dictation.hands_free_active = False
    dictation.brain_note_active = dictation.private_active = False
    dictation._last_auto_restart_at = 0.0

    assert dictation._restart_flow_process("x", force=True) is True
    # join() en vez de time.sleep: sin esto, si el thread real de _bye() se
    # desprograma mas alla de un sleep fijo, el assert de abajo corre antes de
    # que dictation.os._exit haya sido llamado - o, peor, el test termina,
    # monkeypatch revierte dictation.os._exit al real, y el thread (todavia
    # vivo) lo llama de verdad, matando pytest con exit code 0 sin reportar
    # nada. join() bloquea hasta que el thread de verdad termino, asi el
    # teardown nunca corre con el thread todavia pendiente.
    assert threads, "_restart_flow_process no lanzo el thread de _bye"
    threads[-1].join(timeout=2.0)
    assert not threads[-1].is_alive(), "el thread de _bye no termino a tiempo"
    assert exits == [0]


def test_restart_blocked_when_config_disabled(monkeypatch):
    _mock_restart_deps(monkeypatch)
    monkeypatch.setattr(dictation.config, "get",
                        lambda k: False if k == "dictation_auto_restart_enabled" else None)
    assert dictation._restart_flow_process("x") is False


def test_restart_blocked_by_cooldown(monkeypatch):
    _mock_restart_deps(monkeypatch)
    monkeypatch.setattr(dictation.config, "get",
                        lambda k: True if k == "dictation_auto_restart_enabled" else None)
    dictation.recording = dictation.hands_free_active = False
    dictation.brain_note_active = dictation.private_active = False
    dictation._last_auto_restart_at = time.time()
    assert dictation._restart_flow_process("x") is False
    # force salta el cooldown
    assert dictation._restart_flow_process("x", force=True) is True


def test_force_does_not_bypass_recording_guard(monkeypatch):
    _mock_restart_deps(monkeypatch)
    monkeypatch.setattr(dictation.config, "get", lambda k: True)
    dictation._last_auto_restart_at = 0.0
    dictation.recording = True
    try:
        assert dictation._restart_flow_process("x", force=True) is False
    finally:
        dictation.recording = False


def test_restart_postponed_when_meeting_recorder_is_recording(monkeypatch):
    # Important 4: los guards de dictado (recording/hands_free_active/etc.)
    # no sabian nada del grabador de REUNIONES. app/recorder.py:is_recording()
    # ya existe (verificado); sin sumarlo aca, el auto-restart podia matar el
    # proceso a mitad de una reunion grabandose.
    _mock_restart_deps(monkeypatch)
    monkeypatch.setattr(dictation.config, "get",
                        lambda k: True if k == "dictation_auto_restart_enabled" else None)
    monkeypatch.setattr(dictation.recorder, "is_recording", lambda: True)
    dictation.recording = dictation.hands_free_active = False
    dictation.brain_note_active = dictation.private_active = False
    dictation._last_auto_restart_at = 0.0
    assert dictation._restart_flow_process("x", force=True) is False


def test_bye_does_not_exit_when_meeting_starts_during_grace_window(monkeypatch):
    # Mismo guard, ahora del lado de _bye(): si una reunion arranca a mitad de
    # la ventana de gracia de 2s, no hay que matar el proceso viejo.
    threads = _capture_bye_threads(monkeypatch)
    monkeypatch.setattr(dictation, "_beep", lambda: None)
    monkeypatch.setattr(dictation, "_RESTART_GRACE_SECONDS", 0.02)
    import subprocess

    class LiveProc:
        def poll(self):
            return None

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: LiveProc())
    exits = []
    monkeypatch.setattr(dictation.os, "_exit", lambda code: exits.append(code))
    monkeypatch.setattr(dictation.config, "get",
                        lambda k: True if k == "dictation_auto_restart_enabled" else None)
    # No hay reunion al momento de decidir el restart (si no, ni siquiera
    # arrancaria el hijo); arranca una DURANTE la ventana de gracia de 2s,
    # justo el caso que _bye() tiene que atrapar.
    meeting_started = threading.Event()
    monkeypatch.setattr(dictation.recorder, "is_recording", meeting_started.is_set)
    dictation.recording = dictation.hands_free_active = False
    dictation.brain_note_active = dictation.private_active = False
    dictation._last_auto_restart_at = 0.0

    assert dictation._restart_flow_process("x", force=True) is True
    meeting_started.set()
    assert threads, "_restart_flow_process no lanzo el thread de _bye"
    threads[-1].join(timeout=2.0)
    assert not threads[-1].is_alive(), "el thread de _bye no termino a tiempo"
    assert exits == []


def test_force_bypasses_disabled_config_gate(monkeypatch):
    # Minor: el boton de emergencia del tray ("Reiniciar Plainspoken (completo)")
    # llama con force=True; sin saltear tambien el gate de config, si el
    # usuario tiene dictation_auto_restart_enabled=False el boton no hacia
    # nada, en silencio.
    _mock_restart_deps(monkeypatch)
    monkeypatch.setattr(dictation.config, "get",
                        lambda k: False if k == "dictation_auto_restart_enabled" else None)
    dictation.recording = dictation.hands_free_active = False
    dictation.brain_note_active = dictation.private_active = False
    dictation._last_auto_restart_at = 0.0
    assert dictation._restart_flow_process("x", force=True) is True


def test_failed_reset_escalates_to_process_restart(monkeypatch):
    monkeypatch.setattr(dictation, "_make_listener", lambda: _FakeListener())
    monkeypatch.setattr(dictation, "_verify_listener", lambda *a, **k: False)
    dictation._last_key_event_ts = 0.0
    monkeypatch.setattr(dictation.whisper_service, "ensure_model_async", lambda: None)
    monkeypatch.setattr(dictation, "_prepare_stream", lambda: None)
    calls = []
    monkeypatch.setattr(dictation, "_restart_flow_process",
                        lambda reason, force=False: calls.append(reason) or True)
    dictation.overlay = None
    dictation.recording = False
    dictation.reset_dictation(reason="test", allow_restart_escalation=True)
    assert len(calls) == 1


def test_user_reset_does_not_escalate_but_recommends_restart(monkeypatch):
    monkeypatch.setattr(dictation, "_make_listener", lambda: _FakeListener())
    monkeypatch.setattr(dictation, "_verify_listener", lambda *a, **k: False)
    dictation._last_key_event_ts = 0.0
    monkeypatch.setattr(dictation.whisper_service, "ensure_model_async", lambda: None)
    monkeypatch.setattr(dictation, "_prepare_stream", lambda: None)
    calls = []
    monkeypatch.setattr(dictation, "_restart_flow_process",
                        lambda reason, force=False: calls.append(reason) or True)
    dictation.overlay = None
    dictation.recording = False
    # Path del usuario: allow_restart_escalation queda en su default False.
    status = dictation.reset_dictation(reason="test")
    assert calls == []
    assert status["restart_recommended"] is True


def test_watchdog_skips_on_recent_activity_when_recently_verified(monkeypatch):
    ran = []
    monkeypatch.setattr(
        dictation, "_verify_listener", lambda *a, **k: (ran.append(1), True)[1]
    )
    monkeypatch.setattr(dictation, "_listener_is_alive", lambda l: True)
    dictation.recording = dictation.hands_free_active = False
    dictation.brain_note_active = dictation.private_active = False
    dictation._last_key_event_ts = time.time()
    dictation._listener_verified_at = time.time()
    assert dictation._watchdog_tick() == "skipped_recent_activity"
    assert ran == []


# ---------------------------------------------------------------------------
# Critical C1 (task-12d-fixes.md): el cooldown de 1h no sobrevivia al
# reinicio que el mismo auto-restart dispara, y una pantalla bloqueada (F24
# no puede llegar al desktop seguro) se trataba como un hook muerto de
# verdad en vez de un falso negativo esperable.
# ---------------------------------------------------------------------------
def test_flow_restart_env_seeds_cooldown_across_restart(monkeypatch):
    """Parte 1: el hijo que _restart_flow_process lanza arranca con
    FLOW_RESTART=1 en el ambiente. Sin heredar el cooldown de su padre, este
    global nace en 0.0 (falsy) en el proceso nuevo y el guard de "1 por hora"
    (comparacion contra un valor falsy) nunca bloquea nada - permitiendo que
    la misma falla persistente (pantalla bloqueada toda la noche) reinicie el
    proceso sin limite, uno cada ~130s."""
    monkeypatch.setenv("FLOW_RESTART", "1")
    try:
        importlib.reload(dictation)
        assert dictation._last_auto_restart_at > 0.0

        # El "hijo" recien reiniciado: si el mismo falso-negativo se repite
        # de inmediato, tiene que respetar el cooldown heredado y NO
        # reiniciar otra vez. No hace falta mockear beep/subprocess: el
        # guard de cooldown corta ANTES de llegar a esas lineas si funciona.
        monkeypatch.setattr(dictation, "_session_is_interactive", lambda: True)
        monkeypatch.setattr(
            dictation.config, "get",
            lambda k: True if k == "dictation_auto_restart_enabled" else None,
        )
        dictation.recording = dictation.hands_free_active = False
        dictation.brain_note_active = dictation.private_active = False
        assert dictation._restart_flow_process("hook sordo otra vez") is False
    finally:
        monkeypatch.delenv("FLOW_RESTART", raising=False)
        importlib.reload(dictation)
        assert dictation._last_auto_restart_at == 0.0


def test_flow_restart_env_absent_does_not_seed_cooldown(monkeypatch):
    """Arranque normal (sin auto-restart de por medio): el cooldown sigue en
    0.0, exactamente como antes del fix."""
    monkeypatch.delenv("FLOW_RESTART", raising=False)
    importlib.reload(dictation)
    assert dictation._last_auto_restart_at == 0.0


@pytest.mark.skipif(sys.platform != "win32", reason="GetForegroundWindow es solo Windows")
def test_session_is_interactive_true_when_a_window_has_focus(monkeypatch):
    import ctypes
    monkeypatch.setattr(ctypes.windll.user32, "GetForegroundWindow", lambda: 98765)
    assert dictation._session_is_interactive() is True


@pytest.mark.skipif(sys.platform != "win32", reason="GetForegroundWindow es solo Windows")
def test_session_is_interactive_false_when_no_window_has_focus(monkeypatch):
    import ctypes
    monkeypatch.setattr(ctypes.windll.user32, "GetForegroundWindow", lambda: 0)
    assert dictation._session_is_interactive() is False


@pytest.mark.skipif(sys.platform != "win32", reason="GetForegroundWindow es solo Windows")
def test_session_is_interactive_defaults_true_if_the_check_itself_fails(monkeypatch):
    import ctypes

    def _raise():
        raise OSError("boom")

    monkeypatch.setattr(ctypes.windll.user32, "GetForegroundWindow", _raise)
    assert dictation._session_is_interactive() is True


def test_restart_blocked_when_session_not_interactive(monkeypatch):
    """Parte 2: pantalla bloqueada / screensaver / UAC. GetForegroundWindow()
    nulo es un estado NORMAL en el que la sonda F24 no puede funcionar
    (Windows aisla el desktop seguro a proposito) - no un hook muerto de
    verdad. No debe escalar a un reinicio completo del proceso."""
    _mock_restart_deps(monkeypatch)
    monkeypatch.setattr(dictation, "_session_is_interactive", lambda: False)
    monkeypatch.setattr(
        dictation.config, "get",
        lambda k: True if k == "dictation_auto_restart_enabled" else None,
    )
    dictation.recording = dictation.hands_free_active = False
    dictation.brain_note_active = dictation.private_active = False
    dictation._last_auto_restart_at = 0.0
    assert dictation._restart_flow_process("x") is False
    # El boton manual del tray (force=True) lo pide el usuario a mano viendo
    # su propia pantalla - sigue funcionando aunque la sesion (segun la
    # heuristica de foreground window) parezca no interactiva.
    assert dictation._restart_flow_process("x", force=True) is True


def test_restart_proceeds_when_session_is_interactive(monkeypatch):
    """Uso normal: el usuario esta mirando otra ventana maximizada (no Plainspoken).
    Esa ventana TIENE foco, asi que la sesion cuenta como interactiva y un
    hook realmente muerto sigue escalando a reinicio como siempre."""
    _mock_restart_deps(monkeypatch)
    monkeypatch.setattr(
        dictation.config, "get",
        lambda k: True if k == "dictation_auto_restart_enabled" else None,
    )
    dictation.recording = dictation.hands_free_active = False
    dictation.brain_note_active = dictation.private_active = False
    dictation._last_auto_restart_at = 0.0
    assert dictation._restart_flow_process("x") is True
