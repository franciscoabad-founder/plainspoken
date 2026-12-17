import threading
import time as _time

import numpy as np
import pytest
from app import dictation


class FakeSD:
    def __init__(self, devices, default_input_index):
        self._devices = devices
        self._default_input_index = default_input_index

    def query_devices(self, index=None, kind=None):
        if kind == "input" and index is None:
            return self._devices[self._default_input_index]
        if index is None:
            return self._devices
        return self._devices[index]


@pytest.fixture
def fake_devices(monkeypatch):
    devices = [
        {"name": "Microphone (Yeti Classic)", "max_input_channels": 1},
        {"name": "Microphone Array (Realtek)", "max_input_channels": 2},
        {"name": "Speakers (Realtek)", "max_input_channels": 0},
    ]
    monkeypatch.setattr(dictation, "sd", FakeSD(devices, 0))
    return devices


def test_picks_configured_backup(fake_devices, monkeypatch):
    monkeypatch.setattr(dictation.config, "get",
                        lambda k: "Microphone Array (Realtek)"
                        if k == "dictation_backup_mic_name" else None)
    assert dictation._pick_replacement_mic("Microphone (Yeti Classic)") == 1


def test_falls_back_to_first_other_input(fake_devices, monkeypatch):
    monkeypatch.setattr(dictation.config, "get", lambda k: "")
    assert dictation._pick_replacement_mic("Microphone (Yeti Classic)") == 1


def test_prefers_system_default_over_arbitrary_first(monkeypatch):
    # Sin backup configurado, y el default de Windows (indice 1) NO es el mic
    # muerto: debe elegirse el default, no simplemente el primer input libre.
    devices = [
        {"name": "Microphone (Yeti Classic)", "max_input_channels": 1},
        {"name": "Headset Mic (USB)", "max_input_channels": 1},
        {"name": "Microphone Array (Realtek)", "max_input_channels": 2},
    ]
    monkeypatch.setattr(dictation, "sd", FakeSD(devices, default_input_index=2))
    monkeypatch.setattr(dictation.config, "get", lambda k: "")
    assert dictation._pick_replacement_mic("Microphone (Yeti Classic)") == 2


def test_ignores_backup_equal_to_dead_device(monkeypatch):
    devices = [
        {"name": "Microphone (Yeti Classic)", "max_input_channels": 1},
        {"name": "Microphone Array (Realtek)", "max_input_channels": 2},
    ]
    monkeypatch.setattr(dictation, "sd", FakeSD(devices, default_input_index=0))
    monkeypatch.setattr(dictation.config, "get",
                        lambda k: "Microphone (Yeti Classic)"
                        if k == "dictation_backup_mic_name" else None)
    # el backup configurado es justo el que se murio -> saltarlo, no devolverlo
    assert dictation._pick_replacement_mic("Microphone (Yeti Classic)") == 1


def test_returns_none_when_only_dead_device(monkeypatch):
    monkeypatch.setattr(dictation, "sd",
                        FakeSD([{"name": "Microphone (Yeti Classic)", "max_input_channels": 1}], 0))
    monkeypatch.setattr(dictation.config, "get", lambda k: "")
    assert dictation._pick_replacement_mic("Microphone (Yeti Classic)") is None


def test_names_match_handles_mme_31_char_truncation():
    # sd.query_devices() (PortAudio/MME en Windows) trunca nombres a 31
    # caracteres; config.get("dictation_backup_mic_name") puede traer el
    # nombre completo (elegido en Settings via recorder.list_devices(), que
    # es WASAPI via soundcard, sin truncar).
    full_name = "Micrófono (Realtek(R) Audio) Extended Name"
    truncated = full_name[:31]
    assert len(truncated) == 31
    assert dictation._names_match(truncated, full_name) is True
    assert dictation._names_match(full_name, truncated) is True
    assert dictation._names_match("Otro dispositivo", full_name) is False
    assert dictation._names_match(None, full_name) is False
    assert dictation._names_match(full_name, None) is False


def test_picks_configured_backup_when_truncated_in_device_list(monkeypatch):
    # Important 5: el device en sd.query_devices() viene truncado a 31 chars,
    # pero dictation_backup_mic_name trae el nombre WASAPI completo. Con
    # comparacion exacta esto nunca matchea; con match por prefijo si.
    full_name = "Micrófono (Realtek(R) Audio) Extended Name"
    truncated = full_name[:31]
    devices = [
        {"name": "Microphone (Yeti Classic)", "max_input_channels": 1},
        {"name": truncated, "max_input_channels": 2},
    ]
    monkeypatch.setattr(dictation, "sd", FakeSD(devices, default_input_index=0))
    monkeypatch.setattr(dictation.config, "get",
                        lambda k: full_name if k == "dictation_backup_mic_name" else None)
    assert dictation._pick_replacement_mic("Microphone (Yeti Classic)") == 1


