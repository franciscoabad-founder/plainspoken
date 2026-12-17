"""Mejoras copiadas de Handy (16-dic-2026): H1 detector de voz Silero, H2 aviso
de ventana de administrador, H3 Esc cancela, H4 overlay con el primer audio.
Sin red real y sin sleeps largos."""
import io
import threading
import time
import wave

import numpy as np
import pytest

import config
from app import dictation as d
from app import live_learning, paste_service, whisper_service
from app.stt import hallucination, vad


def _cfg(monkeypatch, **vals):
    monkeypatch.setattr(config, "get", lambda k, default=None: vals.get(k, default))


def _wav(samples: np.ndarray, sr: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.astype(np.int16).tobytes())
    return buf.getvalue()


class FakeOverlay:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def _f(*a, **k):
            self.calls.append((name, a, k))
        return _f

    def names(self):
        return [c[0] for c in self.calls]


# ---------------------------------------------------------------------------
# H1: detector de voz
# ---------------------------------------------------------------------------
def test_int16_a_float32_entre_menos_uno_y_uno():
    x = np.array([-32768, 0, 32767], dtype=np.int16)
    f = vad.to_float32(x)
    assert f.dtype == np.float32 and f.min() == -1.0 and f.max() < 1.0


def test_margen_de_450ms_y_union_de_tramos():
    pad = int(0.45 * 16000)
    segs = vad._merge_padded([(16000, 20000), (25000, 30000), (100000, 101000)], 105000, pad)
    assert segs[0] == (16000 - pad, 30000 + pad)          # los dos primeros se unen
    assert segs[1] == (100000 - pad, 105000)              # recortado al final


def test_silencio_real_no_tiene_voz():
    res = vad.analyze_samples(np.zeros(16000 * 2, dtype=np.int16), 16000, 0.3)
    if res is None:
        pytest.skip("Silero/onnxruntime no disponible")
    assert res.has_speech is False and res.speech_seconds == 0.0


def test_recorte_quita_silencio_largo():
    data = np.arange(16000 * 10, dtype=np.int64) % 1000
    res = vad.VadResult(True, 1.0, 10.0, [(16000, 32000), (144000, 160000)])
    out = vad.trim_wav_bytes(_wav(data), res)
    with wave.open(io.BytesIO(out), "rb") as wf:
        assert wf.getnframes() == 32000


def test_recorte_no_vale_la_pena_si_ahorra_poco():
    data = np.zeros(16000 * 2, dtype=np.int16)
    res = vad.VadResult(True, 1.0, 2.0, [(0, 24000)])   # ahorra 0.5 s
    assert vad.trim_wav_bytes(_wav(data), res) is None


def test_bytes_que_no_son_wav_devuelven_none():
    assert vad.analyze_wav_bytes(b"RIFF-no-es-wav") is None


