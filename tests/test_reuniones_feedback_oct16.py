"""Feedback de reuniones del 16-oct-2026: pausa, reintento de transcripcion,
fallback al en vivo, titulos desde la minuta, payload del brain, reintentos de
red de Groq y la ventana que no se abria desde la barra de tareas."""

import pathlib
import tempfile
import time
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

import config
from app import recorder


# ---------------------------------------------------------------------------
# Pausa en el recorder
# ---------------------------------------------------------------------------
@pytest.fixture
def fake_recording(monkeypatch):
    recorder._mic.reset()
    recorder._mic.enabled = True
    monkeypatch.setattr(recorder, "_recording", True)
    monkeypatch.setattr(recorder, "_start_time", time.time() - 10)
    recorder._reset_pause_state()
    yield
    recorder._reset_pause_state()
    recorder._mic.reset()


def test_pausa_descarta_audio_y_congela_el_cronometro(fake_recording):
    recorder._mic.push(np.ones(100, dtype=np.int16))
    assert recorder.pause() is True
    assert recorder.is_paused()

    before = recorder._mic.captured_samples()
    recorder._mic.push(np.ones(500, dtype=np.int16))
    assert recorder._mic.captured_samples() == before  # no se grabo nada

    e1 = recorder.elapsed()
    time.sleep(0.05)
    assert recorder.elapsed() == pytest.approx(e1)  # congelado


def test_reanudar_corre_el_inicio_y_no_cuenta_la_pausa(fake_recording):
    recorder.pause()
    start_before = recorder._start_time
    time.sleep(0.1)
    assert recorder.resume() is True
    assert not recorder.is_paused()
    assert recorder._start_time - start_before == pytest.approx(0.1, abs=0.05)
    assert recorder.paused_seconds() == pytest.approx(0.1, abs=0.05)
    # Vuelve a grabar
    recorder._mic.push(np.ones(50, dtype=np.int16))
    assert recorder._mic.captured_samples() == 50


def test_pausa_mantiene_vivo_el_canal_para_el_monitor(fake_recording):
    recorder._mic.last_frame_time = 0
    recorder._mic.last_sound_time = 0
    recorder.pause()
    recorder._mic.push(np.zeros(10, dtype=np.int16))
    assert recorder._mic.last_frame_time > 0  # no se lee como mic trabado
    assert recorder._mic.last_sound_time > 0  # ni como silencio (auto-stop)


def test_pausa_sin_grabacion_no_hace_nada(monkeypatch):
    monkeypatch.setattr(recorder, "_recording", False)
    assert recorder.pause() is False
    assert recorder.resume() is False
    assert recorder.is_paused() is False


def test_fill_gap_no_rellena_el_tramo_pausado(fake_recording):
    recorder.pause()
    time.sleep(0.05)
    before = recorder._mic.captured_samples()
    # Linea de tiempo congelada: el hueco esperado no crece durante la pausa.
    recorder._mic.fill_gap_to_now(recorder._start_time)
    filled = recorder._mic.captured_samples() - before
    expected_at_pause = int((recorder._paused_at - recorder._start_time) * recorder.SAMPLE_RATE)
    assert recorder._mic.captured_samples() <= expected_at_pause + 1
    assert filled >= 0


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", pathlib.Path(tempfile.mkdtemp()) / "t.db")
    monkeypatch.setattr(config, "_cache", {**config._DEFAULTS, "brain_webhook_url": ""})
    # Otros tests pueden dejar el estado global del recorder "grabando".
    monkeypatch.setattr(recorder, "_recording", False)
    recorder._reset_pause_state()
    from fastapi.testclient import TestClient
    import web.api as api
    from db.models import init_db
    api.Session = init_db(str(config.DB_PATH))
    return TestClient(api.app, raise_server_exceptions=False), api


def test_pause_y_resume_sin_grabacion_dan_409(client):
    c, _ = client
    assert c.post("/api/meetings/pause").status_code == 409
    assert c.post("/api/meetings/resume").status_code == 409


