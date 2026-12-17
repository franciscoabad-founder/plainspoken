"""STT streaming del dictado (ElevenLabs realtime). Sin red: websocket falso."""
import base64
import json
import queue
import threading
import time

import numpy as np
import pytest

import config
from app import dictation as d
from app import whisper_service
from app.stt.elevenlabs_realtime import RealtimeSession


class FakeWS:
    """Imita websockets.sync.client: send/recv(timeout)/close."""

    def __init__(self, reply_text="hola mundo", answer=True, error=None, gate=None):
        self.sent = []
        self.inbox = queue.Queue()
        self.inbox.put(json.dumps({"message_type": "session_started"}))
        self.reply_text = reply_text
        self.answer = answer
        self.error = error
        self.gate = gate
        self.closed = False

    def send(self, raw):
        msg = json.loads(raw)
        self.sent.append(msg)
        if msg.get("commit"):
            if self.error:
                self.inbox.put(json.dumps({"message_type": self.error, "error": "x"}))
            elif self.answer:
                self.inbox.put(json.dumps({"message_type": "committed_transcript",
                                           "text": self.reply_text}))

    def recv(self, timeout=None):
        try:
            return self.inbox.get(timeout=min(timeout or 0.1, 0.1))
        except queue.Empty:
            raise TimeoutError()

    def close(self):
        self.closed = True


def _session(ws, **kw):
    def connect(url, headers, timeout):
        if ws is None:
            raise OSError("sin red")
        if getattr(ws, "gate", None) is not None:
            ws.gate.wait(1)
        return ws
    return RealtimeSession(api_key="k", connect=connect, **kw)


def _pcm(n, v=1000):
    return np.full(n, v, dtype=np.int16)


def test_happy_path_devuelve_texto_y_manda_commit_al_final():
    ws = FakeWS("hola mundo")
    s = _session(ws)
    s.start()
    for _ in range(5):
        s.feed(_pcm(1600))
    assert s.finish(1.0) == "hola mundo"
    assert [m["commit"] for m in ws.sent][-1] is True
    assert not any(m["commit"] for m in ws.sent[:-1])
    for _ in range(30):
        if ws.closed:
            break
        time.sleep(0.01)
    assert ws.closed


def test_feed_antes_de_conectar_se_bufferiza_y_llega_en_orden():
    gate = threading.Event()
    ws = FakeWS(gate=gate)
    s = _session(ws)
    s.start()
    for v in (1, 2, 3, 4):
        s.feed(_pcm(1600, v))      # el socket aun no abre
    assert ws.sent == []
    gate.set()
    assert s.finish(1.0) == "hola mundo"
    vals = [np.frombuffer(base64.b64decode(m["audio_base_64"]), dtype=np.int16)[0] for m in ws.sent]
    assert vals == [1, 2, 3, 4]


def test_falla_de_conexion_devuelve_none():
    s = _session(None)
    s.start()
    s.feed(_pcm(1600))
    assert s.finish(0.5) is None
    assert s.error and s.error.startswith("connect")


def test_timeout_sin_respuesta_devuelve_none():
    ws = FakeWS(answer=False)
    s = _session(ws)
    s.start()
    s.feed(_pcm(1600))
    t0 = time.monotonic()
    assert s.finish(0.2) is None
    assert time.monotonic() - t0 < 0.6


def test_mensaje_de_error_devuelve_none():
    ws = FakeWS(error="quota_exceeded")
    s = _session(ws)
    s.start()
    s.feed(_pcm(1600))
    assert s.finish(1.0) is None


def test_cancel_cierra_y_no_lanza():
    ws = FakeWS()
    s = _session(ws)
    s.start()
    s.feed(_pcm(1600))
    s.cancel()
    assert s.finish(0.1) is None
    s.feed(_pcm(10))  # no lanza


# ---------------------------------------------------------------------------
# Integracion en dictation.py
# ---------------------------------------------------------------------------
def _cfg(monkeypatch, **vals):
    monkeypatch.setattr(config, "get", lambda k, default=None: vals.get(k, default))


class StubSession:
    def __init__(self, text=None):
        self.text, self.cancelled, self.error = text, False, None
        self.released_at = None
        self.timeout = None

    def finish(self, timeout=2.0):
        self.timeout = timeout
        return self.text

    def cancel(self):
        self.cancelled = True


