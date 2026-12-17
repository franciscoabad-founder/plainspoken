import threading
import time

import pytest

from app import dictation


@pytest.fixture(autouse=True)
def _reset_state_sane_globals():
    """Estos tests mutan globals del modulo dictation. Sin resetear, el estado
    se filtra a tests posteriores (orden-dependiente y fragil)."""
    saved = {
        k: getattr(dictation, k)
        for k in (
            "_ptt_start_timer", "_ptt_timer_started_at", "recording", "stream",
            "_last_key_event_ts", "_record_started_at",
            "_consecutive_dropped_ptt",
            "hands_free_active", "brain_note_active", "private_active",
            "_mode_flag_set_at",
        )
    }
    saved_keys = set(dictation.keys_pressed)
    yield
    for k, v in saved.items():
        setattr(dictation, k, v)
    dictation.keys_pressed.clear()
    dictation.keys_pressed.update(saved_keys)


def test_clears_stuck_ptt_timer():
    t = threading.Timer(999, lambda: None)
    t.start()
    dictation._ptt_start_timer = t
    dictation._ptt_timer_started_at = time.time() - 10
    dictation.keys_pressed.clear()
    dictation.recording = False
    dictation.stream = None
    assert dictation._check_dictation_state_sane() == "state_fixed"
    assert dictation._ptt_start_timer is None
    t.join(1.0)  # cancel() avisa al thread; termina un instante despues
    assert not t.is_alive()  # se cancelo
    t.cancel()


def test_clears_dead_ptt_timer():
    t = threading.Timer(0.01, lambda: None)
    t.start()
    time.sleep(0.05)
    dictation._ptt_start_timer = t
    dictation._ptt_timer_started_at = time.time()  # recien, pero ya murio
    dictation.keys_pressed.clear()
    dictation.recording = False
    assert dictation._check_dictation_state_sane() == "state_fixed"
    assert dictation._ptt_start_timer is None


def test_clears_phantom_keys_pressed():
    dictation._ptt_start_timer = None
    dictation.keys_pressed.add("ctrl")
    dictation._last_key_event_ts = time.time() - 120
    dictation.recording = False
    assert dictation._check_dictation_state_sane() == "state_fixed"
    assert len(dictation.keys_pressed) == 0


def test_forces_recording_false_when_stream_none():
    dictation._ptt_start_timer = None
    dictation.keys_pressed.clear()
    dictation._last_key_event_ts = time.time()
    dictation.recording = True
    dictation.stream = None
    dictation._swaps_this_recording = 0  # sin swap en curso: es un huerfano real
    dictation._record_started_at = time.time() - 30  # grabacion vieja, sin stream
    assert dictation._check_dictation_state_sane() == "state_fixed"
    assert dictation.recording is False


def test_does_not_kill_a_recording_still_being_set_up():
    dictation._ptt_start_timer = None
    dictation.keys_pressed.clear()
    dictation._last_key_event_ts = time.time()
    dictation.recording = True
    dictation.stream = None
    dictation._record_started_at = time.time()  # start_recording recien empezo
    assert dictation._check_dictation_state_sane() == "ok"
    assert dictation.recording is True


def test_does_not_kill_recording_during_mic_swap():
    # Durante un swap el global `stream` queda transitoriamente en None: eso NO
    # es un huerfano y no debe cortarse la grabacion.
    dictation._ptt_start_timer = None
    dictation.keys_pressed.clear()
    dictation._last_key_event_ts = time.time()
    dictation.recording = True
    dictation.stream = None
    dictation._swaps_this_recording = 1
    dictation._record_started_at = time.time() - 30
    try:
        assert dictation._check_dictation_state_sane() == "ok"
        assert dictation.recording is True
    finally:
        dictation._swaps_this_recording = 0
        dictation.recording = False


def test_keeps_legit_pending_timer():
    t = threading.Timer(999, lambda: None)
    t.start()
    dictation._ptt_start_timer = t
    dictation._ptt_timer_started_at = time.time()  # recien armado, va a disparar
    dictation.keys_pressed.clear()
    dictation.recording = False
    dictation.stream = None
    assert dictation._check_dictation_state_sane() == "ok"
    assert dictation._ptt_start_timer is t
    t.cancel()