def test_recording_status_expone_paused(client):
    c, _ = client
    st = c.get("/api/meetings/recording-status").json()
    assert st["paused"] is False
    assert "paused_seconds" in st


def test_retry_transcription_relanza_el_procesamiento(client, monkeypatch, tmp_path):
    c, api = client
    from db.models import Meeting
    audio = tmp_path / "failed" / "meeting_7_x.wav"
    audio.parent.mkdir()
    audio.write_bytes(b"RIFF")
    s = api.Session()
    m = Meeting(title="Luis", status="error", source_file=str(audio))
    s.add(m)
    s.commit()
    mid = m.id
    s.close()

    launched = []
    monkeypatch.setattr(api, "_process_meeting_recording",
                        lambda meeting_id, path: launched.append((meeting_id, path)))

    detail = c.get(f"/api/meetings/{mid}").json()
    assert detail["can_retry_transcription"] is True

    r = c.post(f"/api/meetings/{mid}/retry-transcription")
    assert r.status_code == 200
    time.sleep(0.2)
    assert launched == [(mid, str(audio))]


def test_retry_transcription_sin_audio_da_400(client):
    c, api = client
    from db.models import Meeting
    s = api.Session()
    m = Meeting(title="x", status="error", source_file="C:/no/existe.wav")
    s.add(m)
    s.commit()
    mid = m.id
    s.close()
    assert c.post(f"/api/meetings/{mid}/retry-transcription").status_code == 400


def test_app_show_sin_ventana_no_falla(client):
    c, _ = client
    r = c.post("/api/app/show")
    assert r.status_code == 200
    assert "shown" in r.json()


def test_fallo_de_stt_usa_el_en_vivo_en_vez_de_error(client, monkeypatch, tmp_path):
    """Reuniones 191/192: un corte de red de Groq las dejaba en error aunque
    el en vivo tenia toda la reunion."""
    c, api = client
    from db.models import Meeting
    s = api.Session()
    m = Meeting(title="Grabando...", status="processing", channels="both",
                live_transcript="[Yo] hablamos del deck\n[Gus] y del fundraising")
    s.add(m)
    s.commit()
    mid = m.id
    s.close()

    def boom(*a, **k):
        raise httpx.RemoteProtocolError("Server disconnected without sending a response.")

    monkeypatch.setattr(api.whisper_service, "transcribe_stereo_with_speakers", boom)
    monkeypatch.setattr(api.llm_service, "generate_summary", lambda *a, **k: "## Resumen\n- deck")
    monkeypatch.setattr(api.llm_service, "generate_title", lambda *a, **k: "Deck y fundraising")
    monkeypatch.setattr(api, "sync_meeting_to_brain_bg", lambda mid: None)
    quarantined = []
    monkeypatch.setattr(api, "_quarantine_audio", lambda mid, p: quarantined.append(p))

    audio = tmp_path / "rec.wav"
    audio.write_bytes(b"x")
    api._process_meeting_recording(mid, str(audio))

    s = api.Session()
    m = s.query(Meeting).get(mid)
    assert m.status == "completed"
    assert "fundraising" in m.transcript
    assert m.summary.startswith("## Resumen")
    assert m.title == "Deck y fundraising"
    s.close()
    assert quarantined == [str(audio)]  # el audio se guarda para reintentar


# ---------------------------------------------------------------------------
# Titulos
# ---------------------------------------------------------------------------
def test_titulo_usa_la_minuta_no_el_arranque(monkeypatch):
    from app import llm_service
    seen = {}

    class P:
        def generate(self, prompt, system=""):
            seen["prompt"] = prompt
            return '"Plan de fundraising con 500 Global".'

    monkeypatch.setattr(llm_service, "_provider", lambda: P())
    transcript = "[Yo] que frio hace en Tampico, 19 grados " + "x " * 2000
    title = llm_service.generate_title(transcript, summary="## Resumen\n- aplicar a 500 Global")
    assert title == "Plan de fundraising con 500 Global"
    assert "500 Global" in seen["prompt"]
    assert "Tampico" not in seen["prompt"]