def _voiced_wav(monkeypatch, voiced=2.0):
    monkeypatch.setattr(d.hallucination, "voiced_seconds_wav", lambda p, **k: voiced)


def _no_groq(monkeypatch):
    calls = []

    def fake(path, lang):
        calls.append(path)
        return "texto groq", 1.0

    monkeypatch.setattr(whisper_service, "transcribe_audio", fake)
    return calls


def test_streaming_ok_salta_groq(monkeypatch):
    _cfg(monkeypatch, elevenlabs_finish_timeout_seconds=1.5)
    _voiced_wav(monkeypatch)
    calls = _no_groq(monkeypatch)
    rt = StubSession("texto streaming")
    text, dur, path = d._transcribe_dictation("x.wav", b"\0" * 3244, rt)
    assert (text, path) == ("texto streaming", "elevenlabs-rt")
    assert dur == pytest.approx(0.1, abs=0.01)
    assert rt.timeout == 1.5
    assert calls == []


@pytest.mark.parametrize("result", [None])
def test_streaming_none_cae_a_groq(monkeypatch, result):
    _cfg(monkeypatch, stt_provider="groq")
    _voiced_wav(monkeypatch)
    calls = _no_groq(monkeypatch)
    rt = StubSession(result)       # connect fallido o timeout -> finish() == None
    text, dur, path = d._transcribe_dictation("x.wav", b"\0" * 3244, rt)
    assert text == "texto groq" and calls == ["x.wav"]
    assert path != "elevenlabs-rt"


def test_sin_voz_no_llama_a_nadie(monkeypatch):
    _cfg(monkeypatch)
    _voiced_wav(monkeypatch, voiced=0.0)
    calls = _no_groq(monkeypatch)
    rt = StubSession("gracias")
    text, _dur, path = d._transcribe_dictation("x.wav", b"\0" * 3244, rt)
    assert text == "" and path == "elevenlabs-rt"
    assert rt.cancelled and calls == []


def test_alucinacion_conocida_se_descarta(monkeypatch):
    _cfg(monkeypatch)
    _voiced_wav(monkeypatch, voiced=0.5)
    _no_groq(monkeypatch)
    text, _d, _p = d._transcribe_dictation("x.wav", b"\0" * 3244, StubSession("Gracias."))
    assert text == ""


def test_modo_privado_nunca_crea_sesion(monkeypatch):
    _cfg(monkeypatch, dictation_stt_provider="elevenlabs_realtime", elevenlabs_api_key="k")
    created = []
    monkeypatch.setattr(d, "RealtimeSession", lambda **kw: created.append(kw))
    assert d._maybe_start_rt_session(private=True) is None
    monkeypatch.setattr(d, "private_active", True)
    assert d._maybe_start_rt_session(private=False) is None
    assert created == []


def test_sesion_solo_con_proveedor_y_key(monkeypatch):
    started = []

    class S:
        def __init__(self, **kw):
            self.kw = kw

        def start(self):
            started.append(self.kw)

    monkeypatch.setattr(d, "RealtimeSession", S)
    monkeypatch.setattr(d, "private_active", False)
    _cfg(monkeypatch, dictation_stt_provider="default", elevenlabs_api_key="k")
    assert d._maybe_start_rt_session(False) is None
    _cfg(monkeypatch, dictation_stt_provider="elevenlabs_realtime", elevenlabs_api_key="")
    assert d._maybe_start_rt_session(False) is None
    _cfg(monkeypatch, dictation_stt_provider="elevenlabs_realtime", elevenlabs_api_key="k")
    assert d._maybe_start_rt_session(False) is not None
    assert started and started[0]["model"] == "scribe_v2_realtime"


def test_stop_worker_pasa_la_sesion_y_cancela_si_no_hay_audio(monkeypatch):
    monkeypatch.setattr(d, "stop_recording", lambda: None)
    monkeypatch.setattr(d.media_control, "resume_paused", lambda: None)
    monkeypatch.setattr(d, "overlay", None)
    sess = StubSession("x")
    sess.mark_released = lambda: None
    monkeypatch.setattr(d, "_rt_session", sess)
    d._stop_worker("ptt")
    assert sess.cancelled and d._rt_session is None