def test_start_recording_increments_generation(monkeypatch):
    monkeypatch.setattr(dictation, "_prepare_stream", lambda: None)

    class DummyStream:
        def start(self): pass
        def stop(self): pass
        def close(self): pass

    monkeypatch.setattr(dictation.sd, "InputStream",
                        lambda **kw: DummyStream(), raising=False)
    dictation._prepared_stream = None
    dictation.overlay = None
    monkeypatch.setattr(dictation.config, "get", lambda k: {
        "streaming_preview_enabled": False, "stt_provider": "local",
        "dictation_audio_stall_seconds": 2.5,
    }.get(k))

    before = dictation._record_gen
    dictation.start_recording()
    try:
        assert dictation._record_gen == before + 1
    finally:
        dictation.recording = False
        dictation.stop_recording()
        wd = dictation._audio_watchdog
        assert wd is None


def test_fail_recording_saves_wav_and_inbox_row(tmp_path, monkeypatch):
    monkeypatch.setattr(dictation.config, "RECORDINGS_DIR", tmp_path)
    monkeypatch.setattr(dictation, "audio_frames", [np.zeros(16000, dtype="int16")])
    dictation._record_started_at = _time.time() - 5
    rows = []
    monkeypatch.setattr(dictation, "_save_to_inbox", lambda *a, **k: rows.append((a, k)))
    monkeypatch.setattr(dictation, "process_audio", lambda b: None)
    beeps = []
    monkeypatch.setattr(dictation, "_beep", lambda: beeps.append(1))
    dictation.overlay = None
    dictation.recording = True
    dictation._audio_watchdog = None

    dictation._fail_recording("mic_stall")

    assert dictation.recording is False
    assert len(list(tmp_path.glob("dictation-*.wav"))) == 1
    for _ in range(200):
        if rows:
            break
        _time.sleep(0.01)
    assert rows
    # The first element of args is an InboxItem which has was_pasted and source
    item = rows[0][0][0]
    assert item.was_pasted is False
    assert item.source == "dictation_error"
    assert beeps == [1]


def test_fail_recording_is_idempotent_ish(tmp_path, monkeypatch):
    monkeypatch.setattr(dictation.config, "RECORDINGS_DIR", tmp_path)
    monkeypatch.setattr(dictation, "audio_frames", [np.zeros(16000, dtype="int16")])
    dictation._record_started_at = _time.time() - 5
    monkeypatch.setattr(dictation, "_save_to_inbox", lambda *a, **k: None)
    monkeypatch.setattr(dictation, "process_audio", lambda b: None)
    monkeypatch.setattr(dictation, "_beep", lambda: None)
    dictation.overlay = None
    dictation.recording = True
    dictation._audio_watchdog = None

    dictation._fail_recording("mic_stall")
    dictation._fail_recording("mic_stall")  # segunda llamada: no revienta

    assert dictation.recording is False
    assert len(list(tmp_path.glob("dictation-*.wav"))) == 1


def test_on_stall_swaps_then_fails_after_two_tries(monkeypatch):
    tries = []
    monkeypatch.setattr(dictation, "_swap_recording_device",
                        lambda my_gen=None: (tries.append(1), False)[1])
    failed = []
    monkeypatch.setattr(dictation, "_fail_recording",
                        lambda reason, my_gen=None: failed.append(reason))
    dictation._swaps_this_recording = 0
    dictation._audio_watchdog = None
    dictation.recording = True

    dictation._on_audio_stall()
    dictation._on_audio_stall()
    dictation._on_audio_stall()

    assert len(tries) == 2
    assert failed == ["mic_stall"]


def test_on_stall_generation_changed_mid_swap_no_rearm_no_fail(monkeypatch):
    # El swap tarda (dispositivo trabado); mientras corre el usuario solta el
    # PTT y arranca otra grabacion -> _record_gen cambia. Al volver, el handler
    # NO re-arma el watchdog ni corta la grabacion nueva.
    dictation._record_gen = 5
    dictation.recording = True
    dictation._swaps_this_recording = 0

    def slow_swap(my_gen=None):
        dictation._record_gen = 6  # otra grabacion empezo
        return True
    monkeypatch.setattr(dictation, "_swap_recording_device", slow_swap)

    failed = []
    monkeypatch.setattr(dictation, "_fail_recording",
                        lambda reason, my_gen=None: failed.append(reason))

    rearmed = []

    class WD:
        def start(self, **kw):
            rearmed.append(kw)
        def stop(self):
            pass
    dictation._audio_watchdog = WD()

    dictation._on_audio_stall()

    assert failed == []
    assert rearmed == []
    dictation._audio_watchdog = None