def test_three_dropped_ptt_triggers_reset(monkeypatch):
    done = threading.Event()
    resets = []

    def _fake_reset(reason=""):
        resets.append(reason)
        done.set()

    monkeypatch.setattr(dictation, "reset_dictation", _fake_reset)
    dictation._consecutive_dropped_ptt = 0
    for _ in range(3):
        dictation._note_dropped_ptt()
    assert done.wait(2.0), "reset_dictation no se llamo"
    assert resets == ["3 PTT sin audio"]
    assert dictation._consecutive_dropped_ptt == 0


def test_successful_ptt_resets_drop_counter():
    dictation._consecutive_dropped_ptt = 2
    dictation._note_successful_ptt()
    assert dictation._consecutive_dropped_ptt == 0


def test_resets_stuck_mode_flag_without_recording():
    # Caso huerfano real: un modo (privado/manos libres/nota) se prendio hace
    # rato (_mode_flag_set_at viejo) y el thread de start_recording nunca puso
    # recording=True (aborto temprano, ej. mic no disponible) - nadie lo apaga
    # y queda pegado en True para siempre, bloqueando _start_ptt_delayed
    # (exige los 4 flags en False). El repair debe seguir arreglando esto.
    dictation._ptt_start_timer = None
    dictation.keys_pressed.clear()
    dictation._last_key_event_ts = time.time()
    dictation.recording = False
    dictation.stream = None
    dictation.private_active = True
    dictation._mode_flag_set_at = time.time() - 30  # se prendio hace rato, sin recording
    dictation._record_started_at = time.time() - 300  # de una grabacion mucho mas vieja
    assert dictation._check_dictation_state_sane() == "state_fixed"
    assert dictation.private_active is False


def test_does_not_reset_mode_flag_for_a_recording_still_starting_up():
    # Ventana real de la race (Important B / task-12c-fixes.md): on_press
    # acaba de prender el flag (_mode_flag_set_at reciente) pero el thread de
    # start_recording todavia no corrio, asi que _record_started_at sigue
    # siendo el de la grabacion ANTERIOR (vieja) o directamente 0 (nunca hubo
    # una previa). El bug original usaba _record_started_at como guard, asi
    # que este escenario lo tumbaba erroneamente - con audio "privado"
    # terminando pegado/guardado/procesado. El repair NO debe apagar el flag.
    dictation._ptt_start_timer = None
    dictation.keys_pressed.clear()
    dictation._last_key_event_ts = time.time()
    dictation.recording = False
    dictation.stream = None
    dictation.private_active = True
    dictation._mode_flag_set_at = time.time()  # on_press recien prendio el flag
    dictation._record_started_at = time.time() - 300  # grabacion anterior, vieja
    assert dictation._check_dictation_state_sane() == "ok"
    assert dictation.private_active is True


def test_does_not_reset_mode_flag_when_never_recorded_before():
    # Misma ventana que arriba, pero simulando que nunca hubo una grabacion
    # previa en este proceso (_record_started_at en su default 0.0/None). El
    # guard viejo (`_record_started_at is None or time.time() - ... > 10.0`)
    # trataba 0.0 como "hace mucho" y tumbaba el flag igual.
    dictation._ptt_start_timer = None
    dictation.keys_pressed.clear()
    dictation._last_key_event_ts = time.time()
    dictation.recording = False
    dictation.stream = None
    dictation.brain_note_active = True
    dictation._mode_flag_set_at = time.time()
    dictation._record_started_at = 0.0
    assert dictation._check_dictation_state_sane() == "ok"
    assert dictation.brain_note_active is True


def test_still_resets_orphan_mode_flag_long_after_it_was_set():
    # Confirma que el repair sigue funcionando para el caso huerfano genuino:
    # el modo lleva mucho tiempo prendido (_mode_flag_set_at viejo) y no hay
    # recording - no es una grabacion arrancando, es un flag que quedo pegado.
    dictation._ptt_start_timer = None
    dictation.keys_pressed.clear()
    dictation._last_key_event_ts = time.time()
    dictation.recording = False
    dictation.stream = None
    dictation.hands_free_active = True
    dictation._mode_flag_set_at = time.time() - 15  # prendido hace mas de 10s
    dictation._record_started_at = time.time()  # incluso si esto es reciente...
    assert dictation._check_dictation_state_sane() == "state_fixed"
    assert dictation.hands_free_active is False


def test_sane_state_returns_ok():
    dictation._ptt_start_timer = None
    dictation.keys_pressed.clear()
    dictation._last_key_event_ts = time.time()
    dictation.recording = False
    assert dictation._check_dictation_state_sane() == "ok"
