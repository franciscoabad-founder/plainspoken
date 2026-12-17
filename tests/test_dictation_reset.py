"""Tests del reset del listener de dictado (hotkey de pynput).

Cubre el fallo que dejaba el push-to-talk muerto hasta reiniciar Plainspoken entero:
el listener de pynput puede quedar sin recibir eventos (Windows suelta el
low-level hook) sin que el objeto muera - hace falta poder recrearlo.

La maquina de estado del modelo Whisper (reload_model/ensure_model_async/
unload_model) vive ahora en app/stt/local_whisper.py y se prueba en
tests/test_stt_local_whisper.py. Este archivo solo mockea
whisper_service.ensure_model_async como dependencia externa de
reset_dictation(), no prueba su implementacion.
"""
import time
from unittest.mock import MagicMock, patch

import pytest

from app import whisper_service


# ---------------------------------------------------------------------------
# dictation: reset del listener
# ---------------------------------------------------------------------------
@pytest.fixture
def dictation():
    from app import dictation as d

    d._listener = None
    d._listener_verified = None
    d._listener_verified_at = 0.0
    d._last_key_event_ts = 0.0
    d.recording = False
    d.hands_free_active = False
    d.brain_note_active = False
    d.private_active = False
    d._hf_triggered = False
    d._brain_triggered = False
    d._private_triggered = False
    d._ptt_start_timer = None
    d.keys_pressed = set()
    yield d
    d._listener = None
    d._listener_verified = None
    d._listener_verified_at = 0.0
    d._last_key_event_ts = 0.0


@pytest.fixture
def no_real_key_injection(dictation):
    """La mayoria de los tests de reset_dictation() no les importa la
    verificacion en si - solo que el listener se haya recreado. Sin este
    patch, reset_dictation() de verdad manda un F24 al sistema operativo y
    espera hasta 1.5s por evento, lo que es lento y hace ruido en CI. Simula
    una verificacion exitosa e instantanea."""
    with patch.object(dictation, "_verify_listener", return_value=True):
        yield


def test_reset_dictation_starts_a_listener_when_none_exists(dictation, no_real_key_injection):
    fake_listener = MagicMock()
    fake_listener.running = True

    with patch.object(dictation, "_make_listener", return_value=fake_listener), \
         patch.object(whisper_service, "ensure_model_async", return_value=True):
        result = dictation.reset_dictation()

    fake_listener.start.assert_called_once()
    assert result["listener_alive"] is True
    assert dictation._listener is fake_listener


def test_reset_dictation_stops_the_previous_listener(dictation, no_real_key_injection):
    old = MagicMock()
    old.running = True
    dictation._listener = old

    new = MagicMock()
    new.running = True

    with patch.object(dictation, "_make_listener", return_value=new), \
         patch.object(whisper_service, "ensure_model_async", return_value=True):
        dictation.reset_dictation()

    old.stop.assert_called_once()
    old.join.assert_called_once()
    assert dictation._listener is new


def test_reset_dictation_survives_a_listener_that_fails_to_stop(dictation, no_real_key_injection):
    """Un listener con el hook ya muerto puede reventar al pararlo: no debe
    impedir que se cree el nuevo."""
    old = MagicMock()
    old.stop.side_effect = RuntimeError("hook already gone")
    dictation._listener = old

    new = MagicMock()
    new.running = True

    with patch.object(dictation, "_make_listener", return_value=new), \
         patch.object(whisper_service, "ensure_model_async", return_value=True):
        result = dictation.reset_dictation()

    assert dictation._listener is new
    assert result["listener_alive"] is True


def test_reset_dictation_survives_a_previous_listener_stuck_joining(dictation, no_real_key_injection):
    """join() con timeout: un thread viejo trabado no debe colgar el reset."""
    old = MagicMock()
    old.join.side_effect = lambda timeout=None: None  # vuelve enseguida, sigue "vivo"
    old.is_alive.return_value = True
    dictation._listener = old

    new = MagicMock()
    new.running = True

    with patch.object(dictation, "_make_listener", return_value=new), \
         patch.object(whisper_service, "ensure_model_async", return_value=True):
        result = dictation.reset_dictation()

    assert dictation._listener is new
    assert result["listener_alive"] is True