def test_carga_del_modelo_con_candado(monkeypatch):
    import faster_whisper.vad as fwv
    calls = []

    def slow_load():
        calls.append(1)
        time.sleep(0.05)
        return object()

    monkeypatch.setattr(fwv, "get_vad_model", slow_load)
    monkeypatch.setattr(vad, "_model", None)
    monkeypatch.setattr(vad, "_model_failed", False)
    ts = [threading.Thread(target=vad._get_model) for _ in range(5)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert calls == [1]


def test_si_silero_falla_devuelve_none(monkeypatch):
    monkeypatch.setattr(vad, "_model", None)
    monkeypatch.setattr(vad, "_model_failed", True)
    assert vad.analyze_samples(np.zeros(1600, dtype=np.int16)) is None


class StubRT:
    def __init__(self, text):
        self.text, self.cancelled, self.error = text, False, None
        self.released_at = None
        self.finished_at = None

    def finish(self, timeout=2.0):
        self.finished_at = time.monotonic()
        return self.text

    def cancel(self):
        self.cancelled = True


def _fake_vad(monkeypatch, result, delay=0.0):
    started = []

    def fake(audio_bytes, threshold=None):
        started.append(time.monotonic())
        if delay:
            time.sleep(delay)
        return result
    monkeypatch.setattr(vad, "analyze_wav_bytes", fake)
    return started


def _no_stt(monkeypatch):
    calls = []

    def fake(path, lang=None):
        with open(path, "rb") as f:
            calls.append((path, len(f.read())))
        return "texto groq", 0.3
    monkeypatch.setattr(whisper_service, "transcribe_audio", fake)
    return calls


def test_rt_sin_voz_descarta_el_texto_y_no_cae_a_groq(monkeypatch):
    _cfg(monkeypatch, vad_enabled=True, stt_provider="groq")
    _fake_vad(monkeypatch, vad.VadResult(False, 0.0, 1.0, []))
    calls = _no_stt(monkeypatch)
    rt = StubRT("Gracias.")
    text, _dur, path = d._transcribe_dictation("x.wav", b"\0" * 3244, rt)
    assert text == "" and path == "elevenlabs-rt" and calls == []


def test_rt_con_voz_respeta_un_gracias_dicho_de_verdad(monkeypatch):
    _cfg(monkeypatch, vad_enabled=True)
    _fake_vad(monkeypatch, vad.VadResult(True, 0.6, 1.0, [(0, 16000)]))
    text, _d, path = d._transcribe_dictation("x.wav", b"\0" * 3244, StubRT("Gracias."))
    assert text == "Gracias." and path == "elevenlabs-rt"


def test_rt_finish_no_espera_al_detector(monkeypatch):
    _cfg(monkeypatch, vad_enabled=True)
    monkeypatch.setattr(d, "VAD_JOIN_TIMEOUT", 0.05)
    started = _fake_vad(monkeypatch, vad.VadResult(False, 0.0, 1.0, []), delay=0.25)
    monkeypatch.setattr(hallucination, "voiced_seconds_wav", lambda p, **k: 2.0)
    rt = StubRT("hola mundo")
    t0 = time.monotonic()
    text, _d, _p = d._transcribe_dictation("x.wav", b"\0" * 3244, rt)
    # finish() corrio sin esperar al detector, y el detector lento (fuera de
    # presupuesto) cae al filtro por volumen, que dice que hay voz.
    assert rt.finished_at - t0 < 0.1
    assert started and text == "hola mundo"
    assert time.monotonic() - t0 < 0.2


def test_rt_detector_fallido_usa_filtro_por_volumen(monkeypatch):
    _cfg(monkeypatch, vad_enabled=True)
    _fake_vad(monkeypatch, None)
    monkeypatch.setattr(hallucination, "voiced_seconds_wav", lambda p, **k: 0.0)
    text, _d, _p = d._transcribe_dictation("x.wav", b"\0" * 3244, StubRT("Gracias."))
    assert text == ""


def test_groq_recibe_el_wav_recortado_y_duracion_original(monkeypatch):
    _cfg(monkeypatch, vad_enabled=True, stt_provider="groq")
    audio = _wav(np.ones(16000 * 10, dtype=np.int16))
    _fake_vad(monkeypatch, vad.VadResult(True, 1.0, 10.0, [(16000, 48000)]))
    calls = _no_stt(monkeypatch)
    text, dur, _p = d._transcribe_dictation("orig.wav", audio, None)
    assert text == "texto groq"
    assert calls[0][0] != "orig.wav" and calls[0][1] == 44 + 32000 * 2
    assert dur == pytest.approx(10.0, abs=0.01)


def test_whisper_local_recibe_el_wav_completo(monkeypatch, tmp_path):
    _cfg(monkeypatch, vad_enabled=True, stt_provider="local")
    p = tmp_path / "orig.wav"
    audio = _wav(np.ones(16000 * 10, dtype=np.int16))
    p.write_bytes(audio)
    _fake_vad(monkeypatch, vad.VadResult(True, 1.0, 10.0, [(16000, 48000)]))
    calls = _no_stt(monkeypatch)
    d._transcribe_dictation(str(p), audio, None)
    assert calls[0][0] == str(p)


def test_sin_voz_no_se_transcribe_nada(monkeypatch):
    _cfg(monkeypatch, vad_enabled=True, stt_provider="groq")
    _fake_vad(monkeypatch, vad.VadResult(False, 0.0, 3.0, []))
    calls = _no_stt(monkeypatch)
    text, _d, path = d._transcribe_dictation("x.wav", b"\0" * 3244, None)
    assert (text, path, calls) == ("", "vad", [])


# ---------------------------------------------------------------------------
# H2: ventana de administrador
# ---------------------------------------------------------------------------
@pytest.fixture
def win(monkeypatch):
    monkeypatch.setattr(paste_service, "_IS_WINDOWS", True)
    monkeypatch.setattr(paste_service, "_foreground_window", lambda: 111)
    monkeypatch.setattr(paste_service, "_window_pid", lambda h: 4242)
    monkeypatch.setattr(paste_service, "_own_integrity", lambda: 0x2000)
    monkeypatch.setattr(paste_service.time, "sleep", lambda s: None)
    return monkeypatch


def test_destino_con_mayor_integridad_esta_bloqueado(win):
    win.setattr(paste_service, "_pid_integrity", lambda pid: 0x3000)
    assert paste_service.target_elevation() == paste_service.TARGET_BLOCKED


def test_acceso_denegado_es_desconocido_y_se_pega_normal(win):
    win.setattr(paste_service, "_pid_integrity", lambda pid: None)
    assert paste_service.target_elevation() == paste_service.TARGET_UNKNOWN


def test_mismo_nivel_es_ok(win):
    win.setattr(paste_service, "_pid_integrity", lambda pid: 0x2000)
    assert paste_service.target_elevation() == paste_service.TARGET_OK


class Clip:
    def __init__(self, fail=False):
        self.copied, self.fail = [], fail

    def copy(self, t):
        if self.fail:
            raise RuntimeError("clipboard ocupado")
        self.copied.append(t)

    def paste(self):
        return "previo"


class Gui:
    def __init__(self):
        self.keys = []

    def hotkey(self, *k):
        self.keys.append(k)


def test_bloqueado_deja_el_texto_copiado_y_no_pega(win):
    win.setattr(paste_service, "_pid_integrity", lambda pid: 0x3000)
    clip, gui = Clip(), Gui()
    win.setattr(paste_service, "pyperclip", clip)
    win.setattr(paste_service, "pyautogui", gui)
    assert paste_service.paste_text("hola") == paste_service.BLOCKED_ELEVATED
    assert clip.copied == ["hola"] and gui.keys == []


def test_bloqueado_privado_no_toca_el_portapapeles(win):
    win.setattr(paste_service, "_pid_integrity", lambda pid: 0x3000)
    clip, gui = Clip(), Gui()
    win.setattr(paste_service, "pyperclip", clip)
    win.setattr(paste_service, "pyautogui", gui)
    out = paste_service.paste_text("secreto", leave_on_clipboard_if_blocked=False)
    assert out == paste_service.BLOCKED_ELEVATED_NOT_COPIED
    assert clip.copied == [] and gui.keys == []


def test_bloqueado_sin_poder_copiar_no_dice_copiado(win):
    win.setattr(paste_service, "_pid_integrity", lambda pid: 0x3000)
    win.setattr(paste_service, "pyperclip", Clip(fail=True))
    win.setattr(paste_service, "pyautogui", Gui())
    assert paste_service.paste_text("hola") == paste_service.BLOCKED_ELEVATED_NOT_COPIED


def test_foco_cambia_a_admin_justo_antes_de_pegar(win):
    hwnds = iter([111, 222])
    win.setattr(paste_service, "_foreground_window", lambda: next(hwnds))
    win.setattr(paste_service, "_window_pid", lambda h: 1 if h == 111 else 2)
    win.setattr(paste_service, "_pid_integrity", lambda pid: 0x2000 if pid == 1 else 0x3000)
    win.setattr(paste_service, "_get_clipboard_seq", lambda: 7)
    clip, gui = Clip(), Gui()
    win.setattr(paste_service, "pyperclip", clip)
    win.setattr(paste_service, "pyautogui", gui)
    assert paste_service.paste_text("hola") == paste_service.BLOCKED_ELEVATED
    assert gui.keys == [] and clip.copied == ["hola"]


def test_secuencia_cero_nunca_autoriza_restaurar(win):
    win.setattr(paste_service, "_pid_integrity", lambda pid: 0x2000)
    win.setattr(paste_service, "_get_clipboard_seq", lambda: 0)
    clip, gui = Clip(), Gui()
    win.setattr(paste_service, "pyperclip", clip)
    win.setattr(paste_service, "pyautogui", gui)
    assert paste_service.paste_text("hola") == "clipboard"
    assert clip.copied == ["hola"]  # no restauro "previo"


def _process_audio_env(monkeypatch, method):
    ov = FakeOverlay()
    monkeypatch.setattr(d, "overlay", ov)
    monkeypatch.setattr(d, "_transcribe_dictation", lambda *a: ("hola que tal", 1.0, "groq"))
    monkeypatch.setattr(d, "_save_to_inbox", lambda item: None)
    monkeypatch.setattr(d, "_get_active_window_title", lambda: "Admin")
    monkeypatch.setattr(d.paste_service, "paste_text", lambda t, **k: method)
    observed = []
    monkeypatch.setattr(live_learning, "_observe", lambda *a: observed.append(a))
    _cfg(monkeypatch, live_learning_enabled=True)
    return ov, observed


@pytest.mark.parametrize("method,needle", [
    (paste_service.BLOCKED_ELEVATED, "pega con Ctrl+V"),
    (paste_service.BLOCKED_ELEVATED_NOT_COPIED, "Inbox"),
])
def test_process_audio_avisa_y_no_observa(monkeypatch, method, needle):
    ov, observed = _process_audio_env(monkeypatch, method)
    d.process_audio(b"RIFF")
    last = [c for c in ov.calls if c[0] == "show_result"][-1]
    assert "administrador" in last[1][0] and needle in last[1][0]
    time.sleep(0.05)
    assert observed == []


def test_live_learning_ignora_pegados_fallidos(monkeypatch):
    _cfg(monkeypatch, live_learning_enabled=True)
    started = []
    monkeypatch.setattr(live_learning.threading, "Thread",
                        lambda **k: started.append(k) or type("T", (), {"start": lambda s: None})())
    for m in ("failed", "blocked_elevated", "blocked_elevated_not_copied"):
        live_learning.observe_after_paste("hola mundo", method=m)
    assert started == []
    live_learning.observe_after_paste("hola mundo", method="clipboard")
    assert len(started) == 1


def test_privado_bloqueado_solo_avisa(monkeypatch):
    ov = FakeOverlay()
    monkeypatch.setattr(d, "overlay", ov)
    monkeypatch.setattr(d.whisper_service, "transcribe_audio_local",
                        lambda p, l=None, private=False: ("secreto", 1.0))
    got = []
    monkeypatch.setattr(d.paste_service, "paste_text",
                        lambda t, **k: got.append(k) or paste_service.BLOCKED_ELEVATED_NOT_COPIED)
    monkeypatch.setattr(d, "_get_active_window_title", lambda: "t")
    d.process_audio_private(b"RIFF")
    assert got == [{"leave_on_clipboard_if_blocked": False}]
    msgs = [c[1][0] for c in ov.calls if c[0] == "show_result"]
    assert any("no se copio" in m for m in msgs)
    assert not any("Pegado" in m for m in msgs)


# ---------------------------------------------------------------------------
# H3: Esc cancela
# ---------------------------------------------------------------------------
from pynput import keyboard  # noqa: E402

HOTKEYS = dict(hotkey="ctrl+alt", hands_free_hotkey="ctrl+alt+space",
               brain_note_hotkey="ctrl+alt+n", private_hotkey="ctrl+alt+p",
               cancel_key="esc")


@pytest.fixture
def hook(monkeypatch):
    _cfg(monkeypatch, **HOTKEYS)
    monkeypatch.setattr(d, "keys_pressed", set())
    monkeypatch.setattr(d, "recording", False)
    monkeypatch.setattr(d, "hands_free_active", False)
    monkeypatch.setattr(d, "brain_note_active", False)
    monkeypatch.setattr(d, "private_active", False)
    monkeypatch.setattr(d, "_ptt_start_timer", None)
    monkeypatch.setattr(d, "_cancel_latch", False)
    monkeypatch.setattr(d, "_max_len_latch", False)
    monkeypatch.setattr(d, "overlay", None)
    stops = []
    monkeypatch.setattr(d, "_schedule_stop", lambda k: stops.append(k))
    return stops


def _wait(cond, t=0.3):
    end = time.monotonic() + t
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


def test_esc_cancela_ptt_y_el_latch_bloquea_el_autorepeat(hook, monkeypatch):
    d.keys_pressed.update({keyboard.Key.ctrl_l, keyboard.Key.alt_l})
    monkeypatch.setattr(d, "recording", True)
    gen = d._record_gen
    d.on_press(keyboard.Key.esc)
    assert d._cancel_latch is True
    assert _wait(lambda: hook == ["cancel"])
    assert d._record_gen == gen + 1
    monkeypatch.setattr(d, "recording", False)
    # Auto-repeat de Ctrl con la tecla aun apretada: no arma otra grabacion.
    d.on_press(keyboard.Key.ctrl_l)
    assert d._ptt_start_timer is None
    # Soltar la tecla de dictado limpia el latch.
    d.on_release(keyboard.Key.esc)
    assert d._cancel_latch is True
    d.on_release(keyboard.Key.alt_l)
    assert d._cancel_latch is False


def test_esc_cancela_manos_libres(hook, monkeypatch):
    monkeypatch.setattr(d, "recording", True)
    monkeypatch.setattr(d, "hands_free_active", True)
    d.on_press(keyboard.Key.esc)
    assert _wait(lambda: hook == ["cancel"])
    assert d.hands_free_active is False


def test_esc_con_otro_modificador_no_cancela(hook, monkeypatch):
    d.keys_pressed.update({keyboard.Key.ctrl_l, keyboard.Key.shift_l})
    monkeypatch.setattr(d, "recording", True)
    d.on_press(keyboard.Key.esc)
    time.sleep(0.05)
    assert hook == [] and d._cancel_latch is False


def test_cancel_key_vacia_desactiva(hook, monkeypatch):
    _cfg(monkeypatch, **{**HOTKEYS, "cancel_key": ""})
    monkeypatch.setattr(d, "recording", True)
    d.on_press(keyboard.Key.esc)
    time.sleep(0.05)
    assert hook == []


def test_esc_sin_grabacion_no_hace_nada(hook):
    d.on_press(keyboard.Key.esc)
    time.sleep(0.05)
    assert hook == [] and d._cancel_latch is False


def test_esc_corta_el_timer_del_ptt(hook, monkeypatch):
    t = threading.Timer(5, lambda: None)
    monkeypatch.setattr(d, "_ptt_start_timer", t)
    d.on_press(keyboard.Key.esc)
    assert _wait(lambda: d._ptt_start_timer is None)
    assert hook == []


def test_start_ptt_delayed_respeta_el_latch(hook, monkeypatch):
    d.keys_pressed.update({keyboard.Key.ctrl_l, keyboard.Key.alt_l})
    monkeypatch.setattr(d, "_cancel_latch", True)
    monkeypatch.setattr(d, "_check_dictation_state_sane", lambda: "ok")
    monkeypatch.setattr(d, "start_recording", lambda **k: pytest.fail("no debe grabar"))
    d._start_ptt_delayed()


def _start_env(monkeypatch):
    monkeypatch.setattr(d, "_prepare_stream", lambda: None)
    monkeypatch.setattr(d, "_prewarm_cloud", lambda: None)
    monkeypatch.setattr(d.media_control, "resume_paused", lambda: None)
    monkeypatch.setattr(d, "_prepared_stream", None)
    monkeypatch.setattr(d, "overlay", None)
    monkeypatch.setattr(d, "_rt_session", None)
    monkeypatch.setattr(d, "recording", False)
    monkeypatch.setattr(d, "stream", None)
    monkeypatch.setattr(d.config, "get", lambda k, default=None: {
        "streaming_preview_enabled": False, "stt_provider": "local",
        "dictation_audio_stall_seconds": 2.5}.get(k, default))


class DummyStream:
    def __init__(self, on_start=None):
        self.closed = False
        self.on_start = on_start

    def start(self):
        if self.on_start:
            self.on_start()

    def stop(self):
        pass

    def close(self):
        self.closed = True


class RT:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


def test_arranque_con_generacion_vieja_se_descarta(monkeypatch):
    _start_env(monkeypatch)
    monkeypatch.setattr(d.sd, "InputStream", lambda **kw: pytest.fail("no debe abrir mic"),
                        raising=False)
    gen = d._record_gen
    d.start_recording(expected_gen=gen - 1)
    assert d.recording is False and d._record_gen == gen


def test_esc_durante_el_arranque_suelta_stream_y_sesion(monkeypatch):
    _start_env(monkeypatch)
    rt = RT()
    monkeypatch.setattr(d, "_maybe_start_rt_session", lambda private: rt)
    holder = {}

    def bump():  # Esc llega mientras se abre el microfono
        d._record_gen += 1
        d.recording = False

    def make(**kw):
        holder["s"] = DummyStream(on_start=bump)
        return holder["s"]
    monkeypatch.setattr(d.sd, "InputStream", make, raising=False)
    d.start_recording(expected_gen=d._record_gen)
    assert holder["s"].closed and rt.cancelled
    assert d.stream is None and d._rt_session is None and d.recording is False
    assert d._audio_watchdog is None


def test_stop_worker_viejo_no_toca_la_grabacion_nueva(monkeypatch):
    monkeypatch.setattr(d.media_control, "resume_paused", lambda: None)
    monkeypatch.setattr(d, "overlay", None)
    monkeypatch.setattr(d, "_active_gen", 9)
    sess = RT()
    monkeypatch.setattr(d, "_rt_session", sess)
    monkeypatch.setattr(d, "stop_recording", lambda: pytest.fail("no es suya"))
    d._stop_worker("ptt", gen=8)
    assert d._rt_session is sess and not sess.cancelled


def test_stop_worker_cancel_descarta_sin_procesar(monkeypatch):
    ov = FakeOverlay()
    monkeypatch.setattr(d, "overlay", ov)
    monkeypatch.setattr(d.media_control, "resume_paused", lambda: None)
    monkeypatch.setattr(d, "_active_gen", 3)
    sess = RT()
    monkeypatch.setattr(d, "_rt_session", sess)
    monkeypatch.setattr(d, "stop_recording", lambda: b"audio")
    monkeypatch.setattr(d, "process_audio", lambda *a, **k: pytest.fail("no se procesa"))
    dropped = []
    monkeypatch.setattr(d, "_note_dropped_ptt", lambda: dropped.append(1))
    d._stop_worker("cancel", gen=3)
    assert sess.cancelled and dropped == []
    assert "show_processing" not in ov.names() and "hide" in ov.names()


# ---------------------------------------------------------------------------
# H4: overlay con el primer bloque de audio
# ---------------------------------------------------------------------------
def test_callback_solo_marca_el_evento(monkeypatch):
    ev = threading.Event()
    monkeypatch.setattr(d, "recording", True)
    monkeypatch.setattr(d, "_first_audio", (1, ev))
    monkeypatch.setattr(d, "_rt_session", None)
    monkeypatch.setattr(d, "_audio_watchdog", None)
    monkeypatch.setattr(d, "audio_frames", [])
    ov = FakeOverlay()
    monkeypatch.setattr(d, "overlay", ov)
    d.audio_callback(np.zeros((1024, 1), dtype=np.int16), 1024, None, None)  # silencio cuenta
    assert ev.is_set() and ov.calls == []


def test_overlay_aparece_con_el_primer_audio(monkeypatch):
    ov = FakeOverlay()
    monkeypatch.setattr(d, "overlay", ov)
    monkeypatch.setattr(d, "recording", True)
    monkeypatch.setattr(d, "_record_gen", 4)
    ev = threading.Event()
    th = threading.Thread(target=d._signal_recording_start, args=(4, ev, False))
    th.start()
    time.sleep(0.05)
    assert ov.calls == []           # todavia sin audio: nada
    ev.set()
    th.join(0.3)
    assert ov.names() == ["show_recording"]
    still_valid = ov.calls[0][2]["still_valid"]
    monkeypatch.setattr(d, "_record_gen", 5)   # cancelado antes de pintar
    assert still_valid() is False


def test_aviso_de_microfono_que_no_responde(monkeypatch):
    ov = FakeOverlay()
    monkeypatch.setattr(d, "overlay", ov)
    monkeypatch.setattr(d, "MIC_SILENT_WARN_SECONDS", 0.05)
    monkeypatch.setattr(d, "recording", True)
    monkeypatch.setattr(d, "_record_gen", 4)
    ev = threading.Event()
    th = threading.Thread(target=d._signal_recording_start, args=(4, ev, False))
    th.start()
    assert _wait(lambda: "show_mic_warning" in ov.names())
    ev.set()
    th.join(0.3)
    assert ov.names() == ["show_mic_warning", "show_recording"]


def test_sin_audio_y_grabacion_terminada_no_muestra_nada(monkeypatch):
    ov = FakeOverlay()
    monkeypatch.setattr(d, "overlay", ov)
    monkeypatch.setattr(d, "recording", True)
    monkeypatch.setattr(d, "_record_gen", 4)
    ev = threading.Event()
    th = threading.Thread(target=d._signal_recording_start, args=(4, ev, False))
    th.start()
    monkeypatch.setattr(d, "_record_gen", 5)  # Esc
    th.join(0.3)
    ev.set()
    assert not th.is_alive() and ov.calls == []


# ---------------------------------------------------------------------------
# Regresiones de la revision de Codex
# ---------------------------------------------------------------------------
def test_esc_gana_aunque_el_release_llegue_antes_que_el_worker(hook, monkeypatch):
    # El worker de cancelacion "tarda": el release de Alt corre primero.
    monkeypatch.setattr(d, "_cancel_worker", lambda: None)
    monkeypatch.setattr(d, "_cancelled_gens", set())
    real_schedule = []
    monkeypatch.setattr(d, "_schedule_stop", lambda k: real_schedule.append((k, d._active_gen)))
    d.keys_pressed.update({keyboard.Key.ctrl_l, keyboard.Key.alt_l})
    monkeypatch.setattr(d, "recording", True)
    monkeypatch.setattr(d, "_active_gen", 7)
    d.on_press(keyboard.Key.esc)
    assert 7 in d._cancelled_gens
    d.on_release(keyboard.Key.alt_l)            # parada "normal" del PTT
    assert real_schedule == [("ptt", 7)]
    # El stop worker de esa parada toma la rama de cancelacion.
    monkeypatch.setattr(d.media_control, "resume_paused", lambda: None)
    monkeypatch.setattr(d, "stop_recording", lambda **k: b"audio")
    monkeypatch.setattr(d, "process_audio", lambda *a, **k: pytest.fail("no se pega"))
    monkeypatch.setattr(d, "_rt_session", None)
    d._stop_worker("ptt", gen=7)
    assert 7 not in d._cancelled_gens


def test_esc_cancela_un_arranque_de_ptt_en_vuelo(hook, monkeypatch):
    d.keys_pressed.update({keyboard.Key.ctrl_l, keyboard.Key.alt_l})
    monkeypatch.setattr(d, "_check_dictation_state_sane", lambda: "ok")
    monkeypatch.setattr(d.whisper_service, "is_model_ready", lambda: True)
    monkeypatch.setattr(d.media_control, "pause_playing", lambda: None)
    monkeypatch.setattr(d, "_start_in_flight", False)
    scheduled = []
    real_start = d.start_recording
    monkeypatch.setattr(d, "start_recording", lambda **k: scheduled.append(k))
    monkeypatch.setattr(d, "_cancel_worker", lambda: None)
    d._start_ptt_delayed()
    assert _wait(lambda: scheduled) and d._ptt_start_timer is None
    assert d._start_in_flight is True          # recording aun en False
    d.on_press(keyboard.Key.esc)               # ventana entre timer y recording=True
    assert d._cancel_latch is True
    # El arranque agendado se descarta.
    _start_env(monkeypatch)
    monkeypatch.setattr(d.sd, "InputStream", lambda **kw: pytest.fail("no debe abrir mic"),
                        raising=False)
    real_start(**scheduled[0])
    assert d.recording is False and d._start_in_flight is False


def _private_focus_change(win, empty_ok):
    hwnds = iter([111, 222])
    win.setattr(paste_service, "_foreground_window", lambda: next(hwnds))
    win.setattr(paste_service, "_window_pid", lambda h: 1 if h == 111 else 2)
    win.setattr(paste_service, "_pid_integrity", lambda pid: 0x2000 if pid == 1 else 0x3000)
    seqs = iter([7] + [0] * 20)                # despues de copiar no se puede leer
    win.setattr(paste_service, "_get_clipboard_seq", lambda: next(seqs))
    emptied = []
    win.setattr(paste_service, "_empty_clipboard", lambda: emptied.append(1) or empty_ok)
    clip, gui = Clip(), Gui()
    win.setattr(paste_service, "pyperclip", clip)
    win.setattr(paste_service, "pyautogui", gui)
    out = paste_service.paste_text("secreto", leave_on_clipboard_if_blocked=False)
    return out, emptied, gui


def test_privado_vacia_el_portapapeles_si_no_puede_restaurar(win):
    out, emptied, gui = _private_focus_change(win, empty_ok=True)
    assert out == paste_service.BLOCKED_ELEVATED_NOT_COPIED
    assert emptied == [1] and gui.keys == []


def test_privado_no_dice_no_copiado_si_el_texto_pudo_quedar(win):
    out, emptied, _gui = _private_focus_change(win, empty_ok=False)
    assert out == paste_service.BLOCKED_ELEVATED


def test_parada_vieja_no_cierra_el_stream_nuevo(monkeypatch):
    old, new = DummyStream(), DummyStream()
    old_frames = [np.ones((1600, 1), dtype=np.int16)]
    new_frames = [np.zeros((10, 1), dtype=np.int16)]
    monkeypatch.setattr(d, "_prepare_stream", lambda: None)
    monkeypatch.setattr(d, "stream", new)
    monkeypatch.setattr(d, "audio_frames", new_frames)
    monkeypatch.setattr(d, "recording", True)
    monkeypatch.setattr(d, "_audio_watchdog", None)
    out = d.stop_recording(owned=(old, old_frames))
    assert old.closed and not new.closed
    assert d.stream is new and d.recording is True and len(new_frames) == 1
    assert out and len(out) == 44 + 1600 * 2