def test_titulo_sin_minuta_muestrea_inicio_medio_y_final(monkeypatch):
    from app import llm_service
    seen = {}

    class P:
        def generate(self, prompt, system=""):
            seen["prompt"] = prompt
            return "T"

    monkeypatch.setattr(llm_service, "_provider", lambda: P())
    t = "INICIO " + "a " * 3000 + "MEDIO " + "b " * 3000 + "FINAL"
    llm_service.generate_title(t)
    assert "INICIO" in seen["prompt"] and "MEDIO" in seen["prompt"] and "FINAL" in seen["prompt"]


# ---------------------------------------------------------------------------
# Watcher: el nombre del archivo queda en el titulo
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name,expected", [
    ("Pedro Ruiz northwind 1.mp3", "Pedro Ruiz northwind 1"),
    ("Reunión Marta northwind.mp3", "Reunión Marta northwind"),
    ("Recording_20261016_1430.m4a", ""),
    ("20261016 143012.mp3", ""),
    ("Grabación 12.m4a", ""),
])
def test_label_from_filename(name, expected):
    from app.watcher import _label_from_filename
    assert _label_from_filename(pathlib.Path(name)) == expected


def test_compose_title():
    from app.watcher import _compose_title
    assert _compose_title("Juan Perez Northwind", "Mejora de flujos") == \
        "Juan Perez Northwind - Mejora de flujos"
    assert _compose_title("", "Tema") == "Tema"
    assert _compose_title("Bryan", "") == "Bryan"


# ---------------------------------------------------------------------------
# Brain: el payload lleva contexto para que los agentes la encuentren
# ---------------------------------------------------------------------------
def test_payload_brain_lleva_origen_archivo_y_participantes(monkeypatch):
    from app import brain_sync
    sent = {}
    monkeypatch.setattr(config, "get", lambda k: "https://hook" if k == "brain_webhook_url" else None)
    monkeypatch.setattr(brain_sync, "_do_post", lambda url, payload: sent.update(payload) or True)

    m = SimpleNamespace(
        id=200, title="Pedro Ruiz northwind 1 - Acme", created_at=None,
        summary="## Resumen", transcript="t", source="Celular",
        source_file=r"C:\Users\x\OneDrive\Recordings\Pedro Ruiz northwind 1.mp3",
        focus=None, mic_label=None, system_label=None, duration_seconds=5728,
        synced_to_brain=False,
    )
    assert brain_sync.sync_meeting_to_brain(m, session=None, auto_commit=False)
    assert sent["source"] == "Celular"
    assert sent["source_file"] == "Pedro Ruiz northwind 1"
    assert sent["duration_minutes"] == 95

    m.source, m.source_file = "PC", r"C:\Temp\tmp3d8doixx.wav"
    m.mic_label, m.system_label = "Ana", "Gus"
    brain_sync.sync_meeting_to_brain(m, session=None, auto_commit=False)
    assert sent["source_file"] == ""  # WAV temporal: no aporta nada
    assert sent["participants"] == ["Ana", "Gus"]