def test_reset_dictation_clears_stuck_recording_state(dictation, no_real_key_injection):
    """Si una grabacion quedo colgada, el reset la limpia: si no, el guard
    `not recording` de on_press bloquea todo dictado futuro."""
    dictation.recording = True
    dictation.hands_free_active = True
    dictation._hf_triggered = True
    dictation.keys_pressed = {"ctrl"}

    fake_listener = MagicMock()
    fake_listener.running = True

    with patch.object(dictation, "_make_listener", return_value=fake_listener), \
         patch.object(dictation, "stop_recording", return_value=None) as stop_spy, \
         patch.object(whisper_service, "ensure_model_async", return_value=True):
        dictation.reset_dictation()

    stop_spy.assert_called_once()
    assert dictation.recording is False
    assert dictation.hands_free_active is False
    assert dictation._hf_triggered is False
    assert dictation.keys_pressed == set()


def test_reset_dictation_bumps_record_generation(dictation, no_real_key_injection):
    """Minor: reset_dictation debe invalidar cualquier _on_audio_stall en
    vuelo de la grabacion que descarta - _audio_watchdog.stop() es
    fire-and-forget (no hace join), asi que un callback que ya paso su propio
    chequeo de generacion podria seguir corriendo y pisar el estado que el
    reset esta por dejar limpio."""
    before = dictation._record_gen
    fake_listener = MagicMock()
    fake_listener.running = True

    with patch.object(dictation, "_make_listener", return_value=fake_listener), \
         patch.object(whisper_service, "ensure_model_async", return_value=True):
        dictation.reset_dictation()

    assert dictation._record_gen == before + 1


def test_reset_dictation_kicks_the_model_load(dictation, no_real_key_injection):
    fake_listener = MagicMock()
    fake_listener.running = True

    with patch.object(dictation, "_make_listener", return_value=fake_listener), \
         patch.object(whisper_service, "ensure_model_async", return_value=True) as ensure:
        dictation.reset_dictation()

    ensure.assert_called_once()


# ---------------------------------------------------------------------------
# dictation: verificacion activa del listener (inyeccion de F24)
#
# El bug que esto cubre: `listener.running` se pone en True al arrancar el
# thread de pynput y pynput nunca lo limpia solo. Windows puede soltar el
# low-level keyboard hook por su cuenta (LowLevelHooksTimeout, cambios de
# sesion) sin que el thread se entere, y en ese estado "running" sigue en
# True aunque el hotkey ya no responda a nada. El boton "Reiniciar dictado"
# necesita poder distinguir "el thread vive" de "el hook de verdad funciona".
# ---------------------------------------------------------------------------
def test_verify_listener_false_if_no_listener():
    from app import dictation as d
    d._listener = None
    assert d._verify_listener() is False


def test_verify_listener_false_if_listener_not_running():
    from app import dictation as d
    dead = MagicMock()
    dead.running = False
    d._listener = dead
    assert d._verify_listener() is False


def test_verify_listener_true_when_key_event_arrives(dictation):
    """Simula el caso sano: la tecla inyectada le llega a on_press/on_release."""
    alive = MagicMock()
    alive.running = True
    dictation._listener = alive

    fake_controller = MagicMock()

    def fake_press(key):
        dictation._last_key_event_ts = time.time()

    fake_controller.press.side_effect = fake_press

    with patch.object(dictation.keyboard, "Controller", return_value=fake_controller):
        # We also need to mock keyboard.Key to avoid AttributeError on non-Windows platforms
        with patch.object(dictation.keyboard, "Key", create=True):
            assert dictation._verify_listener(timeout=1.0) is True


def test_verify_listener_false_when_hook_never_delivers_events(dictation):
    """El caso que este chequeo existe para atrapar: el thread esta vivo,
    pynput lo cree 'running', pero Windows le solto el hook y ningun evento
    llega. timeout chico para no pagar 1.5s reales en cada corrida de CI."""
    alive = MagicMock()
    alive.running = True
    dictation._listener = alive

    fake_controller = MagicMock()  # press/release no mueven _last_key_event_ts

    with patch.object(dictation.keyboard, "Controller", return_value=fake_controller):
        assert dictation._verify_listener(timeout=0.15) is False


