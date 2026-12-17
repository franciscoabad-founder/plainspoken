"""Tests de la transcripcion en vivo de reuniones (tap del recorder + worker)."""

import time

import numpy as np
import pytest

from app import recorder


# ---------------------------------------------------------------------------
# Tap del recorder
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def clean_tap():
    recorder.set_live_tap(False)
    recorder._mic.reset()
    recorder._system.reset()
    yield
    recorder.set_live_tap(False)
    recorder._mic.reset()
    recorder._system.reset()


def test_tap_off_no_copia_frames():
    """Con el tap apagado, push() no debe acumular nada para live."""
    recorder._mic.enabled = True
    recorder._mic.push(np.ones(100, dtype=np.int16))
    assert recorder._mic.drain_live() is None


def test_tap_on_acumula_y_drena_una_sola_vez():
    recorder.set_live_tap(True)
    recorder._mic.enabled = True
    recorder._mic.push(np.ones(100, dtype=np.int16))
    recorder._mic.push(np.ones(50, dtype=np.int16))

    drained = recorder._mic.drain_live()
    assert drained is not None
    assert len(drained) == 150
    # Segundo drain sin audio nuevo: vacio (no se re-entrega lo ya consumido).
    assert recorder._mic.drain_live() is None


def test_tap_respeta_el_techo_tirando_lo_mas_viejo():
    """Si el consumidor se cuelga, el buffer no crece sin limite."""
    recorder.set_live_tap(True)
    recorder._mic.enabled = True
    chunk = np.ones(recorder.SAMPLE_RATE, dtype=np.int16)  # 1s
    for _ in range(400):  # 400s, muy por encima del techo de 300s
        recorder._mic.push(chunk)

    drained = recorder._mic.drain_live()
    assert drained is not None
    assert len(drained) <= recorder.LIVE_TAP_MAX_SAMPLES


def test_drain_live_ignora_canales_deshabilitados():
    recorder.set_live_tap(True)
    recorder._mic.enabled = True
    recorder._system.enabled = False
    recorder._mic.push(np.ones(10, dtype=np.int16))
    recorder._system.push(np.ones(10, dtype=np.int16))

    out = recorder.drain_live()
    assert out["system"] is None
    assert out["mic"] is not None
    assert out["sample_rate"] == recorder.SAMPLE_RATE


def test_set_live_tap_false_descarta_lo_pendiente():
    """Apagar el tap limpia el buffer: la reunion siguiente arranca sin restos."""
    recorder.set_live_tap(True)
    recorder._mic.enabled = True
    recorder._mic.push(np.ones(100, dtype=np.int16))
    recorder.set_live_tap(False)
    assert recorder._mic.drain_live() is None


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------
@pytest.fixture
def live(monkeypatch):
    """live_transcript con tiempos comprimidos, para no dormir en los tests."""
    from app import live_transcript

    monkeypatch.setattr(live_transcript, "DRAIN_TICK", 0.02)
    monkeypatch.setattr(live_transcript, "CHUNK_SECONDS", 0.5)
    monkeypatch.setattr(live_transcript, "MIN_FLUSH_SECONDS", 0.1)
    monkeypatch.setattr(live_transcript, "SILENCE_RMS", 0.0)
    yield live_transcript
    live_transcript.stop(timeout=5)


def _fake_recording(monkeypatch, live, chunks_by_channel):
    """Simula un recorder grabando que entrega `chunks_by_channel` y luego nada."""
    queue = list(chunks_by_channel)

    def fake_drain():
        item = queue.pop(0) if queue else {"mic": None, "system": None}
        return {"generation": 7, "sample_rate": 16000, **item}

    monkeypatch.setattr(live.recorder, "drain_live", fake_drain)
    monkeypatch.setattr(live.recorder, "generation", lambda: 7)
    monkeypatch.setattr(live.recorder, "is_recording", lambda: True)
    monkeypatch.setattr(live.recorder, "set_live_tap", lambda enabled: None)


