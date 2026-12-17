"""Recuperacion de arranque de reuniones huerfanas (auditoria 15-nov-2026).

Reuniones 140/159/201/210 quedaron en "processing" para siempre: la limpieza solo
miraba status == "recording". Ademas el cleanup corria al IMPORTAR web.api.
"""

import inspect
import pathlib
import tempfile
import time

import pytest

import config
from app import recorder


@pytest.fixture
def api_env(monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", pathlib.Path(tempfile.mkdtemp()) / "t.db")
    monkeypatch.setattr(config, "_cache", {**config._DEFAULTS, "brain_webhook_url": ""})
    monkeypatch.setattr(recorder, "_recording", False)
    import web.api as api
    from db.models import init_db, Meeting

    monkeypatch.setattr(api, "Session", init_db(str(config.DB_PATH)))
    monkeypatch.setattr(api, "RECOVERY_START_DELAY", 0.0)
    monkeypatch.setattr(api, "_startup_done", False)
    monkeypatch.setattr(api, "_processing_ids", set())
    monkeypatch.setattr(recorder, "recover_inflight", lambda: None)
    return api, Meeting


def _add(api, Meeting, **kw):
    s = api.Session()
    m = Meeting(**kw)
    s.add(m)
    s.commit()
    mid = m.id
    s.close()
    return mid


def _get(api, Meeting, mid):
    s = api.Session()
    try:
        m = s.query(Meeting).get(mid)
        return m.status, m.title, m.source_file
    finally:
        s.close()


def _wait(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_importar_api_no_corre_la_recuperacion():
    import web.api as api

    src = inspect.getsource(api)
    assert "\n_cleanup_stuck_recordings()" not in src
    assert "\nstartup_recovery()" not in src


def test_processing_con_audio_en_cuarentena_se_reencola(api_env, monkeypatch):
    api, Meeting = api_env
    mid = _add(api, Meeting, title="Grabando...", source="PC", status="processing",
               source_file="C:/temp/ya_no_existe.wav", channels="both")
    failed = config.RECORDINGS_DIR / "failed"
    failed.mkdir(parents=True)
    audio = failed / f"meeting_{mid}_tmpabc.wav"
    audio.write_bytes(b"RIFF")
    # El audio de OTRA reunion con prefijo parecido no debe confundirse.
    (failed / f"meeting_{mid}0_otra.wav").write_bytes(b"RIFF")

    launched = []
    monkeypatch.setattr(api, "_process_meeting_recording",
                        lambda i, p: launched.append((i, p)))
    api.startup_recovery()
    assert _wait(lambda: launched)
    assert launched == [(mid, str(audio))]
    assert _wait(lambda: mid not in api._processing_ids)  # claim liberado


def test_processing_sin_audio_pasa_a_error_con_mensaje(api_env, monkeypatch):
    api, Meeting = api_env
    perdida = _add(api, Meeting, title="Grabando...", source="PC",
                   status="processing", source_file="C:/temp/nada.wav")
    con_titulo = _add(api, Meeting, title="Awana exploration", source="PC",
                      status="processing", source_file="C:/temp/nada2.wav")
    monkeypatch.setattr(api, "_process_meeting_recording",
                        lambda i, p: pytest.fail("no debia procesar sin audio"))
    api.startup_recovery()
    st, title, _ = _get(api, Meeting, perdida)
    assert st == "error"
    assert title.startswith("Error:") and "audio" in title
    st2, title2, _ = _get(api, Meeting, con_titulo)
    assert st2 == "error"
    assert title2 == "Awana exploration"  # el titulo del usuario no se pisa


def test_celular_con_archivo_lo_deja_al_watcher(api_env, monkeypatch, tmp_path):
    api, Meeting = api_env
    f = tmp_path / "Recordings" / "x.m4a"
    f.parent.mkdir()
    f.write_bytes(b"x")
    mid = _add(api, Meeting, title="Procesando...", source="Celular",
               status="processing", source_file=str(f))
    monkeypatch.setattr(api, "_process_meeting_recording",
                        lambda i, p: pytest.fail("el watcher es el dueno"))
    api.startup_recovery()
    assert _get(api, Meeting, mid)[0] == "processing"
    assert f.exists()


def test_startup_recovery_es_idempotente(api_env, monkeypatch):
    api, Meeting = api_env
    calls = []
    monkeypatch.setattr(api, "_cleanup_stuck_recordings",
                        lambda: calls.append(1) or [])
    api.startup_recovery()
    api.startup_recovery()
    assert calls == [1]


def test_retry_acepta_processing_sin_worker_y_409_si_hay_worker(api_env, monkeypatch):
    from fastapi.testclient import TestClient

    api, Meeting = api_env
    mid = _add(api, Meeting, title="x", source="PC", status="processing",
               source_file="C:/temp/nada.wav")
    failed = config.RECORDINGS_DIR / "failed"
    failed.mkdir(parents=True)
    audio = failed / f"meeting_{mid}_zzz.wav"
    audio.write_bytes(b"RIFF")
    launched = []
    monkeypatch.setattr(api, "_process_meeting_recording",
                        lambda i, p: launched.append((i, p)))
    c = TestClient(api.app, raise_server_exceptions=False)

    # Hay un worker real procesandola: 409.
    api._processing_ids.add(mid)
    assert c.post(f"/api/meetings/{mid}/retry-transcription").status_code == 409
    api._processing_ids.discard(mid)

    # Huerfana (status processing, nadie la procesa): se reintenta.
    r = c.post(f"/api/meetings/{mid}/retry-transcription")
    assert r.status_code == 200
    assert _wait(lambda: launched)
    assert launched == [(mid, str(audio))]


def test_list_meetings_no_carga_transcripts_y_conserva_flags(api_env):
    from fastapi.testclient import TestClient

    api, Meeting = api_env
    _add(api, Meeting, title="a", status="completed", transcript="t" * 1000,
         summary="minuta", live_notes="  \n ")
    _add(api, Meeting, title="b", status="completed", summary="",
         live_notes="mis notas")
    c = TestClient(api.app, raise_server_exceptions=False)
    rows = {r["title"]: r for r in c.get("/api/meetings").json()}
    assert rows["a"]["has_summary"] is True and rows["a"]["has_notes"] is False
    assert rows["b"]["has_summary"] is False and rows["b"]["has_notes"] is True
    assert "transcript" not in rows["a"]


def test_proceso_no_pisa_el_titulo_que_el_usuario_puso_mientras_tanto(api_env, monkeypatch):
    api, Meeting = api_env
    mid = _add(api, Meeting, title="Grabando...", source="PC", status="processing",
               source_file="C:/temp/x.wav", channels="both")

    def _transcribe(path, **kw):
        # Mientras "transcribe", el usuario renombra la reunion.
        s = api.Session()
        s.query(Meeting).get(mid).title = "Mi titulo"
        s.commit()
        s.close()
        return "[Yo] hola", 3.0

    monkeypatch.setattr(api.whisper_service, "transcribe_stereo_with_speakers", _transcribe)
    monkeypatch.setattr(api.llm_service, "generate_summary", lambda *a, **k: "minuta")
    monkeypatch.setattr(api.llm_service, "generate_title", lambda *a, **k: "Titulo del LLM")
    monkeypatch.setattr(api, "sync_meeting_to_brain_bg", lambda i: None)
    monkeypatch.setattr(api, "_quarantine_audio", lambda *a: None)
    api._process_meeting_recording(mid, "C:/temp/x.wav")
    st, title, _ = _get(api, Meeting, mid)
    assert st == "completed"
    assert title == "Mi titulo"