def test_verify_listener_false_if_injection_raises(dictation):
    """Una falla al inyectar (p.ej. sin sesion de escritorio activa) se
    reporta como "no verificado", nunca como excepcion que tumbe el reset."""
    alive = MagicMock()
    alive.running = True
    dictation._listener = alive

    with patch.object(dictation.keyboard, "Controller", side_effect=RuntimeError("no display")):
        assert dictation._verify_listener() is False


def test_reset_dictation_reports_verified_when_hook_responds(dictation):
    fake_listener = MagicMock()
    fake_listener.running = True

    with patch.object(dictation, "_make_listener", return_value=fake_listener), \
         patch.object(dictation, "_verify_listener", return_value=True) as verify, \
         patch.object(whisper_service, "ensure_model_async", return_value=True):
        result = dictation.reset_dictation()

    verify.assert_called_once()
    assert result["listener_verified"] is True
    assert dictation._listener_verified is True


def test_reset_dictation_reports_unverified_when_hook_stays_deaf(dictation):
    """El caso real que motivo esto: el listener se recrea (thread vivo,
    listener_alive=True) pero no responde a nada. El reset tiene que poder
    decir eso en vez de reportar exito."""
    fake_listener = MagicMock()
    fake_listener.running = True

    with patch.object(dictation, "_make_listener", return_value=fake_listener), \
         patch.object(dictation, "_verify_listener", return_value=False), \
         patch.object(dictation, "_restart_flow_process", return_value=False) as restart, \
         patch.object(whisper_service, "ensure_model_async", return_value=True):
        result = dictation.reset_dictation(allow_restart_escalation=True)

    # Listener recreado pero sordo: el reset (path del watchdog) escala a
    # reinicio del proceso.
    restart.assert_called_once()
    assert result["restart_recommended"] is True
    assert result["listener_alive"] is True     # el thread SI esta vivo...
    assert result["listener_verified"] is False  # ...pero no responde
    assert dictation._listener_verified is False


def test_reset_dictation_skips_verification_when_listener_creation_failed(dictation):
    """Sin listener no hay nada que verificar: no tiene sentido inyectar una
    tecla contra un listener que no existe."""
    with patch.object(dictation, "_make_listener", side_effect=RuntimeError("boom")), \
         patch.object(dictation, "_verify_listener") as verify, \
         patch.object(whisper_service, "ensure_model_async", return_value=True):
        result = dictation.reset_dictation()

    verify.assert_not_called()
    assert result["listener_verified"] is False
    assert result["listener_error"] == "boom"


def test_dictation_status_reports_listener_and_model(dictation):
    fake_listener = MagicMock()
    fake_listener.running = True
    dictation._listener = fake_listener

    status = dictation.dictation_status()

    assert status["listener_alive"] is True
    assert "whisper" in status
    assert status["recording"] is False
    assert status["hotkey"] == "ctrl+alt"


def test_dictation_status_flags_a_dead_listener(dictation):
    dead = MagicMock()
    dead.running = False
    dictation._listener = dead

    assert dictation.dictation_status()["listener_alive"] is False


def test_dictation_status_verified_is_none_before_any_reset(dictation):
    """Nadie llamo a reset_dictation() en este proceso todavia: no hay que
    fingir un resultado, el panel debe poder distinguir 'nunca verificado' de
    'verificado y fallo'."""
    fake_listener = MagicMock()
    fake_listener.running = True
    dictation._listener = fake_listener

    status = dictation.dictation_status()
    assert status["listener_verified"] is None
    assert status["listener_verified_seconds_ago"] is None


def test_dictation_status_reflects_last_verification(dictation, no_real_key_injection):
    fake_listener = MagicMock()
    fake_listener.running = True

    with patch.object(dictation, "_make_listener", return_value=fake_listener), \
         patch.object(whisper_service, "ensure_model_async", return_value=True):
        dictation.reset_dictation()

    status = dictation.dictation_status()
    assert status["listener_verified"] is True
    assert status["listener_verified_seconds_ago"] is not None
    assert status["listener_verified_seconds_ago"] < 5