def test_swap_recording_device_stale_generation_does_not_assign_stream(monkeypatch, fake_devices):
    # new_stream.start() "tarda" y para cuando vuelve la generacion cambio:
    # el stream nuevo se cierra y el global `stream` no se toca.
    monkeypatch.setattr(dictation.config, "get", lambda k: "")
    dictation._record_gen = 3
    dictation.recording = True
    dictation._swaps_this_recording = 1
    dictation._current_mic_name = "Microphone (Yeti Classic)"
    dictation.stream = None

    made = []
    closed = []

    class NewStream:
        def start(self):
            dictation._record_gen = 4  # cambio mientras "arrancaba"
        def stop(self):
            closed.append("stop")
        def close(self):
            closed.append("close")

    def _mk(**kw):
        s = NewStream()
        made.append(s)
        return s

    monkeypatch.setattr(dictation.sd, "InputStream", _mk, raising=False)

    ok = dictation._swap_recording_device(my_gen=3)

    assert ok is False
    assert closed == ["stop", "close"]
    assert dictation.stream is not made[0]  # no se instalo el stream stale
    dictation._current_mic_name = None


def test_swap_recording_device_stale_call_does_not_close_new_recordings_stream(monkeypatch):
    # Review finding (Important 2): el swap viejo (generacion 3) cerraba el
    # stream del global `stream` ANTES de chequear la generacion. Si para
    # cuando corre ya arranco otra grabacion (generacion 4) que instalo su
    # propio stream ahi, el swap viejo lo pisaba y cerraba un stream que no es
    # suyo. El fix mueve el chequeo de generacion ANTES de tocar el stream.
    dictation._record_gen = 4  # otra grabacion ya arranco mientras tanto
    dictation.recording = True

    events = []

    class NewRecordingStream:
        def stop(self):
            events.append("stop")

        def close(self):
            events.append("close")

    current_stream = NewRecordingStream()
    dictation.stream = current_stream
    dictation._current_mic_name = "Microphone (Yeti Classic)"

    try:
        ok = dictation._swap_recording_device(my_gen=3)  # generacion vieja

        assert ok is False
        assert events == []  # el stream de la grabacion NUEVA no se toco
        assert dictation.stream is current_stream  # sigue siendo el mismo objeto
    finally:
        dictation.stream = None
        dictation._current_mic_name = None
        dictation.recording = False