def test_worker_emite_segmentos_con_speaker_y_timestamp(monkeypatch, live):
    audio = (np.ones(16000, dtype=np.int16) * 1000)  # 1s "con voz"
    _fake_recording(monkeypatch, live, [{"mic": audio, "system": None}])
    monkeypatch.setattr(live.whisper_service, "transcribe_array",
                        lambda samples, **kw: "hola equipo")

    assert live.start(1, mic_label="Ana", system_label="Ellos") is True
    time.sleep(0.4)
    live.stop(timeout=5)

    segs = live.get_segments(1)
    assert segs, "el worker no emitio ningun segmento"
    assert segs[0]["speaker"] == "Ana"
    assert segs[0]["text"] == "hola equipo"
    assert segs[0]["t"] == 0.0


def test_get_text_agrupa_por_speaker():
    from app import live_transcript

    with live_transcript._lock:
        live_transcript._meeting_id = 42
        live_transcript._segments = [
            {"t": 0.0, "speaker": "Ana", "channel": "mic", "text": "hola"},
            {"t": 1.0, "speaker": "Ana", "channel": "mic", "text": "que tal"},
            {"t": 2.0, "speaker": "Ellos", "channel": "system", "text": "bien"},
        ]
    try:
        assert live_transcript.get_text(42) == "[Ana] hola que tal\n[Ellos] bien"
    finally:
        with live_transcript._lock:
            live_transcript._meeting_id = None
            live_transcript._segments = []


def test_worker_descarta_silencio(monkeypatch, live):
    """Un chunk por debajo del umbral de RMS no se manda a Whisper."""
    monkeypatch.setattr(live, "SILENCE_RMS", 100.0)
    silencio = np.zeros(16000, dtype=np.int16)
    _fake_recording(monkeypatch, live, [{"mic": silencio, "system": None}])

    called = []
    monkeypatch.setattr(live.whisper_service, "transcribe_array",
                        lambda samples, **kw: called.append(1) or "no deberia")

    live.start(2)
    time.sleep(0.3)
    live.stop(timeout=5)

    assert called == []
    assert live.get_segments(2) == []


def test_worker_sale_si_cambia_la_generacion(monkeypatch, live):
    """Otra grabacion tomo el recorder: el worker viejo no debe adoptarla."""
    audio = (np.ones(16000, dtype=np.int16) * 1000)
    monkeypatch.setattr(live.recorder, "is_recording", lambda: True)
    monkeypatch.setattr(live.recorder, "generation", lambda: 7)
    monkeypatch.setattr(live.recorder, "set_live_tap", lambda enabled: None)
    monkeypatch.setattr(live.recorder, "drain_live",
                        lambda: {"generation": 99, "sample_rate": 16000,
                                 "mic": audio, "system": None})
    called = []
    monkeypatch.setattr(live.whisper_service, "transcribe_array",
                        lambda samples, **kw: called.append(1) or "x")

    live.start(3)
    time.sleep(0.3)

    assert called == []
    assert live.is_running() is False


def test_error_de_whisper_no_mata_el_worker(monkeypatch, live):
    audio = (np.ones(16000, dtype=np.int16) * 1000)
    _fake_recording(monkeypatch, live, [
        {"mic": audio, "system": None},
        {"mic": audio, "system": None},
    ])
    calls = []

    def flaky(samples, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("CUDA se cayo")
        return "segundo chunk ok"

    monkeypatch.setattr(live.whisper_service, "transcribe_array", flaky)

    live.start(4)
    time.sleep(0.5)
    live.stop(timeout=5)

    assert len(calls) >= 2
    assert any(s["text"] == "segundo chunk ok" for s in live.get_segments(4))
    assert live.get_state(4)["error"] is not None


def test_start_sin_grabacion_devuelve_false(monkeypatch, live):
    monkeypatch.setattr(live.recorder, "is_recording", lambda: False)
    assert live.start(5) is False
    assert live.is_running() is False


def test_on_update_recibe_el_texto_acumulado(monkeypatch, live):
    audio = (np.ones(16000, dtype=np.int16) * 1000)
    _fake_recording(monkeypatch, live, [{"mic": audio, "system": None}])
    monkeypatch.setattr(live.whisper_service, "transcribe_array",
                        lambda samples, **kw: "linea uno")

    updates = []
    live.start(6, mic_label="Yo", on_update=lambda mid, text: updates.append((mid, text)))
    time.sleep(0.4)
    live.stop(timeout=5)

    assert updates
    assert updates[-1][0] == 6
    assert "[Yo] linea uno" in updates[-1][1]