# ---------------------------------------------------------------------------
# Groq STT: un corte de red en un chunk se reintenta
# ---------------------------------------------------------------------------
def test_groq_stt_reintenta_ante_corte_de_red(monkeypatch, tmp_path):
    from app.stt import cloud_groq
    monkeypatch.setattr(cloud_groq, "_api_key", lambda: "k")
    monkeypatch.setattr(cloud_groq.time, "sleep", lambda s: None)
    f = tmp_path / "c.wav"
    f.write_bytes(b"RIFFxxxx")
    calls = []

    def fake_post(url, **kw):
        calls.append(1)
        if len(calls) < 3:
            raise httpx.ReadTimeout("The read operation timed out")
        return httpx.Response(200, json={"text": "ok", "segments": [], "duration": 1.0},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(cloud_groq._cloud, "http_post", fake_post)
    assert cloud_groq._post_single_chunk(str(f), "es")["text"] == "ok"
    assert len(calls) == 3


def test_groq_stt_corte_persistente_termina_lanzando(monkeypatch, tmp_path):
    from app.stt import cloud_groq
    monkeypatch.setattr(cloud_groq, "_api_key", lambda: "k")
    monkeypatch.setattr(cloud_groq.time, "sleep", lambda s: None)
    f = tmp_path / "c.wav"
    f.write_bytes(b"RIFFxxxx")

    def fake_post(url, **kw):
        raise httpx.RemoteProtocolError("Server disconnected")

    monkeypatch.setattr(cloud_groq._cloud, "http_post", fake_post)
    with pytest.raises(httpx.TransportError):
        cloud_groq._post_single_chunk(str(f), "es")


def test_llm_cloud_reintenta_ante_corte_de_red(monkeypatch):
    from app.llm import cloud
    monkeypatch.setattr(config, "get", lambda k, d=None: {"groq_api_key": "k"}.get(k, d))
    monkeypatch.setattr(cloud.time, "sleep", lambda s: None)
    calls = []

    def fake_post(url, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr("app.llm.cloud.http_post", fake_post)
    assert cloud.CloudLLM("groq").generate("p") == "ok"
    assert len(calls) == 2


# ---------------------------------------------------------------------------
# Hallazgos de la revision del commit cfc4fc5
# ---------------------------------------------------------------------------
def test_fill_gap_tambien_alimenta_el_tap_en_vivo(fake_recording, monkeypatch):
    monkeypatch.setattr(recorder, "_live_tap_enabled", True)
    recorder._mic.fill_gap_to_now(recorder._start_time)  # ~10s de hueco
    live = recorder._mic.drain_live()
    assert live is not None and len(live) >= 9 * recorder.SAMPLE_RATE


def test_resume_refresca_el_ultimo_sonido(fake_recording):
    recorder._system.last_sound_time = 1.0
    recorder.pause()
    recorder.resume()
    assert recorder._system.last_sound_time > 1.0
    assert recorder._mic.last_sound_time > 1.0


def test_gate_por_bloques_igual_que_de_una(monkeypatch):
    from app import bleed_gate
    rng = np.random.default_rng(0)
    system = np.zeros(16000 * 7, dtype=np.int16)
    system[16000 * 2: 16000 * 3] = 3000          # voz que cruza bordes de bloque
    system[int(16000 * 4.99): 16000 * 5] = 3000
    mic = (rng.standard_normal(len(system)) * 2000).astype(np.int16)
    whole = bleed_gate.gate_mic(mic, system, 16000)
    monkeypatch.setattr(bleed_gate, "_BLOCK_SAMPLES", 16000 * 1 + 37)
    chunked = bleed_gate.gate_mic(mic, system, 16000)
    assert np.array_equal(whole, chunked)
    # el hangover cruza el borde del bloque
    assert not chunked[16000 * 5: int(16000 * 5.25)].any()


def test_retry_rechaza_audio_fuera_de_cuarentena(client, tmp_path):
    c, api = client
    from db.models import Meeting
    vivo = tmp_path / "OneDrive" / "Miguel.mp3"
    vivo.parent.mkdir()
    vivo.write_bytes(b"x")
    s = api.Session()
    m = Meeting(title="x", status="error", source_file=str(vivo))
    s.add(m)
    s.commit()
    mid = m.id
    s.close()
    assert c.post(f"/api/meetings/{mid}/retry-transcription").status_code == 400
    assert vivo.exists()


def test_recorded_at_usa_mtime_del_archivo(tmp_path):
    import os
    from datetime import datetime
    from app.watcher import _recorded_at
    f = tmp_path / "Marta northwind.mp3"
    f.write_bytes(b"x")
    ts = datetime(2026, 10, 14, 15, 0).timestamp()
    os.utime(f, (ts, ts))
    got = _recorded_at(f)
    assert got is not None and got.day in (14, 15)  # UTC naive
    assert _recorded_at(tmp_path / "no-existe.mp3") is None


# ---------------------------------------------------------------------------
# Limpiado del dictado pre-pegado (17-oct-2026)
# ---------------------------------------------------------------------------
def test_cleanup_output_ok_descarta_respuestas_y_resumenes():
    from app import dictation
    orig = "eh bueno mañana mandamos el deck a carlos y la propuesta de northwind"
    assert dictation._cleanup_output_ok(orig, "Mañana mandamos el deck a Carlos y la propuesta de Northwind.")
    assert not dictation._cleanup_output_ok(orig, "Claro, aquí está el texto limpio: ...")
    assert not dictation._cleanup_output_ok(orig, "Deck.")
    assert not dictation._cleanup_output_ok(orig, "")


def test_cleanup_con_timeout_pega_whisper_si_tarda(monkeypatch):
    from app import dictation
    monkeypatch.setattr(config, "get", lambda k: 0.2 if k == "cleanup_timeout_seconds" else None)
    monkeypatch.setattr(dictation.vocabulary, "get_top_vocab", lambda n: [])
    monkeypatch.setattr(dictation.llm_service, "cleanup_text",
                        lambda text, vocab_context="": time.sleep(1) or "tarde")
    t = time.time()
    assert dictation._cleanup_with_timeout("hola equipo como estan todos hoy", "cleanup") is None
    assert time.time() - t < 0.8


def test_dictation_provider_usa_modelo_chico(monkeypatch):
    from app import llm_service
    vals = {"dictation_llm_provider": "groq", "dictation_llm_model": "qwen/qwen3.8-27b",
            "dictation_reasoning_effort": "none", "groq_api_key": "k"}
    monkeypatch.setattr(config, "get", lambda k: vals.get(k))
    llm_service._dictation_cache.clear()
    p = llm_service._dictation_provider()
    headers, body = p._build_request("hola", "")
    assert body["model"] == "qwen/qwen3.8-27b"
    assert body["reasoning_effort"] == "none"


def test_minuta_al_brain_lleva_encabezado_buscable():
    from app import brain_sync
    m = SimpleNamespace(mic_label="Ana", system_label="Marta", focus="marketing Northwind",
                        source="Celular", source_file=r"C:\x\Reunion Marta northwind.mp3",
                        duration_seconds=2451, summary="## Resumen\n- a")
    out = brain_sync._minuta_with_context(m)
    assert out.startswith("**Participantes:** Ana, Marta | **Proposito:** marketing Northwind")
    assert "**Grabacion:** Reunion Marta northwind" in out and out.endswith("## Resumen\n- a")


def test_strip_ai_filler():
    from app.llm_service import strip_ai_filler
    s = "## Resumen\n- a\n\n---\n*Minuta preparada por el asistente de IA.*\n¿Quieres que prepare un correo?"
    assert strip_ai_filler(s) == "## Resumen\n- a"
    assert strip_ai_filler("## Resumen\n- quieres que sea asi") == "## Resumen\n- quieres que sea asi"


def test_label_ignora_nombres_genericos_de_grabadora():
    from app.watcher import _label_from_filename
    for n in ["Standard recording 20.m4a", "New Recording 3.m4a", "Voice Memo 12.m4a", "Nueva grabación 5.mp3"]:
        assert _label_from_filename(pathlib.Path(n)) == "", n


def test_label_ignora_nombres_automaticos_de_whatsapp():
    from app.watcher import _label_from_filename
    for n in ["PTT-20260507-WA0054.opus", "AUD-20260507-WA0012.m4a",
              "WhatsApp Ptt 2026-07-01 at 10.54.30 PM.ogg"]:
        assert _label_from_filename(pathlib.Path(n)) == "", n
    assert _label_from_filename(pathlib.Path("PTT con Pedro.mp3")) == "PTT con Pedro"