def test_swap_recording_device_does_not_hold_lock_during_close(monkeypatch, fake_devices):
    # Mismo patron de bug que _fail_recording (Important 3): el cierre del
    # stream muerto es una llamada bloqueante y no debe correr bajo `lock`.
    monkeypatch.setattr(dictation.config, "get", lambda k: "")
    dictation._record_gen = 1
    dictation.recording = True
    dictation._current_mic_name = "Microphone (Yeti Classic)"

    close_started = threading.Event()
    release_close = threading.Event()

    class SlowDeadStream:
        def stop(self):
            pass

        def close(self):
            close_started.set()
            release_close.wait(timeout=2.0)

    dictation.stream = SlowDeadStream()

    class DummyNewStream:
        def start(self):
            pass

        def stop(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(dictation.sd, "InputStream", lambda **kw: DummyNewStream(), raising=False)

    t = threading.Thread(target=dictation._swap_recording_device, args=(1,), daemon=True)
    t.start()
    try:
        assert close_started.wait(timeout=2.0), "_swap_recording_device nunca llego a stream.close()"
        got = dictation.lock.acquire(timeout=1.0)
        assert got, "_swap_recording_device sostiene el lock durante stream.close() bloqueante"
        dictation.lock.release()
    finally:
        release_close.set()
        t.join(timeout=2.0)
        dictation.stream = None
        dictation._current_mic_name = None
        dictation.recording = False


class _FakeOverlay:
    def __init__(self):
        self.results = []

    def show_result(self, msg):
        self.results.append(msg)

    def show_processing(self):
        pass


def test_fail_recording_private_mode_leaves_no_trace(tmp_path, monkeypatch):
    monkeypatch.setattr(dictation.config, "RECORDINGS_DIR", tmp_path)
    monkeypatch.setattr(dictation, "audio_frames", [np.zeros(16000, dtype="int16")])
    dictation._record_started_at = _time.time() - 5
    rows = []
    monkeypatch.setattr(dictation, "_save_to_inbox", lambda *a, **k: rows.append((a, k)))
    calls = []
    monkeypatch.setattr(dictation, "process_audio", lambda b: calls.append("normal"))
    monkeypatch.setattr(dictation, "process_audio_brain_note", lambda b: calls.append("brain"))
    monkeypatch.setattr(dictation, "process_audio_private", lambda b: calls.append("private"))
    monkeypatch.setattr(dictation, "_beep", lambda: None)
    ov = _FakeOverlay()
    dictation.overlay = ov
    dictation.stream = None
    dictation.recording = True
    dictation.private_active = True
    dictation._audio_watchdog = None

    dictation._fail_recording("mic_stall")

    _time.sleep(0.05)
    assert dictation.recording is False
    assert dictation.private_active is False
    assert list(tmp_path.glob("dictation-*.wav")) == []
    assert rows == []
    assert calls == []
    assert ov.results and "privado" in ov.results[0].lower()
    # Minor: el path privado tambien debe soltar los frames capturados (nada
    # sensible debe quedar en RAM despues de un dictado privado cortado).
    assert dictation.audio_frames == []


def test_fail_recording_brain_note_routes_to_brain_note(tmp_path, monkeypatch):
    monkeypatch.setattr(dictation.config, "RECORDINGS_DIR", tmp_path)
    monkeypatch.setattr(dictation, "audio_frames", [np.zeros(16000, dtype="int16")])
    dictation._record_started_at = _time.time() - 5
    rows = []
    monkeypatch.setattr(dictation, "_save_to_inbox", lambda *a, **k: rows.append((a, k)))
    calls = []
    monkeypatch.setattr(dictation, "process_audio", lambda b: calls.append("normal"))
    monkeypatch.setattr(dictation, "process_audio_brain_note", lambda b: calls.append("brain"))
    monkeypatch.setattr(dictation, "_beep", lambda: None)
    dictation.overlay = None
    dictation.stream = None
    dictation.recording = True
    dictation.brain_note_active = True
    dictation._audio_watchdog = None

    dictation._fail_recording("mic_stall")

    for _ in range(200):
        if calls:
            break
        _time.sleep(0.01)
    assert calls == ["brain"]
    assert len(list(tmp_path.glob("dictation-*.wav"))) == 1


def test_fail_recording_closes_stream(tmp_path, monkeypatch):
    monkeypatch.setattr(dictation.config, "RECORDINGS_DIR", tmp_path)
    monkeypatch.setattr(dictation, "audio_frames", [])
    dictation._record_started_at = _time.time() - 5
    monkeypatch.setattr(dictation, "_save_to_inbox", lambda *a, **k: None)
    monkeypatch.setattr(dictation, "process_audio", lambda b: None)
    monkeypatch.setattr(dictation, "_beep", lambda: None)
    dictation.overlay = None
    dictation.recording = True
    dictation._audio_watchdog = None

    events = []

    class FakeStream:
        def stop(self):
            events.append("stop")

        def close(self):
            events.append("close")

    dictation.stream = FakeStream()

    dictation._fail_recording("mic_stall")

    assert events == ["stop", "close"]
    assert dictation.stream is None


def test_fail_recording_does_not_hold_lock_during_stream_close(tmp_path, monkeypatch):
    # Review finding (Important 3): _fail_recording sostenia `lock` durante
    # stream.stop()/close() bloqueante. Si el device esta trabado, eso cuelga
    # el lock, y si el callback del hook de pynput lo necesita mientras tanto
    # Windows mata el hook (LowLevelHooksTimeout). El fix desconecta el stream
    # del global bajo lock y cierra afuera.
    monkeypatch.setattr(dictation.config, "RECORDINGS_DIR", tmp_path)
    monkeypatch.setattr(dictation, "audio_frames", [])
    dictation._record_started_at = _time.time() - 5
    monkeypatch.setattr(dictation, "_save_to_inbox", lambda *a, **k: None)
    monkeypatch.setattr(dictation, "process_audio", lambda b: None)
    monkeypatch.setattr(dictation, "_beep", lambda: None)
    dictation.overlay = None
    dictation.recording = True
    dictation._audio_watchdog = None

    close_started = threading.Event()
    release_close = threading.Event()

    class SlowStream:
        def stop(self):
            pass

        def close(self):
            close_started.set()
            release_close.wait(timeout=2.0)  # simula un close() colgado

    dictation.stream = SlowStream()

    t = threading.Thread(target=dictation._fail_recording, args=("mic_stall",), daemon=True)
    t.start()
    try:
        assert close_started.wait(timeout=2.0), "_fail_recording nunca llego a stream.close()"
        got = dictation.lock.acquire(timeout=1.0)
        assert got, "_fail_recording sostiene el lock durante stream.close() bloqueante"
        dictation.lock.release()
    finally:
        release_close.set()
        t.join(timeout=2.0)


def test_fail_recording_resets_mode_flags(tmp_path, monkeypatch):
    monkeypatch.setattr(dictation.config, "RECORDINGS_DIR", tmp_path)
    monkeypatch.setattr(dictation, "audio_frames", [])
    dictation._record_started_at = _time.time() - 5
    monkeypatch.setattr(dictation, "_save_to_inbox", lambda *a, **k: None)
    monkeypatch.setattr(dictation, "process_audio", lambda b: None)
    monkeypatch.setattr(dictation, "process_audio_brain_note", lambda b: None)
    monkeypatch.setattr(dictation, "_beep", lambda: None)
    dictation.overlay = None
    dictation.stream = None
    dictation.recording = True
    dictation.hands_free_active = True
    dictation.brain_note_active = True
    dictation.private_active = True
    dictation._audio_watchdog = None

    dictation._fail_recording("mic_stall")

    assert dictation.hands_free_active is False
    assert dictation.brain_note_active is False
    assert dictation.private_active is False


def test_on_stall_never_raises(monkeypatch):
    def boom(my_gen=None):
        raise RuntimeError("swap exploto")
    monkeypatch.setattr(dictation, "_swap_recording_device", boom)
    failed = []
    monkeypatch.setattr(dictation, "_fail_recording",
                        lambda reason, my_gen=None: failed.append(reason))
    dictation._swaps_this_recording = 0
    dictation._audio_watchdog = None
    dictation.recording = True

    dictation._on_audio_stall()  # no debe propagar

    assert failed == ["mic_stall"]


def test_on_stall_generation_check_and_increment_are_atomic(monkeypatch):
    # Minor: el chequeo de generacion y el incremento de _swaps_this_recording
    # deben pasar bajo el mismo lock. Simula que, exactamente durante la
    # llamada a _swap_recording_device (fuera del lock), otro thread cambia la
    # generacion: el rearme posterior no debe pisar la grabacion nueva.
    dictation._record_gen = 10
    dictation.recording = True
    dictation._swaps_this_recording = 0
    dictation._audio_watchdog = None

    def fake_swap(my_gen=None):
        assert my_gen == 10
        dictation._record_gen = 11  # otra grabacion arranco mientras "swapeaba"
        return True

    monkeypatch.setattr(dictation, "_swap_recording_device", fake_swap)
    failed = []
    monkeypatch.setattr(dictation, "_fail_recording",
                        lambda reason, my_gen=None: failed.append(reason))

    dictation._on_audio_stall()

    assert dictation._swaps_this_recording == 1  # se incremento una sola vez
    assert failed == []  # no corta una grabacion que ya no es la suya
    dictation._record_gen = 0


def test_stop_recording_resets_swap_counter(monkeypatch):
    # Minor: _swaps_this_recording solo se limpiaba en start_recording; sin
    # limpiarlo tambien en stop_recording, una grabacion que hizo swaps deja
    # el contador alto y la proxima grabacion arranca ya cerca del limite.
    monkeypatch.setattr(dictation, "_prepare_stream", lambda: None)
    dictation._swaps_this_recording = 2
    dictation.recording = True
    dictation.stream = None
    dictation._audio_watchdog = None
    monkeypatch.setattr(dictation, "audio_frames", [])

    dictation.stop_recording()

    assert dictation._swaps_this_recording == 0


def test_fail_recording_resets_swap_counter(tmp_path, monkeypatch):
    # Minor: mismo reset que stop_recording, para el corte por caida de mic.
    monkeypatch.setattr(dictation.config, "RECORDINGS_DIR", tmp_path)
    monkeypatch.setattr(dictation, "audio_frames", [])
    dictation._record_started_at = _time.time() - 5
    monkeypatch.setattr(dictation, "_save_to_inbox", lambda *a, **k: None)
    monkeypatch.setattr(dictation, "process_audio", lambda b: None)
    monkeypatch.setattr(dictation, "_beep", lambda: None)
    dictation.overlay = None
    dictation.stream = None
    dictation.recording = True
    dictation._swaps_this_recording = 2
    dictation._audio_watchdog = None

    dictation._fail_recording("mic_stall")

    assert dictation._swaps_this_recording == 0
